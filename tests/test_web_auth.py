"""Page-level tests for cookie authentication and the CSRF double submit."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.database import get_db
from backend.main import app
from web.security import get_optional_user


def user(**overrides):
    values = {"id": 1, "email": "ada@example.com", "role": "user", "token_version": 0,
              "password": "stored-hash"}
    values.update(overrides)
    return SimpleNamespace(**values)


class FakeSession:
    """Minimal session stand-in: the page handlers under test never query."""

    def add(self, obj):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass


class WebAuthTests(unittest.TestCase):
    def setUp(self):
        def fake_db():
            yield FakeSession()

        app.dependency_overrides[get_db] = fake_db
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()

    def csrf(self):
        return self.client.cookies.get("di_csrf")

    def sign_in(self, csrf_token=None, email="ada@example.com", password="correct-password",
                next_url=""):
        return self.client.post(
            "/signin",
            data={"email": email, "password": password,
                  "csrf_token": csrf_token if csrf_token is not None else self.csrf(),
                  "next": next_url},
            follow_redirects=False,
        )

    # -- page rendering -------------------------------------------------

    def test_signin_page_renders_and_sets_csrf_cookie(self):
        response = self.client.get("/signin")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Welcome back", response.text)
        self.assertIn('name="csrf_token"', response.text)
        self.assertTrue(self.csrf())

    def test_static_stylesheet_is_served(self):
        response = self.client.get("/static/css/app.css")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/css", response.headers["content-type"])

    def test_signin_password_has_a_reveal_toggle(self):
        response = self.client.get("/signin")
        self.assertIn('id="password"', response.text)
        self.assertIn('type="password"', response.text)
        self.assertIn('data-reveal="password"', response.text)
        self.assertIn('aria-pressed="false"', response.text)
        self.assertIn('aria-label="Show password"', response.text)
        self.assertIn("/static/js/password-reveal.js", response.text)

    def test_signup_has_a_toggle_for_each_password_field(self):
        response = self.client.get("/signup")
        self.assertIn('data-reveal="password"', response.text)
        self.assertIn('data-reveal="confirm-password"', response.text)
        self.assertIn('name="confirm"', response.text)
        self.assertEqual(response.text.count('aria-label="Show password"'), 2)
        self.assertIn("/static/js/password-reveal.js", response.text)

    def test_password_toggle_script_is_served(self):
        response = self.client.get("/static/js/password-reveal.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["content-type"])
        self.assertIn("data-reveal", response.text)

    def test_protected_page_redirects_to_signin(self):
        response = self.client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/signin")

    def test_signed_in_user_skips_the_signin_page(self):
        app.dependency_overrides[get_optional_user] = lambda: user()
        response = self.client.get("/signin", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/")

    def test_signed_in_user_is_sent_to_the_chat_desk(self):
        app.dependency_overrides[get_optional_user] = lambda: user()
        response = self.client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/chat")

    # -- sign in ---------------------------------------------------------

    def test_signin_rejects_a_missing_csrf_token(self):
        self.client.get("/signin")
        response = self.sign_in(csrf_token="")
        self.assertEqual(response.status_code, 400)
        self.assertIn("session expired", response.text)

    def test_signin_rejects_a_mismatched_csrf_token(self):
        self.client.get("/signin")
        response = self.sign_in(csrf_token="not-the-cookie")
        self.assertEqual(response.status_code, 400)

    def test_signin_rejects_bad_credentials(self):
        self.client.get("/signin")
        with patch("web.routes.auth.find_user", return_value=user()), \
             patch("web.routes.auth.verify_password", return_value=False):
            response = self.sign_in()
        self.assertEqual(response.status_code, 401)
        self.assertIn("Incorrect email or password", response.text)
        self.assertNotIn("di_session", response.cookies)

    def test_signin_sets_an_httponly_session_cookie(self):
        self.client.get("/signin")
        with patch("web.routes.auth.find_user", return_value=user()), \
             patch("web.routes.auth.verify_password", return_value=True), \
             patch("web.routes.auth.create_access_token", return_value="signed.jwt.token"):
            response = self.sign_in()
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/")
        cookie = response.headers["set-cookie"].lower()
        self.assertIn("di_session=signed.jwt.token", cookie)
        self.assertIn("httponly", cookie)
        self.assertIn("samesite=lax", cookie)

    def test_signin_blocks_an_offsite_redirect(self):
        self.client.get("/signin")
        with patch("web.routes.auth.find_user", return_value=user()), \
             patch("web.routes.auth.verify_password", return_value=True), \
             patch("web.routes.auth.create_access_token", return_value="token"):
            response = self.sign_in(next_url="//evil.example")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/")

    def test_signin_honours_a_local_next_path(self):
        self.client.get("/signin")
        with patch("web.routes.auth.find_user", return_value=user()), \
             patch("web.routes.auth.verify_password", return_value=True), \
             patch("web.routes.auth.create_access_token", return_value="token"):
            response = self.sign_in(next_url="/library")
        self.assertEqual(response.headers["location"], "/library")

    # -- sign up ---------------------------------------------------------

    def test_signup_creates_the_account_then_redirects_to_signin(self):
        self.client.get("/signup")
        with patch("web.routes.auth.hash_password", return_value="hashed"):
            response = self.client.post("/signup", data={
                "username": "Ada", "email": "Ada@Example.com",
                "password": "long-password", "confirm": "long-password",
                "csrf_token": self.csrf(),
            }, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/signin?registered=1")

    def test_signup_rejects_mismatched_passwords(self):
        self.client.get("/signup")
        response = self.client.post("/signup", data={
            "username": "Ada", "email": "ada@example.com",
            "password": "long-password", "confirm": "different-password",
            "csrf_token": self.csrf(),
        }, follow_redirects=False)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Passwords do not match", response.text)


if __name__ == "__main__":
    unittest.main()
