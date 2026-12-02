"""API integration tests against the configured PostgreSQL/pgvector database.

Provider calls remain mocked, but authentication, ownership, ingestion jobs and
conversation persistence use the same database engine as the running service.
Set DATABASE_URL in the environment (or .env) before running this suite.
"""
import os
import unittest
from uuid import uuid4
from unittest.mock import patch
import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient
from backend.database import get_db
from backend.config import get_settings
from backend.main import app
from backend.security import (chat_limiter, login_ip_limiter, login_limiter, register_ip_limiter,
                               register_limiter, SlidingWindowLimiter)
from backend.services.ranking import Candidate

class ApiTests(unittest.TestCase):
    def setUp(self):
        self.settings = patch.dict(os.environ, {
            "JWT_SECRET":"test-only-secret-do-not-use-in-production-123",
            "GROQ_API_KEY":"test-only-groq-key",
        })
        self.settings.start()
        get_settings.cache_clear()
        configured = get_settings().database_url
        if configured.startswith("sqlite"):
            raise RuntimeError("API tests require the PostgreSQL DATABASE_URL from the environment")
        self.engine = create_engine(configured, pool_pre_ping=True)
        login_limiter.reset()
        login_ip_limiter.reset()
        register_limiter.reset()
        register_ip_limiter.reset()
        chat_limiter.reset()
        self.factory = sessionmaker(bind=self.engine)
        def db():
            with self.factory() as session:
                yield session
        app.dependency_overrides[get_db] = db
        self.client = TestClient(app)
        self.test_id = uuid4().hex[:12]
        self.email = f"codex-test-{self.test_id}@example.com"
        self.other_email = f"codex-other-{self.test_id}@example.com"
        result = self.client.post("/register", json={"username":"Test","email":self.email,"password":"long-test-password"})
        self.assertEqual(result.status_code, 201)
        result = self.client.post("/login", data={"username":self.email,"password":"long-test-password"})
        self.assertEqual(result.status_code, 200)
        self.headers = {"Authorization":"Bearer "+result.json()["access_token"]}

    def tearDown(self):
        with self.engine.begin() as db:
            user_ids = [row[0] for row in db.execute(
                text("SELECT id FROM users WHERE email IN (:email, :other_email)"),
                {"email": self.email, "other_email": self.other_email},
            )]
            if user_ids:
                # PostgreSQL ARRAY parameters keep cleanup scoped to this run.
                params = {"ids": user_ids}
                db.execute(text("DELETE FROM conversation_messages WHERE conversation_id IN (SELECT id FROM conversations WHERE user_id = ANY(:ids))"), params)
                db.execute(text("DELETE FROM conversations WHERE user_id = ANY(:ids)"), params)
                db.execute(text("DELETE FROM document_chunks WHERE document_id IN (SELECT id FROM documents WHERE user_id = ANY(:ids))"), params)
                db.execute(text("DELETE FROM documents WHERE user_id = ANY(:ids)"), params)
                db.execute(text("DELETE FROM ingestion_jobs WHERE user_id = ANY(:ids)"), params)
                db.execute(text("DELETE FROM users WHERE id = ANY(:ids)"), params)
        app.dependency_overrides.clear()
        self.engine.dispose()
        self.settings.stop()
        get_settings.cache_clear()
        login_limiter.reset()
        login_ip_limiter.reset()
        register_limiter.reset()
        register_ip_limiter.reset()
        chat_limiter.reset()

    def test_conversation_round_trip(self):
        chat = self.client.post("/conversations/start", headers=self.headers).json()
        candidate = Candidate(1, 1, "example.pdf", 2, "Python supports decorators.", .8)
        with patch("backend.api.conversations.retrieve", return_value=[candidate]), patch("backend.api.conversations.generate", return_value="Python supports decorators [S1]."):
            result = self.client.post("/conversations/chat", headers=self.headers, json={"conversation_id":chat["conversation_id"],"question":"What does Python support?"})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["sources"][0]["page"], 2)
        history = self.client.get(f"/conversations/messages/{chat['conversation_id']}", headers=self.headers).json()
        self.assertEqual(len(history), 2)
        self.assertEqual(history[1]["sources"][0]["filename"], "example.pdf")

    def test_user_registration_role(self):
        from backend.models import User
        with self.factory() as db:
            user = db.query(User).filter_by(email=self.email).one()
            self.assertEqual(user.role, "user")
            self.assertNotEqual(user.password, "long-test-password")
            self.assertEqual(user.token_version, 0)
        self.assertEqual(self.client.get("/documents", headers=self.headers).status_code, 200)
        profile = self.client.get("/me", headers=self.headers)
        self.assertEqual(profile.status_code, 200)
        self.assertEqual(profile.json()["email"], self.email)
        self.assertEqual(profile.json()["role"], "user")

    def test_documents_and_ingestion_jobs_are_account_scoped(self):
        from backend.models import Document, IngestionJob, User

        with self.factory() as db:
            first_user = db.query(User).filter_by(email=self.email).one()
            first_user_id = first_user.id
            # Insert the job directly rather than through /upload: a pending
            # job would be claimed by the live ingestion worker, which then
            # holds row locks that make this test's cleanup wait on an
            # external process.
            db.add(IngestionJob(user_id=first_user.id, filename="mine.txt",
                                payload=b"my private document", status="completed"))
            first_job = db.query(IngestionJob).filter_by(
                filename="mine.txt", user_id=first_user.id).one()
            self.assertEqual(first_job.user_id, first_user.id)

            from backend.auth import hash_password
            other_user = User(username="Other", email=self.other_email,
                              password=hash_password("other-password"), role="user")
            db.add(other_user)
            db.flush()
            db.add(Document(user_id=other_user.id, title="secret", filename="secret.txt", sha256="other-hash"))
            db.add(IngestionJob(user_id=other_user.id, filename="secret.txt",
                                payload=b"secret", status="completed"))
            other_user_id = other_user.id
            db.commit()

        # Identical content can be independently owned and deduplicated by
        # each account without exposing the other's document record.
        from hashlib import sha256
        digest = sha256(b"identical content").hexdigest()
        with self.factory() as db:
            db.add_all([
                Document(user_id=first_user_id, title="same", filename="same.txt", sha256=digest),
                Document(user_id=other_user_id, title="same", filename="same.txt", sha256=digest),
            ])
            db.commit()
        other_login = self.client.post("/login", data={"username": self.other_email, "password": "other-password"})
        self.assertEqual(other_login.status_code, 200)
        other_headers = {"Authorization": "Bearer " + other_login.json()["access_token"]}

        own_docs = self.client.get("/documents", headers=self.headers).json()
        other_docs = self.client.get("/documents", headers=other_headers).json()
        self.assertEqual([doc["filename"] for doc in own_docs], ["same.txt"])
        self.assertEqual([doc["filename"] for doc in other_docs], ["same.txt", "secret.txt"])
        own_jobs = self.client.get("/ingest/jobs", headers=self.headers).json()
        other_jobs = self.client.get("/ingest/jobs", headers=other_headers).json()
        self.assertEqual([job["filename"] for job in own_jobs], ["mine.txt"])
        self.assertEqual([job["filename"] for job in other_jobs], ["secret.txt"])

    def test_chat_retrieval_is_scoped_to_authenticated_user_and_selected_documents(self):
        chat = self.client.post("/conversations/start", headers=self.headers).json()
        with patch("backend.api.conversations.retrieve", return_value=[]) as retrieve_mock:
            response = self.client.post("/conversations/chat", headers=self.headers, json={
                "conversation_id": chat["conversation_id"], "question": "Find my document", "document_ids": [91],
            })
        self.assertEqual(response.status_code, 200)
        from backend.models import User
        with self.factory() as db:
            own_user_id = db.query(User).filter_by(email=self.email).one().id
        self.assertEqual(retrieve_mock.call_args.kwargs["user_id"], own_user_id)
        self.assertEqual(retrieve_mock.call_args.kwargs["document_ids"], [91])

    def test_retrieval_sql_always_filters_by_document_owner(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from backend.services import retrieval

        db = Mock()
        db.execute.return_value = []
        settings = SimpleNamespace(
            candidate_count=24, min_cosine_similarity=0.35, enable_hybrid=False,
            enable_reranking=False, top_k=5,
        )
        with patch.object(retrieval, "get_settings", return_value=settings), \
             patch.object(retrieval, "embed_query", return_value=[0.0] * 384):
            self.assertEqual(retrieval.retrieve(db, "private query", user_id=42, document_ids=[9]), [])

        sql = str(db.execute.call_args.args[0])
        params = db.execute.call_args.args[1]
        self.assertIn("d.user_id=:user_id", sql)
        self.assertEqual(params["user_id"], 42)
        self.assertEqual(params["document_ids"], [9])

    def test_chat_listing(self):
        self.assertEqual(self.client.post("/conversations/start", headers=self.headers).status_code, 201)
        self.assertEqual(len(self.client.get("/conversations/list", headers=self.headers).json()), 1)

    def test_logout_revokes_existing_token(self):
        self.assertEqual(self.client.post("/logout", headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get("/conversations/list", headers=self.headers).status_code, 401)

    def test_security_headers(self):
        response = self.client.get("/conversations/list", headers=self.headers)
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertEqual(response.headers["cache-control"], "no-store")

    def test_blank_inputs_are_rejected(self):
        response = self.client.post("/register", json={"username":"   ","email":"blank@example.com","password":"long-test-password"})
        self.assertEqual(response.status_code, 422)
        chat = self.client.post("/conversations/start", headers=self.headers).json()
        response = self.client.post("/conversations/chat", headers=self.headers,
                                    json={"conversation_id":chat["conversation_id"],"question":"   "})
        self.assertEqual(response.status_code, 422)

    def test_failed_generation_drops_the_unanswered_question(self):
        chat = self.client.post("/conversations/start", headers=self.headers).json()
        with patch("backend.api.conversations.retrieve", return_value=[]), \
             patch("backend.api.conversations.generate", side_effect=httpx.HTTPError("unavailable")):
            response = self.client.post("/conversations/chat", headers=self.headers,
                                        json={"conversation_id":chat["conversation_id"],"question":"Will this persist?"})
        self.assertEqual(response.status_code, 503)
        history = self.client.get(f"/conversations/messages/{chat['conversation_id']}", headers=self.headers).json()
        self.assertEqual(history, [])
        listing = self.client.get("/conversations/list", headers=self.headers).json()
        self.assertEqual(listing[0]["title"], "New Chat")

    def test_failed_turn_keeps_the_earlier_exchange(self):
        chat = self.client.post("/conversations/start", headers=self.headers).json()
        candidate = Candidate(1, 1, "example.pdf", 2, "Python supports decorators.", .8)
        with patch("backend.api.conversations.retrieve", return_value=[candidate]), \
             patch("backend.api.conversations.generate", return_value="Python supports decorators [S1]."):
            self.client.post("/conversations/chat", headers=self.headers,
                             json={"conversation_id":chat["conversation_id"],
                                   "question":"What does Python support?"})
        with patch("backend.api.conversations.retrieve", return_value=[]), \
             patch("backend.api.conversations.generate", side_effect=httpx.HTTPError("unavailable")):
            response = self.client.post("/conversations/chat", headers=self.headers,
                                        json={"conversation_id":chat["conversation_id"],
                                              "question":"And now?"})
        self.assertEqual(response.status_code, 503)
        history = self.client.get(f"/conversations/messages/{chat['conversation_id']}", headers=self.headers).json()
        self.assertEqual([row["role"] for row in history], ["user", "assistant"])
        self.assertEqual(history[0]["message"], "What does Python support?")
        listing = self.client.get("/conversations/list", headers=self.headers).json()
        self.assertEqual(listing[0]["title"], "What does Python support?")

    def test_login_rate_limit(self):
        with patch("backend.api.auth.login_limiter", SlidingWindowLimiter(limit=1, window_seconds=60)):
            self.assertEqual(self.client.post("/login", data={"username":self.email,"password":"wrong-password"}).status_code, 401)
            response = self.client.post("/login", data={"username":self.email,"password":"wrong-password"})
        self.assertEqual(response.status_code, 429)
        self.assertIn("retry-after", response.headers)
