import json
from time import perf_counter

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from backend.auth import get_current_user
from backend.database import get_db
from backend.models import Conversation, ConversationMessage
from backend.schemas import ChatRequest, ChatResponse
from backend.security import chat_limiter
from backend.services.generation import FALLBACK, GENERATION_ERRORS, generate, rewrite_query
from backend.services.retrieval import retrieve
from backend.services.turn import (
    forget_question,
    prior_turns,
    record_answer,
    record_question,
    sources_for,
    stream_turn,
)

router = APIRouter(prefix="/conversations", tags=["conversations"])


def owned_conversation(db, conversation_id, user_id):
    conversation = db.query(Conversation).filter_by(id=conversation_id, user_id=user_id).first()
    if not conversation:
        raise HTTPException(404, "Conversation not found")
    return conversation


def sse_event(event: str, data) -> str:
    """Format one Server-Sent Event frame."""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/start", status_code=201)
def start(user=Depends(get_current_user), db: Session = Depends(get_db)):
    chat = Conversation(user_id=user.id)
    db.add(chat)
    db.commit()
    return {"conversation_id": chat.id, "title": chat.title}


@router.get("/list")
def list_conversations(user=Depends(get_current_user), db: Session = Depends(get_db)):
    return [{"id": c.id, "title": c.title, "created_at": c.created_at}
            for c in db.query(Conversation).filter_by(user_id=user.id).order_by(Conversation.id.desc()).all()]


@router.get("/messages/{conversation_id}")
def messages(conversation_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    owned_conversation(db, conversation_id, user.id)
    return [{"role": m.role, "message": m.message, "sources": m.sources or []}
            for m in db.query(ConversationMessage).filter_by(conversation_id=conversation_id).order_by(ConversationMessage.id).all()]


@router.delete("/delete/{conversation_id}")
def delete(conversation_id: int, user=Depends(get_current_user), db: Session = Depends(get_db)):
    db.delete(owned_conversation(db, conversation_id, user.id))
    db.commit()
    return {"message": "Conversation deleted"}


@router.post("/chat", response_model=ChatResponse)
def chat(request: ChatRequest, user=Depends(get_current_user), db: Session = Depends(get_db)):
    chat_limiter.check(f"user:{user.id}")
    conversation = owned_conversation(db, request.conversation_id, user.id)
    prior = prior_turns(db, conversation.id)

    started = perf_counter()
    query = rewrite_query(request.question, prior)
    candidates = retrieve(db, query, user_id=user.id, document_ids=request.document_ids)
    retrieval_ms = (perf_counter() - started) * 1000

    started = perf_counter()
    question_id = record_question(db, conversation, request.question)

    started = perf_counter()
    try:
        answer = generate(query, candidates)
        generation_ms = (perf_counter() - started) * 1000

        insufficient = answer == FALLBACK or not candidates
        sources = sources_for(candidates, insufficient)
        record_answer(db, conversation, answer, sources)
    except GENERATION_ERRORS:
        forget_question(db, conversation, question_id)
        raise HTTPException(503, "Language model temporarily unavailable")
    except Exception:
        # Do not leave a question behind when the answer could not be stored.
        forget_question(db, conversation, question_id)
        raise
    return ChatResponse(answer=answer, sources=sources, retrieval_ms=retrieval_ms,
                        generation_ms=generation_ms, insufficient_evidence=insufficient)


@router.post("/chat/stream")
def chat_stream(request: ChatRequest, user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Same turn as ``/chat``, streamed as Server-Sent Events.

    Validation that must produce a real HTTP status (rate limit, ownership)
    happens before the response starts. Everything after that is reported as
    an ``error`` event, because the status line has already been sent.
    """
    chat_limiter.check(f"user:{user.id}")
    conversation = owned_conversation(db, request.conversation_id, user.id)

    def events():
        for event, payload in stream_turn(db, user_id=user.id, conversation=conversation,
                                          question=request.question,
                                          document_ids=request.document_ids):
            yield sse_event(event, payload)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
