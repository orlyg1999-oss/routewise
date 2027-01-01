"""HTTPS-only session cookie, and screens that browsers always revalidate."""
import os
import tempfile

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from app.api import auth  # noqa: E402
from app.main import app  # noqa: E402
from tests.auth_helpers import MANAGER, as_manager  # noqa: E402


def test_when_the_cookie_is_https_only():
    assert auth.secure_cookie({"ROUTEWISE_SECURE_COOKIE": "1"})
    assert auth.secure_cookie({"RAILWAY_ENVIRONMENT_NAME": "production"})
    assert not auth.secure_cookie({"RAILWAY_ENVIRONMENT_NAME": "production", "ROUTEWISE_SECURE_COOKIE": "0"})
    assert not auth.secure_cookie({})


def test_login_cookie_has_the_secure_flag(monkeypatch):
    c = as_manager(TestClient(app))
    monkeypatch.setattr(auth, "SECURE_COOKIE", True)
    r = c.post("/api/auth/login", json={"username": MANAGER["username"], "password": MANAGER["password"]})
    cookie = r.headers["set-cookie"].lower()
    assert "secure" in cookie and "httponly" in cookie


def test_screens_are_revalidated():
    c = TestClient(app)
    for name in ("login.html", "manager.js", "style.css"):
        r = c.get(f"/static/{name}")
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"
        again = c.get(f"/static/{name}", headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"


def test_caddy_sends_the_same_header():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "Caddyfile")
    with open(path, encoding="utf-8") as f:
        assert 'header Cache-Control "no-cache"' in f.read()


def test_when_the_first_manager_needs_a_setup_code():
    assert auth.setup_code({}) is None
    assert auth.setup_code({"ROUTEWISE_SETUP_CODE": " abc "}) == "abc"
    assert auth.setup_code({"RAILWAY_ENVIRONMENT_NAME": "production"}) == ""
    assert auth.setup_code({"RAILWAY_ENVIRONMENT_NAME": "production", "ROUTEWISE_SETUP_CODE": "abc"}) == "abc"


def test_setup_refuses_a_missing_or_wrong_code(monkeypatch):
    created = []
    monkeypatch.setattr(auth, "_user_count", lambda conn: 0)
    monkeypatch.setattr(auth, "_create_user", lambda conn, body: created.append(body) or {"id": 1, "username": "x"})
    monkeypatch.setattr(auth, "_log_in", lambda *a: None)
    c = TestClient(app)
    body = {"username": "first", "full_name": "ראשונה", "password": "first-pass-1"}

    monkeypatch.setattr(auth, "SETUP_CODE", "")  # on Railway, and nobody set a code yet
    assert c.get("/api/auth/status").json() == {"setup_needed": True, "setup_code_needed": True}
    assert c.post("/api/auth/setup", json=body).status_code == 403

    monkeypatch.setattr(auth, "SETUP_CODE", "קוד-סודי")
    assert c.post("/api/auth/setup", json=body).status_code == 403
    assert c.post("/api/auth/setup", json={**body, "setup_code": "wrong"}).status_code == 403
    assert created == []
    assert c.post("/api/auth/setup", json={**body, "setup_code": "קוד-סודי"}).status_code == 200
    assert created[0].role == "manager"

    monkeypatch.setattr(auth, "SETUP_CODE", None)  # localhost: no code
    assert c.post("/api/auth/setup", json=body).status_code == 200
