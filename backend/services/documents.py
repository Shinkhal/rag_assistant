"""Document library and ingestion-job operations.

Shared by the JSON API and the server-rendered library so upload validation,
worker status and deletion behave identically in both.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.models import Document, IngestionJob, WorkerHeartbeat
from backend.services import storage

ALLOWED_SUFFIXES = (".pdf", ".txt", ".md", ".csv")
WORKER_ONLINE_SECONDS = 15


def list_documents(db: Session, user_id: int) -> list[Document]:
    return (db.query(Document).filter_by(user_id=user_id)
            .order_by(Document.id.desc()).all())


def queue_document(db: Session, user_id: int, filename: str, data: bytes,
                   content_type: str | None) -> IngestionJob:
    """Validate and queue one upload, enforcing the configured limits."""
    settings = get_settings()

    since = datetime.now(timezone.utc) - timedelta(hours=1)
    recent = db.query(IngestionJob).filter(
        IngestionJob.user_id == user_id, IngestionJob.created_at >= since).count()
    if recent >= settings.max_uploads_per_hour:
        raise HTTPException(429, "Upload limit reached. Try again after the hourly limit resets.")

    active = db.query(IngestionJob).filter(
        IngestionJob.user_id == user_id,
        IngestionJob.status.in_(["pending", "processing"]),
    ).count()
    if active >= settings.max_pending_jobs_per_user:
        raise HTTPException(429, "Too many documents are already waiting for indexing.")

    limit = settings.max_upload_bytes
    if len(data) > limit:
        raise HTTPException(413, f"Document exceeds the {limit // (1024 * 1024)} MB limit")

    name = Path((filename or "").replace(chr(92), "/")).name[:255]
    if not name.lower().endswith(ALLOWED_SUFFIXES) or not data:
        raise HTTPException(422, "Unsupported or empty document")
    if name.lower().endswith(".pdf") and not data.startswith(b"%PDF-"):
        raise HTTPException(422, "Invalid PDF")

    storage_key = None
    if storage.required():
        storage_key = storage.make_key(user_id, name)
        try:
            storage.upload(data, storage_key, content_type)
        except Exception as exc:
            raise HTTPException(503, "Cloud document storage is unavailable. Try again shortly.") from exc

    job = IngestionJob(user_id=user_id, filename=name,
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
    return job


def remove_document(db: Session, document: Document) -> None:
    if document.storage_key and storage.required():
        try:
            storage.delete(document.storage_key)
        except Exception as exc:
            raise HTTPException(503, "Cloud document storage is unavailable. Try again shortly.") from exc
    db.delete(document)
    db.commit()


def worker_status(db: Session) -> tuple[bool, datetime | None]:
    heartbeat = db.get(WorkerHeartbeat, 1)
    seen = heartbeat.last_seen if heartbeat else None
    online = bool(seen and (datetime.now(timezone.utc) - seen).total_seconds() < WORKER_ONLINE_SECONDS)
    return online, seen


def _job_view(job: IngestionJob, online: bool, seen) -> dict:
    return {"job_id": job.id, "filename": job.filename, "status": job.status,
            "chunks_stored": job.chunk_count, "error": job.error,
            "worker_online": online, "worker_last_seen": seen}


def list_jobs(db: Session, user_id: int, limit: int = 50) -> list[dict]:
    online, seen = worker_status(db)
    jobs = (db.query(IngestionJob).filter_by(user_id=user_id)
            .order_by(IngestionJob.id.desc()).limit(limit).all())
    return [_job_view(job, online, seen) for job in jobs]


def get_job(db: Session, user_id: int, job_id: int) -> dict | None:
    job = db.query(IngestionJob).filter_by(id=job_id, user_id=user_id).first()
    if not job:
        return None
    online, seen = worker_status(db)
    return _job_view(job, online, seen)


def active_jobs(jobs: list[dict]) -> int:
    return sum(job["status"] in ("pending", "processing") for job in jobs)
