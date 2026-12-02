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


def record_question(db: Session, conversation, question: str) -> int:
    """Persist the question before the slow external LLM call.

    Committing here also releases the read transaction so it does not hold a
    database connection open for the duration of the generation request.
    Returns the row id so a failed turn can remove exactly this question.
    """
    message = ConversationMessage(conversation_id=conversation.id, role="user",
                                  message=question)
    db.add(message)
    if conversation.title == "New Chat":
        conversation.title = question[:80]
    db.flush()
    question_id = message.id
    db.commit()
    return question_id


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


def forget_question(db: Session, conversation, message_id: int) -> None:
    """Remove the question of a turn that produced no answer at all.

    Keeps the history readable: every stored user message has an assistant
    reply, so a reload never shows a dangling question. A conversation left
    with no messages returns to the untitled state and stays out of the
    sidebar.
    """
    # The failure may have left the session in a broken transaction; the
    # question itself is already committed, so a rollback only clears that.
    db.rollback()
    db.query(ConversationMessage).filter_by(id=message_id).delete(synchronize_session=False)
    remaining = db.query(ConversationMessage).filter_by(
        conversation_id=conversation.id).count()
    if not remaining:
        conversation.title = "New Chat"
    db.commit()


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

    A turn is settled even when the client disconnects: the partial answer is
    kept when there is one, and the question is removed when there is nothing
    to show for it. History therefore never pairs a question with no reply.
    """
    chunks: list[str] = []
    question_id = None
    answered = False
    retrieval_ms = 0.0
    try:
        yield "status", {"phase": "rewriting"}
        query = rewrite_query(question, prior_turns(db, conversation.id))

        yield "status", {"phase": "retrieving"}
        started = perf_counter()
        candidates = retrieve(db, query, user_id=user_id, document_ids=document_ids)
        retrieval_ms = (perf_counter() - started) * 1000

        question_id = record_question(db, conversation, question)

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
        answered = True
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
        yield "error", {"message": "Language model temporarily unavailable"}
    except Exception:  # noqa: BLE001 - a broken stream must still terminate cleanly
        logger.exception("Unexpected streaming failure for conversation %s", conversation.id)
        yield "error", {"message": "The answer could not be completed."}
    finally:
        if question_id is not None and not answered:
            _settle_turn(db, conversation, question_id, "".join(chunks).strip())


def _settle_turn(db: Session, conversation, question_id: int, partial: str) -> None:
    """Keep a partial answer, or drop the question if there is nothing to keep.

    Runs in ``finally`` so a client disconnect (which closes the generator
    instead of raising) cannot leave a half-written turn behind.
    """
    if partial:
        try:
            record_answer(db, conversation, partial, [])
            return
        except Exception:  # noqa: BLE001 - a broken session must not mask the error
            logger.exception("Could not persist the partial answer for %s", conversation.id)
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
    try:
        forget_question(db, conversation, question_id)
    except Exception:  # noqa: BLE001 - never lose the stream over a cleanup error
        logger.exception("Could not discard the unanswered question for %s", conversation.id)
