"""Conversation turn plumbing shared by the JSON and HTML chat endpoints."""
import logging
from time import perf_counter

from sqlalchemy.orm import Session

from backend.models import ConversationMessage
from backend.schemas import Source
from backend.services.generation import (
    FALLBACK,
    GENERATION_ERRORS,
    rewrite_query,
    stream_answer,
)
from backend.services.retrieval import retrieve

logger = logging.getLogger(__name__)


def prior_turns(db: Session, conversation_id: int) -> list[dict]:
    """Recent history for query rewriting, oldest first."""
    rows = (db.query(ConversationMessage)
            .filter_by(conversation_id=conversation_id)
            .order_by(ConversationMessage.id.desc())
            .limit(6).all())
    return [{"role": m.role, "message": m.message[:1500]} for m in reversed(rows)]


def record_question(db: Session, conversation, question: str) -> None:
    """Persist the question before the slow external LLM call.

    Committing here also releases the read transaction so it does not hold a
    database connection open for the duration of the generation request.
    """
    db.add(ConversationMessage(conversation_id=conversation.id, role="user", message=question))
    if conversation.title == "New Chat":
        conversation.title = question[:80]
    db.commit()


def record_answer(db: Session, conversation, answer: str, sources: list[Source]) -> ConversationMessage:
    message = ConversationMessage(
        conversation_id=conversation.id,
        role="assistant",
        message=answer,
        sources=[source.model_dump() for source in sources],
    )
    db.add(message)
    db.commit()
    return message


def sources_for(candidates, insufficient: bool) -> list[Source]:
    if insufficient:
        return []
    return [Source(source_id=f"S{i}", document_id=c.document_id, filename=c.filename,
                   page=c.page, excerpt=c.content[:500], relevance=c.score)
            for i, c in enumerate(candidates, 1)]


def stream_turn(db: Session, *, user_id: int, conversation, question: str,
                document_ids: list[int] | None):
    """Yield ``(event, payload)`` frames for one answer.

    Shared by the JSON streaming endpoint and the HTMX chat page so the two
    transports cannot drift apart. Never raises: every failure is reported as
    an ``error`` frame after the response has already started.
    """
    chunks: list[str] = []
    persisted = False
    retrieval_ms = 0.0
    try:
        yield "status", {"phase": "rewriting"}
        query = rewrite_query(question, prior_turns(db, conversation.id))

        yield "status", {"phase": "retrieving"}
        started = perf_counter()
        candidates = retrieve(db, query, user_id=user_id, document_ids=document_ids)
        retrieval_ms = (perf_counter() - started) * 1000

        record_question(db, conversation, question)

        # Emit footnotes as soon as retrieval finishes so the UI can show them
        # while the answer is still being generated.
        yield "sources", [source.model_dump() for source in sources_for(candidates, False)]

        started = perf_counter()
        for text in stream_answer(query, candidates):
            chunks.append(text)
            yield "token", {"text": text}

        answer = "".join(chunks).strip() or FALLBACK
        insufficient = answer == FALLBACK or not candidates
        sources = sources_for(candidates, insufficient)
        message = record_answer(db, conversation, answer, sources)
        persisted = True
        yield "done", {
            "answer": answer,
            "sources": [source.model_dump() for source in sources],
            "retrieval_ms": retrieval_ms,
            "generation_ms": (perf_counter() - started) * 1000,
            "insufficient_evidence": insufficient,
            "assistant_message_id": message.id,
        }
    except GENERATION_ERRORS:
        logger.warning("Streaming generation failed for conversation %s", conversation.id)
        partial = "".join(chunks).strip()
        if partial and not persisted:
            try:
                record_answer(db, conversation, partial, [])
            except Exception:  # noqa: BLE001 - never lose the stream over a save error
                logger.exception("Could not persist the partial answer")
        yield "error", {"message": "Language model temporarily unavailable"}
    except Exception:  # noqa: BLE001 - a broken stream must still terminate cleanly
        logger.exception("Unexpected streaming failure for conversation %s", conversation.id)
        yield "error", {"message": "The answer could not be completed."}
