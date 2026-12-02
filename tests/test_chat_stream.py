"""SSE route tests for POST /conversations/chat/stream.

No database or provider calls: ownership, history and persistence are stubbed
so the test is about the event framing and the streaming contract only.
"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.auth import get_current_user
from backend.database import get_db
from backend.main import app
from backend.services.ranking import Candidate
from backend.services.turn import stream_turn


def parse_events(body: str) -> list[tuple[str, object]]:
    events = []
    for block in body.strip().split("\n\n"):
        name, data = None, None
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if name:
            events.append((name, data))
    return events


class ChatStreamTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7)

        def fake_db():
            yield None

        app.dependency_overrides[get_db] = fake_db
        self.client = TestClient(app)
        self.candidates = [
            Candidate(id=1, document_id=2, filename="sample.pdf", page=3,
                      content="Evidence text", score=0.81),
        ]
        self.persisted = []

    def tearDown(self):
        app.dependency_overrides.clear()

    def post(self, json_body=None):
        return self.client.post(
            "/conversations/chat/stream",
            json=json_body or {"conversation_id": 1, "question": "What changed?"},
        )

    def test_stream_emits_status_sources_tokens_then_done(self):
        def record_answer(db, conversation, answer, sources):
            self.persisted.append((answer, sources))
            return SimpleNamespace(id=99)

        with patch("backend.api.conversations.chat_limiter"), \
             patch("backend.api.conversations.owned_conversation",
                   return_value=SimpleNamespace(id=1, title="New Chat")), \
             patch("backend.services.turn.prior_turns", return_value=[]), \
             patch("backend.services.turn.rewrite_query", side_effect=lambda q, h: q), \
             patch("backend.services.turn.retrieve", return_value=self.candidates), \
             patch("backend.services.turn.stream_answer",
                   side_effect=lambda q, c: iter(["The launch ", "moved."])), \
             patch("backend.services.turn.record_question",
                   return_value=11), \
             patch("backend.services.turn.record_answer", side_effect=record_answer):
            response = self.post()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "text/event-stream; charset=utf-8")
        self.assertEqual(response.headers["x-accel-buffering"], "no")

        events = parse_events(response.text)
        names = [name for name, _ in events]
        self.assertEqual(names, ["status", "status", "sources", "token", "token", "done"])

        self.assertEqual(events[0][1], {"phase": "rewriting"})
        self.assertEqual(events[1][1], {"phase": "retrieving"})
        self.assertEqual(events[2][1][0]["source_id"], "S1")
        self.assertEqual(events[2][1][0]["filename"], "sample.pdf")

        tokens = "".join(data["text"] for name, data in events if name == "token")
        self.assertEqual(tokens, "The launch moved.")

        done = events[-1][1]
        self.assertEqual(done["answer"], "The launch moved.")
        self.assertFalse(done["insufficient_evidence"])
        self.assertEqual(done["assistant_message_id"], 99)
        self.assertEqual(self.persisted[0][0], "The launch moved.")
        self.assertEqual(self.persisted[0][1][0].source_id, "S1")

    def test_stream_reports_generation_failure_as_error_event(self):
        with patch("backend.api.conversations.chat_limiter"), \
             patch("backend.api.conversations.owned_conversation",
                   return_value=SimpleNamespace(id=1, title="New Chat")), \
             patch("backend.services.turn.prior_turns", return_value=[]), \
             patch("backend.services.turn.rewrite_query", side_effect=lambda q, h: q), \
             patch("backend.services.turn.retrieve", return_value=self.candidates), \
             patch("backend.services.turn.stream_answer", side_effect=ValueError("boom")), \
             patch("backend.services.turn.record_question",
                   return_value=11), \
             patch("backend.services.turn.forget_question") as forget, \
             patch("backend.services.turn.record_answer"):
            response = self.post()

        self.assertEqual(response.status_code, 200)
        events = parse_events(response.text)
        self.assertEqual(events[-1][0], "error")
        self.assertIn("unavailable", events[-1][1]["message"])
        forget.assert_called_once()
        self.assertEqual(forget.call_args.args[2], 11)

    def test_stream_keeps_a_partial_answer_when_generation_drops(self):
        def flaky(query, candidates):
            yield "Half an "
            raise ValueError("connection reset")

        with patch("backend.api.conversations.chat_limiter"), \
             patch("backend.api.conversations.owned_conversation",
                   return_value=SimpleNamespace(id=1, title="New Chat")), \
             patch("backend.services.turn.prior_turns", return_value=[]), \
             patch("backend.services.turn.rewrite_query", side_effect=lambda q, h: q), \
             patch("backend.services.turn.retrieve", return_value=self.candidates), \
             patch("backend.services.turn.stream_answer", side_effect=flaky), \
             patch("backend.services.turn.record_question",
                   return_value=11), \
             patch("backend.services.turn.forget_question") as forget, \
             patch("backend.services.turn.record_answer") as record_answer:
            response = self.post()

        events = parse_events(response.text)
        self.assertEqual(events[-1][0], "error")
        record_answer.assert_called_once()
        self.assertEqual(record_answer.call_args.args[2], "Half an")
        self.assertEqual(record_answer.call_args.args[3], [])
        forget.assert_not_called()

    def test_closing_the_stream_keeps_the_partial_answer(self):
        conversation = SimpleNamespace(id=1, title="New Chat")
        with patch("backend.services.turn.prior_turns", return_value=[]), \
             patch("backend.services.turn.rewrite_query", side_effect=lambda q, h: q), \
             patch("backend.services.turn.retrieve", return_value=self.candidates), \
             patch("backend.services.turn.stream_answer",
                   side_effect=lambda q, c: iter(["Half an "])), \
             patch("backend.services.turn.record_question", return_value=11), \
             patch("backend.services.turn.forget_question") as forget, \
             patch("backend.services.turn.record_answer") as record_answer:
            turn = stream_turn(None, user_id=7, conversation=conversation,
                               question="What changed?", document_ids=None)
            next(turn)  # status: rewriting
            next(turn)  # status: retrieving
            next(turn)  # sources
            next(turn)  # token: Half an
            turn.close()

        record_answer.assert_called_once()
        self.assertEqual(record_answer.call_args.args[2], "Half an")
        forget.assert_not_called()

    def test_closing_the_stream_before_any_token_drops_the_question(self):
        conversation = SimpleNamespace(id=1, title="New Chat")
        with patch("backend.services.turn.prior_turns", return_value=[]), \
             patch("backend.services.turn.rewrite_query", side_effect=lambda q, h: q), \
             patch("backend.services.turn.retrieve", return_value=self.candidates), \
             patch("backend.services.turn.stream_answer",
                   side_effect=lambda q, c: iter([])), \
             patch("backend.services.turn.record_question", return_value=11), \
             patch("backend.services.turn.forget_question") as forget, \
             patch("backend.services.turn.record_answer") as record_answer:
            turn = stream_turn(None, user_id=7, conversation=conversation,
                               question="What changed?", document_ids=None)
            next(turn)  # status: rewriting
            next(turn)  # status: retrieving
            next(turn)  # sources
            turn.close()

        record_answer.assert_not_called()
        forget.assert_called_once()
        self.assertEqual(forget.call_args.args[2], 11)

    def test_insufficient_evidence_streams_fallback_without_sources(self):
        def record_answer(db, conversation, answer, sources):
            self.persisted.append((answer, sources))
            return SimpleNamespace(id=100)

        with patch("backend.api.conversations.chat_limiter"), \
             patch("backend.api.conversations.owned_conversation",
                   return_value=SimpleNamespace(id=1, title="New Chat")), \
             patch("backend.services.turn.prior_turns", return_value=[]), \
             patch("backend.services.turn.rewrite_query", side_effect=lambda q, h: q), \
             patch("backend.services.turn.retrieve", return_value=[]), \
             patch("backend.services.turn.stream_answer",
                   side_effect=lambda q, c: iter([FALLBACK_TEXT])), \
             patch("backend.services.turn.record_question"), \
             patch("backend.services.turn.record_answer", side_effect=record_answer):
            response = self.post()

        events = parse_events(response.text)
        done = events[-1][1]
        self.assertTrue(done["insufficient_evidence"])
        self.assertEqual(done["sources"], [])


FALLBACK_TEXT = ("I don't have enough information in the provided documents to answer that question.")


if __name__ == "__main__":
    unittest.main()
