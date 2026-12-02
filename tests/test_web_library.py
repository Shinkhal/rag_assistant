"""Page tests for the document library, ingestion polling and the admin view."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from backend.config import get_settings
from backend.database import get_db
from backend.main import app
from backend.models import Document
from web.security import get_optional_user


class FakeQuery:
    def __init__(self, items):
        self.items = list(items)

    def filter_by(self, **kwargs):
        return self

    def order_by(self, *args):
        return self

    def all(self):
        return self.items

    def first(self):
        return self.items[0] if self.items else None


class FakeDB:
    def __init__(self, documents=()):
        self.documents = list(documents)
        self.deleted = []

    def query(self, model):
        if model is Document:
            return FakeQuery(self.documents)
        raise AssertionError(f"unexpected model {model!r}")

    def get(self, model, pk):
        return None

    def delete(self, obj):
        self.deleted.append(obj)

    def commit(self):
        pass

    def rollback(self):
        pass


def make_user(role="user"):
    return SimpleNamespace(id=1, email="ada@example.com", role=role, token_version=0)


def document(document_id=2, filename="Q3-plan.pdf"):
    return SimpleNamespace(id=document_id, filename=filename, user_id=1, storage_key=None)


def job(status="completed", chunks=12, error=None):
    return {"job_id": 1, "filename": "Q3-plan.pdf", "status": status,
            "chunks_stored": chunks, "error": error, "worker_online": True,
            "worker_last_seen": None}


class LibraryTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[get_optional_user] = make_user
        self.set_db(FakeDB([document()]))
        self.client = TestClient(app)
        # The page always renders the queue; individual tests opt into jobs.
        idle = patch("web.routes.library.list_jobs", return_value=[])
        idle.start()
        self.addCleanup(idle.stop)

    def set_db(self, db):
        def fake_db():
            yield db

        self.db = db
        app.dependency_overrides[get_db] = fake_db

    def tearDown(self):
        app.dependency_overrides.clear()

    def csrf(self):
        return self.client.cookies.get("di_csrf")

    # -- page ------------------------------------------------------------

    def test_library_renders_documents_and_upload_status(self):
        with patch("web.routes.library.list_jobs", return_value=[job(status="pending")]):
            response = self.client.get("/library")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Bring your documents together.", response.text)
        self.assertIn("Q3-plan.pdf", response.text)
        self.assertIn("Uploads in progress", response.text)
        self.assertIn("Upload and start indexing", response.text)
        self.assertIn('href="/chat"', response.text)
        self.assertNotIn("Chunks", response.text)
        self.assertNotIn("Worker", response.text)

    def test_library_shows_the_upload_notice(self):
        with patch("web.routes.library.list_jobs", return_value=[]):
            response = self.client.get("/library?queued=2&failed=0")
        self.assertIn("Queued 2 documents", response.text)

    def test_upload_card_offers_drag_and_drop(self):
        with patch("web.routes.library.list_jobs", return_value=[]):
            response = self.client.get("/library")
        self.assertIn("data-dropzone", response.text)
        self.assertIn("data-upload ", response.text)
        self.assertIn('class="drop-target"', response.text)
        self.assertIn("Drag documents here", response.text)
        self.assertIn('name="files"', response.text)
        self.assertIn("multiple", response.text)
        self.assertIn('id="file-input"', response.text)
        self.assertIn("/static/js/upload-drop.js", response.text)
        self.assertIn(f'data-max-bytes="{get_settings().max_upload_bytes}"', response.text)

    def test_jobs_partial_marks_an_active_queue(self):
        with patch("web.routes.library.list_jobs", return_value=[job(status="processing")]):
            response = self.client.get("/partials/jobs")
        self.assertIn('data-active="1"', response.text)
        self.assertIn("Indexing", response.text)

    def test_jobs_partial_marks_an_idle_queue(self):
        with patch("web.routes.library.list_jobs", return_value=[job()]):
            response = self.client.get("/partials/jobs")
        self.assertIn('data-active="0"', response.text)
        self.assertIn("Nothing is waiting here", response.text)
        self.assertNotIn("chunks", response.text.lower())

    # -- upload ----------------------------------------------------------

    def test_upload_queues_each_file(self):
        self.client.get("/library")
        with patch("web.routes.library.queue_document", return_value=SimpleNamespace(id=9)) as queue:
            response = self.client.post(
                "/library/upload",
                data={"csrf_token": self.csrf()},
                files=[("files", ("a.pdf", b"%PDF-1.4 doc", "application/pdf")),
                       ("files", ("b.txt", b"notes", "text/plain"))],
                follow_redirects=False,
            )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/library?queued=2&failed=0")
        self.assertEqual(queue.call_count, 2)

    def test_upload_requires_csrf(self):
        self.client.get("/library")
        response = self.client.post(
            "/library/upload",
            files=[("files", ("a.pdf", b"%PDF-1.4 doc", "application/pdf"))],
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 400)

    def test_upload_counts_rejected_files(self):
        self.client.get("/library")
        with patch("web.routes.library.queue_document",
                   side_effect=HTTPException(413, "too big")):
            response = self.client.post(
                "/library/upload",
                data={"csrf_token": self.csrf()},
                files=[("files", ("big.pdf", b"%PDF-1.4 doc", "application/pdf"))],
                follow_redirects=False,
            )
        self.assertEqual(response.headers["location"], "/library?queued=0&failed=1")

    # -- deletion --------------------------------------------------------

    def test_delete_removes_the_document(self):
        self.client.get("/library")
        with patch("web.routes.library.remove_document") as remove:
            response = self.client.post("/library/documents/2/delete",
                                        data={"csrf_token": self.csrf()},
                                        follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/library?deleted=1")
        remove.assert_called_once()

    def test_delete_requires_csrf(self):
        self.client.get("/library")
        response = self.client.post("/library/documents/2/delete", follow_redirects=False)
        self.assertEqual(response.status_code, 400)


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.set_user(make_user(role="admin"))
        app.dependency_overrides[get_db] = lambda: iter([object()])
        self.client = TestClient(app)

    def set_user(self, user):
        app.dependency_overrides[get_optional_user] = lambda: user

    def tearDown(self):
        app.dependency_overrides.clear()

    def test_admin_page_renders_health_and_settings(self):
        response = self.client.get("/admin")
        self.assertEqual(response.status_code, 200)
        self.assertIn("System status", response.text)
        self.assertIn("PostgreSQL with pgvector", response.text)
        self.assertIn("Hybrid search", response.text)
        self.assertIn('href="/library"', response.text)

    def test_non_admin_is_redirected_to_chat(self):
        self.set_user(make_user(role="user"))
        response = self.client.get("/admin", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/chat")


if __name__ == "__main__":
    unittest.main()
