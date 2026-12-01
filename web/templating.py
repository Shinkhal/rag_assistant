"""Jinja environment and the render helper.

``render`` owns the CSRF cookie: it reuses the token already present in the
request, and sets a fresh one on the outgoing response when it is missing.
"""
import re
import secrets
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from web.security import CSRF_COOKIE, CSRF_MAX_AGE, is_secure

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

CITATION = re.compile(r"\[S(\d+)\]")


def citations(text) -> Markup:
    """Escape the answer, then turn [S1] into a link to its footnote."""
    escaped = escape(str(text or ""))
    return Markup(CITATION.sub(r'<sup class="cite"><a href="#S\1">S\1</a></sup>', escaped))


templates.env.filters["citations"] = citations

STATUS_LABELS = {"pending": "Queued", "processing": "Indexing",
                 "completed": "Ready", "failed": "Failed"}


def status_label(status: str) -> str:
    return STATUS_LABELS.get(status, (status or "").title())


templates.env.globals["status_label"] = status_label


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    token = request.cookies.get(CSRF_COOKIE) or secrets.token_urlsafe(32)
    data = {"request": request, "csrf_token": token, "user": None}
    data.update(context or {})
    response = templates.TemplateResponse(
        request=request, name=name, context=data, status_code=status_code
    )
    if request.cookies.get(CSRF_COOKIE) != token:
        response.set_cookie(
            CSRF_COOKIE,
            token,
            max_age=CSRF_MAX_AGE,
            httponly=False,
            secure=is_secure(request),
            samesite="lax",
            path="/",
        )
    return response
