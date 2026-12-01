"""Private original-document storage backed by Supabase Storage."""
import re
from urllib.parse import quote
from uuid import uuid4

import httpx

from backend.config import get_settings


def configured() -> bool:
    settings = get_settings()
    return bool(settings.supabase_url and settings.supabase_service_role_key)


def required() -> bool:
    return get_settings().storage_provider == "supabase" or (
        get_settings().storage_provider == "auto" and configured()
    )


def make_key(user_id: int, filename: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", filename)[:160] or "document"
    return f"users/{user_id}/{uuid4().hex}-{safe}"


def _url(key: str) -> str:
    settings = get_settings()
    if not settings.supabase_url:
        raise RuntimeError("SUPABASE_URL is not configured")
    bucket = quote(settings.storage_bucket, safe="")
    return f"{settings.supabase_url.rstrip('/')}/storage/v1/object/{bucket}/{quote(key, safe='/')}"


def _headers(content_type: str | None = None) -> dict[str, str]:
    settings = get_settings()
    if not settings.supabase_service_role_key:
        raise RuntimeError("SUPABASE_SERVICE_ROLE_KEY is not configured")
    headers = {
        "apikey": settings.supabase_service_role_key.get_secret_value(),
        "Authorization": f"Bearer {settings.supabase_service_role_key.get_secret_value()}",
    }
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def upload(data: bytes, key: str, content_type: str | None = None) -> str:
    response = httpx.post(_url(key), headers={**_headers(content_type), "x-upsert": "false"},
                          content=data, timeout=60)
    response.raise_for_status()
    return key


def download(key: str) -> bytes:
    response = httpx.get(_url(key), headers=_headers(), timeout=60)
    response.raise_for_status()
    return response.content


def delete(key: str) -> None:
    settings = get_settings()
    response = httpx.delete(_url(key), headers=_headers(), timeout=30)
    if response.status_code not in (200, 204, 404):
        response.raise_for_status()
