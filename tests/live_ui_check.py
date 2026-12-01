"""End-to-end check of the rendered UI against a live server.

Drives the same requests a browser makes (forms, redirects, cookies, SSE) and
cleans up the throwaway account afterwards. Run with the server already up:

    .venv/bin/python tests/live_ui_check.py http://127.0.0.1:8125

Not named ``test_*`` so ``unittest discover`` ignores it: it needs a running
server and a reachable database.
"""
import re
import secrets
import sys
import uuid

import httpx
from sqlalchemy import create_engine, text

from backend.config import get_settings

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8125").rstrip("/")
CSRF = re.compile(r'name="csrf_token" value="([^"]+)"')
EMAIL = f"ui-check-{uuid.uuid4().hex[:10]}@example.com"
PASSWORD = secrets.token_urlsafe(12)


def csrf(html):
    match = CSRF.search(html)
    assert match, "no csrf token in page"
    return match.group(1)


def check(label, condition, extra=""):
    print(f"  {'ok  ' if condition else 'FAIL'} {label}{(' — ' + extra) if extra else ''}")
    if not condition:
        raise SystemExit(1)


with httpx.Client(base_url=BASE, follow_redirects=False, timeout=60) as client:
    print("sign-up")
    page = client.get("/signup")
    check("GET /signup", page.status_code == 200, str(page.status_code))
    response = client.post("/signup", data={
        "username": "UI Check", "email": EMAIL, "password": PASSWORD,
        "confirm": PASSWORD, "csrf_token": csrf(page.text),
    })
    check("POST /signup", response.status_code == 303, response.headers.get("location", ""))

    print("sign-in")
    page = client.get("/signin")
    check("GET /signin", page.status_code == 200)
    response = client.post("/signin", data={
        "email": EMAIL, "password": PASSWORD, "csrf_token": csrf(page.text), "next": "",
    })
    check("POST /signin", response.status_code == 303, response.headers.get("location", ""))
    cookie = response.headers.get("set-cookie", "")
    check("session cookie is HttpOnly", "httponly" in cookie.lower())
    check("session cookie is not readable by JS", "httponly" in cookie.lower()
          and "di_session" in cookie)

    print("pages")
    response = client.get("/")
    check("GET / -> /chat", response.status_code == 303
          and response.headers["location"] == "/chat", response.headers.get("location", ""))
    page = client.get("/chat")
    check("GET /chat", page.status_code == 200, str(page.status_code))
    check("empty state", "What would you like to know?" in page.text)
    check("composer disabled without documents", "Add a document to start asking" in page.text)
    check("no admin link for members", 'href="/admin"' not in page.text)
    check("admin page blocked", client.get("/admin").status_code == 303)
    library = client.get("/library")
    check("GET /library", library.status_code == 200)
    check("library upload form", 'enctype="multipart/form-data"' in library.text)

    print("upload")
    response = client.post("/library/upload", data={"csrf_token": csrf(library.text)},
                           files=[("files", ("ui-check.txt", b"alpha beta gamma\n", "text/plain"))])
    check("POST /library/upload", response.status_code == 303,
          response.headers.get("location", ""))
    check("queue count reported", "queued=1" in response.headers.get("location", ""))
    jobs = client.get("/partials/jobs")
    check("job appears", "ui-check.txt" in jobs.text and "Queued" in jobs.text)
    check("polling marked active", 'data-active="1"' in jobs.text)

    print("stream")
    response = client.post("/partials/chat/turn", data={
        "question": "What is in the document?", "conversation_id": "",
        "csrf_token": csrf(page.text),
    })
    check("SSE response", response.status_code == 200
          and response.headers["content-type"].startswith("text/event-stream"))
    frames = response.text.strip().split("\n\n")
    order = [frame.split("\n")[0] for frame in frames]
    check("frame order", order[0] == "event: conversation"
          and order[-1] == "event: done", " ".join(order))
    check("tokens streamed", any(f.startswith("event: token") for f in frames))
    check("sources frame present", any(f.startswith("event: sources") for f in frames))
    conversation_id = re.search(r'"id": (\d+)', frames[0]).group(1)

    print("conversation")
    page = client.get(f"/c/{conversation_id}")
    check("GET /c/{id}", page.status_code == 200)
    check("question rendered", "What is in the document?" in page.text)
    check("assistant turn rendered", 'class="turn assistant"' in page.text)
    history = client.get(f"/partials/history?current={conversation_id}")
    check("history lists the chat", "What is in the document?" in history.text)
    check("active highlight", "history-item active" in history.text)
    fresh = client.get("/chat/new")
    check("new conversation is blank", fresh.status_code == 200
          and "What would you like to know?" in fresh.text)
    check("new conversation has no active chat",
          'value=""' in fresh.text and 'data-conversation=""' in fresh.text)

    print("security")
    check("CSRF enforced", client.post("/partials/chat/turn",
                                       data={"question": "x", "conversation_id": ""}
                                       ).status_code == 400)
    check("anonymous cannot read the page",
          httpx.get(f"{BASE}/c/{conversation_id}", follow_redirects=False).status_code == 303)

    print("sign-out")
    page = client.get("/chat", follow_redirects=True)
    check("chat follows to the conversation", page.status_code == 200)
    response = client.post("/signout", data={"csrf_token": csrf(page.text)})
    check("POST /signout", response.status_code == 303)
    check("session cookie cleared", "Max-Age=0" in response.headers.get("set-cookie", ""))
    check("chat requires sign-in again", client.get("/chat").status_code == 303)

print("cleaning up")
engine = create_engine(get_settings().database_url)
with engine.begin() as connection:
    user_id = connection.execute(text("SELECT id FROM users WHERE email = :e"),
                                 {"e": EMAIL}).scalar()
    if user_id:
        ids = [row[0] for row in connection.execute(
            text("SELECT id FROM conversations WHERE user_id = :u"), {"u": user_id})]
        connection.execute(text("DELETE FROM conversation_messages WHERE conversation_id = ANY(:ids)"),
                           {"ids": ids or [0]})
        connection.execute(text("DELETE FROM conversations WHERE user_id = :u"), {"u": user_id})
        connection.execute(text("DELETE FROM ingestion_jobs WHERE user_id = :u"), {"u": user_id})
        connection.execute(text("DELETE FROM documents WHERE user_id = :u"), {"u": user_id})
        connection.execute(text("DELETE FROM users WHERE id = :u"), {"u": user_id})
    print(f"  removed account {user_id}")

print("\nall live UI checks passed")
