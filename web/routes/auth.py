"""Sign-in, sign-up and sign-out pages.

These call the existing backend services in-process rather than over HTTP, so
the browser never sees the JSON API and no bearer token is ever exposed.
"""
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.auth import create_access_token, hash_password, verify_password
from backend.database import get_db
from backend.models import User
from backend.security import (
    client_key,
    login_ip_limiter,
    login_limiter,
    register_ip_limiter,
    register_limiter,
)
from web.security import clear_session, get_optional_user, set_session, verify_csrf
from web.templating import render

router = APIRouter(include_in_schema=False)

DEFAULT_LANDING = "/"


def safe_next(value: str | None) -> str:
    """Only allow same-site paths, so ``?next=`` cannot redirect off-site."""
    if not value or not value.startswith("/") or value.startswith("//"):
        return DEFAULT_LANDING
    if urlsplit(value).netloc:
        return DEFAULT_LANDING
    return value


def find_user(db: Session, email: str) -> User | None:
    return db.query(User).filter_by(email=email).first()


def _signin_error(request, message, next_url, status_code=400):
    return render(request, "auth/signin.html",
                  {"error": message, "next_url": safe_next(next_url)}, status_code=status_code)


@router.get("/signin")
def signin_page(request: Request, next_url: str = Query("", alias="next"),
                user: User | None = Depends(get_optional_user)):
    if user is not None:
        return RedirectResponse(safe_next(next_url), status_code=303)
    return render(request, "auth/signin.html", {
        "next_url": safe_next(next_url),
        "registered": request.query_params.get("registered") == "1",
    })


@router.post("/signin")
def signin(request: Request, email: str = Form(""), password: str = Form(""),
           csrf_token: str = Form(""), next_url: str = Form("", alias="next"),
           db: Session = Depends(get_db)):
    try:
        verify_csrf(request, csrf_token)
    except HTTPException:
        return _signin_error(request, "Your session expired. Reload the page and try again.",
                             next_url)

    email = email.strip().lower()
    try:
        login_ip_limiter.check(f"ip:{client_key(request)}")
        login_limiter.check(f"email:{email}")
    except HTTPException:
        return _signin_error(request, "Too many attempts. Wait a minute and try again.", next_url, 429)

    user = find_user(db, email)
    if user is None or not verify_password(password, user.password):
        return _signin_error(request, "Incorrect email or password.", next_url, 401)

    response = RedirectResponse(safe_next(next_url), status_code=303)
    set_session(response, request, create_access_token(user))
    return response


@router.get("/signup")
def signup_page(request: Request, next_url: str = Query("", alias="next"),
                user: User | None = Depends(get_optional_user)):
    if user is not None:
        return RedirectResponse(safe_next(next_url), status_code=303)
    return render(request, "auth/signup.html", {"next_url": safe_next(next_url)})


@router.post("/signup")
def signup(request: Request, username: str = Form(""), email: str = Form(""),
           password: str = Form(""), confirm: str = Form(""),
           csrf_token: str = Form(""), next_url: str = Form("", alias="next"),
           db: Session = Depends(get_db)):
    def fail(message, status_code=400):
        return render(request, "auth/signup.html",
                      {"error": message, "username": username.strip(), "email": email.strip(),
                       "next_url": safe_next(next_url)}, status_code=status_code)

    try:
        verify_csrf(request, csrf_token)
    except HTTPException:
        return fail("Your session expired. Reload the page and try again.")

    username, email = username.strip(), email.strip().lower()
    if not username:
        return fail("Enter your name.")
    if "@" not in email or "." not in email.split("@")[-1]:
        return fail("Enter a valid email address.")
    if len(password) < 8:
        return fail("Use at least 8 characters for your password.")
    if password != confirm:
        return fail("Passwords do not match.")

    try:
        register_ip_limiter.check(f"ip:{client_key(request)}")
        register_limiter.check(f"email:{email}")
    except HTTPException:
        return fail("Too many attempts. Wait a few minutes and try again.", 429)

    db.add(User(username=username, email=email, password=hash_password(password), role="user"))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return fail("An account with this email already exists.", 409)

    target = safe_next(next_url)
    suffix = f"&next={target}" if target != DEFAULT_LANDING else ""
    return RedirectResponse(f"/signin?registered=1{suffix}", status_code=303)


@router.post("/signout")
def signout(request: Request, csrf_token: str = Form(""),
            user: User | None = Depends(get_optional_user), db: Session = Depends(get_db)):
    try:
        verify_csrf(request, csrf_token)
    except HTTPException:
        pass
    if user is not None:
        user.token_version = int(user.token_version or 0) + 1
        db.commit()
    response = RedirectResponse("/signin", status_code=303)
    clear_session(response, request)
    return response
