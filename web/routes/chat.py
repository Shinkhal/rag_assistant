"""Chat desk: conversation history, message list and the streaming composer."""
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from sqlalchemy.orm import Session

from backend.api.conversations import owned_conversation, sse_event
from backend.database import get_db
from backend.models import Conversation, ConversationMessage, Document, User
from backend.security import chat_limiter
from backend.services.turn import stream_turn
from web.security import require_user, verify_csrf
from web.templating import render

router = APIRouter(include_in_schema=False)

BUCKETS = ("Today", "Yesterday", "Previous 7 days", "Older")


def bucket(created) -> int:
    """0 today, 1 yesterday, 2 previous 7 days, 3 older."""
    if created is None:
        return 0
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    days = (datetime.now(UTC).date() - created.astimezone(UTC).date()).days
    return 0 if days <= 0 else 1 if days == 1 else 2 if days < 7 else 3


def history_groups(db: Session, user_id: int):
    groups = {label: [] for label in BUCKETS}
    conversations = (db.query(Conversation).filter_by(user_id=user_id)
                     .order_by(Conversation.id.desc()).limit(200).all())
    for conversation in conversations:
        if (conversation.title or "").strip() in {"", "New Chat"}:
            continue
        groups[BUCKETS[bucket(conversation.created_at)]].append(conversation)
    return [(label, items) for label, items in groups.items() if items]


def message_rows(db: Session, conversation_id: int) -> list[dict]:
    return [{"role": m.role, "message": m.message, "sources": m.sources or []}
            for m in db.query(ConversationMessage).filter_by(conversation_id=conversation_id)
                        .order_by(ConversationMessage.id).all()]


def _page(request: Request, db: Session, user: User, conversation=None):
    titled = conversation is not None and (conversation.title or "") not in {"", "New Chat"}
    return render(request, "chat/index.html", {
        "user": user,
        "conversation": conversation,
        "messages": message_rows(db, conversation.id) if conversation else [],
        "documents": (db.query(Document).filter_by(user_id=user.id)
                      .order_by(Document.id.desc()).all()),
        "history": history_groups(db, user.id),
        "active_id": conversation.id if conversation else None,
        "title": conversation.title if titled else "New conversation",
    })


@router.get("/chat")
def chat_page(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    latest = (db.query(Conversation).filter_by(user_id=user.id)
              .order_by(Conversation.id.desc()).first())
    if latest is not None:
        return RedirectResponse(f"/c/{latest.id}", status_code=303)
    return _page(request, db, user)


@router.get("/chat/new")
def new_chat_page(request: Request, user: User = Depends(require_user),
                  db: Session = Depends(get_db)):
    """Always an empty desk: the conversation is created on the first question."""
    return _page(request, db, user)


@router.get("/c/{conversation_id}")
def conversation_page(conversation_id: int, request: Request,
                      user: User = Depends(require_user), db: Session = Depends(get_db)):
    conversation = owned_conversation(db, conversation_id, user.id)
    return _page(request, db, user, conversation)


@router.get("/partials/history")
def history_partial(request: Request, current: int | None = Query(None),
                    user: User = Depends(require_user), db: Session = Depends(get_db)):
    return render(request, "chat/_history.html", {
        "history": history_groups(db, user.id),
        "active_id": current,
    })


@router.post("/partials/chat/turn")
def chat_turn(request: Request, question: str = Form(""), conversation_id: str = Form(""),
              csrf_token: str = Form(""), document_ids: list[int] = Form(default=[]),
              user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Ask a question and stream the answer back as Server-Sent Events."""
    verify_csrf(request, csrf_token)
    chat_limiter.check(f"user:{user.id}")

    question = question.strip()
    if not question:
        raise HTTPException(400, "Ask a question first.")
    if len(question) > 4000:
        raise HTTPException(400, "Question is too long.")

    created = False
    if conversation_id.strip():
        try:
            target = int(conversation_id)
        except ValueError:
            raise HTTPException(400, "Unknown conversation.")
        conversation = owned_conversation(db, target, user.id)
    else:
        conversation = Conversation(user_id=user.id)
        db.add(conversation)
        db.commit()
        created = True

    def events():
        if created:
            yield sse_event("conversation", {"id": conversation.id, "question": question})
        for event, payload in stream_turn(db, user_id=user.id, conversation=conversation,
                                          question=question,
                                          document_ids=document_ids or None):
            yield sse_event(event, payload)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
