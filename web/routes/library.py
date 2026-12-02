"""Document library: uploads, ingestion queue and the indexed collection."""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.database import get_db
from backend.models import Document, User
from backend.services.documents import (
    active_jobs,
    list_documents,
    list_jobs,
    queue_document,
    remove_document,
)
from web.security import require_user, verify_csrf
from web.templating import render

router = APIRouter(include_in_schema=False)


def _notice(request: Request) -> str | None:
    params = request.query_params
    if params.get("deleted"):
        return "Document removed."
    queued = int(params.get("queued") or 0)
    failed = int(params.get("failed") or 0)
    if queued and not failed:
        return f"Queued {queued} document{'s' if queued != 1 else ''}. Indexing updates automatically."
    if queued and failed:
        return f"Queued {queued} document{'s' if queued != 1 else ''}; {failed} could not be queued."
    if failed and not queued:
        return f"{failed} file{'s' if failed != 1 else ''} could not be queued."
    return None


@router.get("/library")
def library_page(request: Request, user: User = Depends(require_user),
                 db: Session = Depends(get_db)):
    settings = get_settings()
    jobs = list_jobs(db, user.id)
    upload_pending = int(request.query_params.get("queued") or 0) > 0
    return render(request, "library/index.html", {
        "user": user,
        "documents": list_documents(db, user.id),
        "jobs": jobs,
        "active_jobs": active_jobs(jobs),
        "upload_pending": upload_pending,
        "max_upload_mb": settings.max_upload_bytes // (1024 * 1024),
        "max_upload_bytes": settings.max_upload_bytes,
        "notice": _notice(request),
    })


@router.post("/library/upload")
def upload(request: Request, files: list[UploadFile] = File(default=[]),
           csrf_token: str = Form(""), user: User = Depends(require_user),
           db: Session = Depends(get_db)):
    verify_csrf(request, csrf_token)
    limit = get_settings().max_upload_bytes
    queued = failed = 0
    for file in files:
        try:
            data = file.file.read(limit + 1)
            queue_document(db, user.id, file.filename, data, file.content_type)
            queued += 1
        except HTTPException:
            failed += 1
        except Exception:  # noqa: BLE001 - one bad file must not abort the batch
            failed += 1
    return RedirectResponse(f"/library?queued={queued}&failed={failed}", status_code=303)


@router.post("/library/documents/{document_id}/delete")
def delete_document(document_id: int, request: Request, csrf_token: str = Form(""),
                    user: User = Depends(require_user), db: Session = Depends(get_db)):
    verify_csrf(request, csrf_token)
    document = db.query(Document).filter_by(id=document_id, user_id=user.id).first()
    if document is None:
        raise HTTPException(404, "Document not found")
    remove_document(db, document)
    return RedirectResponse("/library?deleted=1", status_code=303)


@router.get("/partials/jobs")
def jobs_partial(request: Request, user: User = Depends(require_user),
                 db: Session = Depends(get_db)):
    jobs = list_jobs(db, user.id)
    return render(request, "library/_jobs.html", {
        "jobs": jobs,
        "active_jobs": active_jobs(jobs),
        "upload_pending": False,
    })
