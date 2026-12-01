from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from backend.auth import get_current_user
from backend.database import get_db
from backend.config import get_settings
from backend.models import Document, IngestionJob, WorkerHeartbeat
from backend.services import storage
from datetime import datetime, timedelta, timezone

router = APIRouter(tags=["documents"])

@router.post("/upload", status_code=202)
def upload(file: UploadFile = File(...), user=Depends(get_current_user), db: Session = Depends(get_db)):
    settings = get_settings()
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    uploads = db.query(IngestionJob).filter(
        IngestionJob.user_id == user.id, IngestionJob.created_at >= since
    ).count()
    if uploads >= settings.max_uploads_per_hour:
        raise HTTPException(429, f"Upload limit reached. Try again after the hourly limit resets.")
    active = db.query(IngestionJob).filter(
        IngestionJob.user_id == user.id,
        IngestionJob.status.in_(["pending", "processing"]),
    ).count()
    if active >= settings.max_pending_jobs_per_user:
        raise HTTPException(429, "Too many documents are already waiting for indexing.")
    limit = settings.max_upload_bytes
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, "Document exceeds upload limit")
    name = Path((file.filename or "").replace(chr(92), "/")).name[:255]
    if not name.lower().endswith((".pdf", ".txt", ".md", ".csv")) or not data:
        raise HTTPException(422, "Unsupported or empty document")
    if name.lower().endswith(".pdf") and not data.startswith(b"%PDF-"):
        raise HTTPException(422, "Invalid PDF")
    storage_key = None
    if storage.required():
        storage_key = storage.make_key(user.id, name)
        try:
            storage.upload(data, storage_key, file.content_type)
        except Exception as exc:
            raise HTTPException(503, "Cloud document storage is unavailable. Try again shortly.") from exc
    job = IngestionJob(user_id=user.id, filename=name,
                       payload=None if storage_key else data, storage_key=storage_key)
    try:
        db.add(job)
        db.commit()
    except Exception:
        db.rollback()
        if storage_key:
            try:
                storage.delete(storage_key)
            except Exception:
                pass
        raise
    return {"job_id": job.id, "status": job.status}

@router.get("/ingest/jobs")
def jobs(user=Depends(get_current_user), db: Session = Depends(get_db)):
    heartbeat = db.get(WorkerHeartbeat, 1)
    worker_seen = heartbeat.last_seen if heartbeat else None
    worker_online = bool(worker_seen and (datetime.now(timezone.utc) - worker_seen).total_seconds() < 15)
    return [{"job_id": job.id, "filename": job.filename, "status": job.status,
             "chunks_stored": job.chunk_count, "error": job.error,
             "worker_online": worker_online, "worker_last_seen": worker_seen}
            for job in db.query(IngestionJob).filter_by(user_id=user.id)
            .order_by(IngestionJob.id.desc()).limit(50).all()]


@router.get("/ingest/jobs/{job_id}")
def job_status(job_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    job = db.query(IngestionJob).filter_by(id=job_id, user_id=user.id).first()
    if not job:
        raise HTTPException(404, "Ingestion job not found")
    heartbeat = db.get(WorkerHeartbeat, 1)
    worker_seen = heartbeat.last_seen if heartbeat else None
    return {"job_id": job.id, "filename": job.filename, "status": job.status,
            "chunks_stored": job.chunk_count, "error": job.error,
            "worker_online": bool(worker_seen and
                                   (datetime.now(timezone.utc) - worker_seen).total_seconds() < 15)}

@router.get("/documents")
def documents(user=Depends(get_current_user), db: Session = Depends(get_db)):
    return [{"id": d.id, "filename": d.filename}
            for d in db.query(Document).filter_by(user_id=user.id).order_by(Document.id.desc()).all()]

@router.delete("/documents/{document_id}")
def delete_document(document_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    doc = db.query(Document).filter_by(id=document_id, user_id=user.id).first()
    if not doc:
        raise HTTPException(404, "Document not found")
    if doc.storage_key and storage.required():
        try:
            storage.delete(doc.storage_key)
        except Exception as exc:
            raise HTTPException(503, "Cloud document storage is unavailable. Try again shortly.") from exc
    db.delete(doc)
    db.commit()
    return {"message": "Document deleted"}
