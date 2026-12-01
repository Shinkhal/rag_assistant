"""Admin-only system page (health and retrieval settings)."""
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.database import get_db
from backend.models import User
from web.security import require_user
from web.templating import render

router = APIRouter(include_in_schema=False)


@router.get("/admin")
def admin_page(request: Request, user: User = Depends(require_user),
               db: Session = Depends(get_db)):
    if user.role != "admin":
        return RedirectResponse("/chat", status_code=303)

    settings = get_settings()
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:  # noqa: BLE001 - a failed probe is the information we want
        db_ok = False

    return render(request, "admin/index.html", {
        "user": user,
        "db_ok": db_ok,
        "flags": [
            ("Hybrid search", settings.enable_hybrid),
            ("Cross-encoder reranking", settings.enable_reranking),
            ("History-aware query rewriting", settings.enable_query_rewriting),
        ],
        "top_k": settings.top_k,
        "candidate_count": settings.candidate_count,
        "max_upload_mb": settings.max_upload_bytes // (1024 * 1024),
    })
