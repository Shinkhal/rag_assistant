"""Signed-in entry point: the chat desk is the landing page."""
from fastapi import APIRouter, Depends
from fastapi.responses import RedirectResponse

from backend.models import User
from web.security import require_user

router = APIRouter(include_in_schema=False)


@router.get("/")
def home(user: User = Depends(require_user)):
    return RedirectResponse("/chat", status_code=303)
