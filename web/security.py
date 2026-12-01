"""Browser session handling for the HTML frontend.

The JWT lives in an HttpOnly cookie: it authenticates the request server-side
and is never readable from JavaScript. A second, readable cookie carries a
double-submit CSRF token.
"""
import secrets
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from backend.auth import user_from_token
from backend.config import get_settings
from backend.database import get_db
from backend.models import User

SESSION_COOKIE = "di_session"
CSRF_COOKIE = "di_csrf"
CSRF_FIELD = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"

CSRF_MAX_AGE = 60 * 60 * 12


def is_secure(request: Request) -> bool:
    return request.url.scheme == "https"


class SignInRequired(Exception):
    """Raised when a page needs a signed-in user."""

    def __init__(self, next_path: str = "/"):
        self.next_path = next_path


def sign_in_required_handler(request: Request, exc: SignInRequired):
    target = "/signin"
    if exc.next_path and exc.next_path not in {"", "/"}:
        target = f"{target}?next={quote(exc.next_path, safe='/')}"
    # HTMX ignores 3xx on non-GET requests and needs its own redirect header.
    if request.headers.get("HX-Request"):
        return Response(status_code=401, headers={"HX-Redirect": target})
    return RedirectResponse(target, status_code=303)


def session_token(request: Request) -> str | None:
    return request.cookies.get(SESSION_COOKIE)


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    token = session_token(request)
    if not token:
        return None
    return user_from_token(token, db)


def require_user(request: Request, user: User | None = Depends(get_optional_user)) -> User:
    if user is None:
        raise SignInRequired(request.url.path)
    return user


def set_session(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=get_settings().access_token_minutes * 60,
        httponly=True,
        secure=is_secure(request),
        samesite="lax",
        path="/",
    )


def clear_session(response: Response, request: Request) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True,
                           secure=is_secure(request), samesite="lax")


def submitted_csrf(request: Request, form_token: str | None, header_token: str | None) -> str | None:
    return header_token or form_token


def verify_csrf(request: Request, submitted: str | None) -> None:
    """Double-submit check: the form value must match the readable cookie."""
    cookie = request.cookies.get(CSRF_COOKIE)
    if not cookie or not submitted or not secrets.compare_digest(cookie, submitted):
        raise HTTPException(400, "Invalid or missing CSRF token")
