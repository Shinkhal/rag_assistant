from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session
from backend.auth import get_current_user
from backend.database import get_db
from backend.config import get_settings
from backend.models import Document
from backend.services.documents import (
    get_job,
    list_documents,
    list_jobs,
    queue_document,
    remove_document,
)

router = APIRouter(tags=["documents"])

@router.post("/upload", status_code=202)
def upload(file: UploadFile = File(...), user=Depends(get_current_user), db: Session = Depends(get_db)):
    data = file.file.read(get_settings().max_upload_bytes + 1)
    job = queue_document(db, user.id, file.filename, data, file.content_type)
    return {"job_id": job.id, "status": job.status}

@router.get("/ingest/jobs")
def jobs(user=Depends(get_current_user), db: Session = Depends(get_db)):
    return list_jobs(db, user.id)


@router.get("/ingest/jobs/{job_id}")
def job_status(job_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    job = get_job(db, user.id, job_id)
    if not job:
        raise HTTPException(404, "Ingestion job not found")
    return job

@router.get("/documents")
def documents(user=Depends(get_current_user), db: Session = Depends(get_db)):
    return [{"id": d.id, "filename": d.filename} for d in list_documents(db, user.id)]

@router.delete("/documents/{document_id}")
def delete_document(document_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    doc = db.query(Document).filter_by(id=document_id, user_id=user.id).first()
    if not doc:
        raise HTTPException(404, "Document not found")
    remove_document(db, doc)
    return {"message": "Document deleted"}
