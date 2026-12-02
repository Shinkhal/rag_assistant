"""Page tests for the chat desk, its history and the streaming composer."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.database import get_db
from backend.main import app
from backend.models import Conversation, ConversationMessage, Document
from web.routes.chat import bucket
from web.security import get_optional_user
from web.templating import answer_markdown, citations


class FakeQuery:
    def __init__(self, items):
        self.items = list(items)

    def filter_by(self, **kwargs):
        if kwargs:
            self.items = [item for item in self.items
                          if all(hasattr(item, key) and getattr(item, key) == value
                                 for key, value in kwargs.items())]
        return self

    def filter(self, *expressions):
        return self

    def order_by(self, *args):
        return self

    def limit(self, count):
        self.items = self.items[:count]
        return self

    def all(self):
        return self.items

    def first(self):
        return self.items[0] if self.items else None


class FakeDB:
    def __init__(self, conversations=(), documents=(), messages=()):
        self.conversations = list(conversations)
        self.documents = list(documents)
        self.messages = list(messages)
        self.added = []
        self.deleted = []

    def query(self, model):
        if model is Conversation:
            return FakeQuery(self.conversations)
        if model is Document:
            return FakeQuery(self.documents)
        if model is ConversationMessage:
            return FakeQuery(self.messages)
        raise AssertionError(f"unexpected model {model!r}")

    def add(self, obj):
        self.added.append(obj)

    def delete(self, obj):
        self.deleted.append(obj)
        if obj in self.conversations:
            self.conversations.remove(obj)

    def commit(self):
        pass

    def rollback(self):
        pass


def make_user():
    return SimpleNamespace(id=1, email="ada@example.com", role="user", token_version=0)


def conversation(conversation_id=1, title="Rollout plan", age_days=0):
    created = datetime.now(timezone.utc) - timedelta(days=age_days)
    return SimpleNamespace(id=conversation_id, title=title, created_at=created, user_id=1)


class ChatPageTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[get_optional_user] = make_user
        self.set_db(FakeDB())
        self.client = TestClient(app)
        # Only the grouping tests care about message timestamps; everything
        # else falls back to the conversation's created_at.
        self.activity = {}
        activity = patch("web.routes.chat.last_activity",
                         side_effect=lambda db, ids: dict(self.activity))
        activity.start()
        self.addCleanup(activity.stop)

    def set_db(self, db):
        def fake_db():
            yield db

        self.db = db
        app.dependency_overrides[get_db] = fake_db

    def tearDown(self):
        app.dependency_overrides.clear()

    def csrf(self):
        return self.client.cookies.get("di_csrf")

    # -- rendering -------------------------------------------------------

    def test_new_chat_renders_the_empty_state(self):
        response = self.client.get("/chat")
        self.assertEqual(response.status_code, 200)
        self.assertIn("What would you like to know?", response.text)
        self.assertIn("Upload a document to start asking questions", response.text)
        self.assertIn('id="composer"', response.text)

    def test_chat_redirects_to_the_latest_conversation(self):
        self.set_db(FakeDB(conversations=[conversation(7)]))
        response = self.client.get("/chat", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/c/7")

    def test_chat_skips_conversations_without_a_question(self):
        self.set_db(FakeDB(conversations=[conversation(9, title="New Chat"),
                                          conversation(7)]))
        response = self.client.get("/chat", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/c/7")

    def test_chat_with_only_empty_conversations_shows_a_blank_desk(self):
        self.set_db(FakeDB(conversations=[conversation(9, title="New Chat")]))
        response = self.client.get("/chat")
        self.assertEqual(response.status_code, 200)
        self.assertIn("What would you like to know?", response.text)

    def test_new_chat_never_redirects_to_an_existing_conversation(self):
        self.set_db(FakeDB(conversations=[conversation(7)]))
        response = self.client.get("/chat/new", follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        self.assertIn("What would you like to know?", response.text)
        self.assertIn('href="/chat/new"', response.text)

    def test_conversation_renders_messages_and_citations(self):
        rows = [
            SimpleNamespace(id=1, role="user", message="What changed?", sources=None,
                            conversation_id=1),
            SimpleNamespace(id=2, role="assistant", message="Launch moved [S1].",
                            conversation_id=1,
                            sources=[{"source_id": "S1", "document_id": 2, "filename": "Q3-plan.pdf",
                                      "page": 4, "excerpt": "Rollback drill first.", "relevance": 0.8}]),
        ]
        self.set_db(FakeDB(conversations=[conversation(1)], messages=rows,
                           documents=[SimpleNamespace(id=2, filename="Q3-plan.pdf", user_id=1)]))
        response = self.client.get("/c/1")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Rollout plan", response.text)
        self.assertIn("Launch moved", response.text)
        self.assertIn('href="#S1"', response.text)
        self.assertIn("Rollback drill first.", response.text)
        self.assertIn("Q3-plan.pdf", response.text)

    def test_history_partial_groups_conversations(self):
        self.set_db(FakeDB(conversations=[
            conversation(3, title="Today chat", age_days=0),
            conversation(2, title="Old chat", age_days=9),
            conversation(1, title="New Chat", age_days=0),
        ]))
        response = self.client.get("/partials/history?current=3")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Today", response.text)
        self.assertIn("Older", response.text)
        self.assertIn("Today chat", response.text)
        self.assertIn("Old chat", response.text)
        self.assertNotIn(">New Chat<", response.text)
        self.assertIn('class="history-item active"', response.text)

    def test_history_groups_by_last_message_not_creation(self):
        self.set_db(FakeDB(conversations=[
            conversation(3, title="Stale but new", age_days=0),
            conversation(2, title="Recently active", age_days=9),
        ]))
        now = datetime.now(timezone.utc)
        self.activity = {3: now - timedelta(days=9), 2: now}
        body = self.client.get("/partials/history").text
        self.assertLess(body.index("Today"), body.index("Recently active"))
        self.assertLess(body.index("Recently active"), body.index("Older"))
        self.assertLess(body.index("Older"), body.index("Stale but new"))

    def test_history_offers_a_delete_button(self):
        self.set_db(FakeDB(conversations=[conversation(3)]))
        response = self.client.get("/partials/history?current=3")
        self.assertIn('action="/c/3/delete"', response.text)
        self.assertIn("data-confirm=", response.text)
        self.assertIn('name="current" value="3"', response.text)
        self.assertIn('name="csrf_token"', response.text)

    def test_chat_page_loads_the_confirmation_script(self):
        response = self.client.get("/chat")
        self.assertIn("/static/js/confirm.js", response.text)

    # -- deleting a conversation ----------------------------------------

    def test_delete_conversation_removes_it(self):
        self.set_db(FakeDB(conversations=[conversation(2)]))
        self.client.get("/chat/new")
        response = self.client.post("/c/2/delete",
                                    data={"csrf_token": self.csrf()},
                                    follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/chat")
        self.assertEqual([chat.id for chat in self.db.deleted], [2])

    def test_delete_conversation_returns_to_the_open_chat(self):
        self.set_db(FakeDB(conversations=[conversation(2), conversation(5)]))
        self.client.get("/chat/new")
        response = self.client.post("/c/2/delete",
                                    data={"csrf_token": self.csrf(), "current": "5"},
                                    follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/c/5")

    def test_delete_conversation_requires_csrf(self):
        self.set_db(FakeDB(conversations=[conversation(2)]))
        self.client.get("/chat/new")
        response = self.client.post("/c/2/delete", follow_redirects=False)
        self.assertEqual(response.status_code, 400)

    def test_cannot_delete_another_users_conversation(self):
        foreign = conversation(2)
        foreign.user_id = 2
        self.set_db(FakeDB(conversations=[foreign]))
        self.client.get("/chat/new")
        response = self.client.post("/c/2/delete",
                                    data={"csrf_token": self.csrf()},
                                    follow_redirects=False)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.db.deleted, [])

    # -- streaming composer ----------------------------------------------

    def test_turn_requires_a_csrf_token(self):
        self.client.get("/chat")
        response = self.client.post("/partials/chat/turn",
                                    data={"question": "Hi", "conversation_id": ""})
        self.assertEqual(response.status_code, 400)

    def test_first_turn_creates_a_conversation_and_streams(self):
        self.client.get("/chat")

        def fake_stream(db, *, user_id, conversation, question, document_ids):
            yield "status", {"phase": "rewriting"}
            yield "sources", [{"source_id": "S1"}]
            yield "token", {"text": "Hello"}
            yield "done", {"answer": "Hello", "sources": [], "retrieval_ms": 1.0,
                           "generation_ms": 2.0, "insufficient_evidence": False,
                           "assistant_message_id": 5}

        created = SimpleNamespace(id=99, title="New Chat", user_id=1, created_at=datetime.now(timezone.utc))
        with patch("web.routes.chat.Conversation", return_value=created), \
             patch("web.routes.chat.stream_turn", side_effect=fake_stream):
            response = self.client.post("/partials/chat/turn", data={
                "question": "What changed?", "conversation_id": "",
                "csrf_token": self.csrf(),
            })

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/event-stream", response.headers["content-type"])
        self.assertEqual(response.headers["x-accel-buffering"], "no")

        blocks = response.text.strip().split("\n\n")
        self.assertTrue(blocks[0].startswith("event: conversation"))
        self.assertIn('"id": 99', blocks[0])
        self.assertIn("event: token", response.text)
        self.assertIn("event: done", response.text)
        self.assertEqual(self.db.added[0].user_id, 1)

    def test_turn_on_existing_conversation_has_no_conversation_event(self):
        self.client.get("/chat")
        self.set_db(FakeDB(conversations=[conversation(5)]))

        def fake_stream(db, *, user_id, conversation, question, document_ids):
            yield "token", {"text": "Hi"}
            yield "done", {"answer": "Hi", "sources": [], "retrieval_ms": 0,
                           "generation_ms": 0, "insufficient_evidence": True,
                           "assistant_message_id": 1}

        with patch("web.routes.chat.stream_turn", side_effect=fake_stream):
            response = self.client.post("/partials/chat/turn", data={
                "question": "Again?", "conversation_id": "5", "csrf_token": self.csrf(),
            })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("event: conversation", response.text)
        self.assertIn("event: done", response.text)


class HelperTests(unittest.TestCase):
    def test_bucket_boundaries(self):
        self.assertEqual(bucket(datetime.now(timezone.utc)), 0)
        self.assertEqual(bucket(datetime.now(timezone.utc) - timedelta(days=1)), 1)
        self.assertEqual(bucket(datetime.now(timezone.utc) - timedelta(days=3)), 2)
        self.assertEqual(bucket(datetime.now(timezone.utc) - timedelta(days=30)), 3)
        self.assertEqual(bucket(None), 0)

    def test_citations_link_and_escape(self):
        result = str(citations("<script>x</script> moved [S1] and [S2]."))
        self.assertIn("&lt;script&gt;", result)
        self.assertIn('<a href="#S1">S1</a>', result)
        self.assertIn('<a href="#S2">S2</a>', result)

    def test_answer_markdown_formats_safe_model_output(self):
        result = str(answer_markdown(
            "The **RAG project** uses `pgvector`.\n\n- Ingestion\n- Retrieval [S1]"
        ))
        self.assertIn("<strong>RAG project</strong>", result)
        self.assertIn("<code>pgvector</code>", result)
        self.assertIn('<ul class="answer-list">', result)
        self.assertIn('<a href="#S1">S1</a>', result)
        self.assertNotIn("<script>", result)


if __name__ == "__main__":
    unittest.main()
