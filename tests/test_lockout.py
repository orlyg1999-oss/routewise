"""Brute-force guard: a username is locked for a while after too many failed logins."""
import os
import tempfile

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from app.auth import LOCK_MINUTES, MAX_FAILED_LOGINS  # noqa: E402
from app.db import get_conn  # noqa: E402
from app.main import app  # noqa: E402
from tests.auth_helpers import SURVEYOR_PASSWORD, as_manager, make_surveyor_user  # noqa: E402


def _login(client, username, password):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def _fail_until_locked(client, username):
    for i in range(MAX_FAILED_LOGINS - 1):
        r = _login(client, username, "wrong-password")
        assert r.status_code == 401, r.text
    r = _login(client, username, "wrong-password")
    assert r.status_code == 429, r.text
    return r


def _expire_lock(username):
    """Pretend the lock (and the failures) happened long ago."""
    with get_conn() as conn:
        conn.execute("UPDATE login_attempts SET locked_until = ?, last_failed_at = ? WHERE username = ?",
                     ("2000-01-01T00:00:00", "2000-01-01T00:00:00", username))


def test_locks_after_too_many_failures_even_with_right_password():
    mgr = as_manager(TestClient(app))
    make_surveyor_user(mgr, "lock1", 4)
    c = TestClient(app)
    r = _fail_until_locked(c, "lock1")
    assert int(r.headers["Retry-After"]) > (LOCK_MINUTES - 1) * 60
    assert str(LOCK_MINUTES) in r.json()["detail"]
    # the right password does not get in while locked, and the lock is per username
    assert _login(c, "lock1", SURVEYOR_PASSWORD).status_code == 429
    assert _login(c, "LOCK1 ", SURVEYOR_PASSWORD).status_code == 429


def test_warns_before_locking():
    c = TestClient(app)
    details = [_login(c, "warned", "x").json()["detail"] for _ in range(MAX_FAILED_LOGINS - 1)]
    assert "נשארו" not in details[0]
    assert "נשארו 2" in details[-2]
    assert "נשאר ניסיון אחד" in details[-1]


def test_unknown_usernames_lock_the_same_way():
    """Otherwise the answer would reveal which usernames exist."""
    _fail_until_locked(TestClient(app), "no-such-user")


def test_lock_ends_after_the_wait():
    mgr = as_manager(TestClient(app))
    make_surveyor_user(mgr, "lock2", 5)
    c = TestClient(app)
    _fail_until_locked(c, "lock2")
    _expire_lock("lock2")
    assert _login(c, "lock2", SURVEYOR_PASSWORD).status_code == 200
    # the count started over: one more failure is not a lock
    assert _login(c, "lock2", "wrong-password").status_code == 401


def test_success_resets_the_count():
    mgr = as_manager(TestClient(app))
    make_surveyor_user(mgr, "lock3", 6)
    c = TestClient(app)
    for _ in range(MAX_FAILED_LOGINS - 1):
        assert _login(c, "lock3", "wrong-password").status_code == 401
    assert _login(c, "lock3", SURVEYOR_PASSWORD).status_code == 200
    for _ in range(MAX_FAILED_LOGINS - 1):
        assert _login(c, "lock3", "wrong-password").status_code == 401


def test_manager_sees_lock_and_password_reset_lifts_it():
    mgr = as_manager(TestClient(app))
    make_surveyor_user(mgr, "lock4", 7)
    _fail_until_locked(TestClient(app), "lock4")
    user = next(u for u in mgr.get("/api/users").json() if u["username"] == "lock4")
    assert user["locked"] is True
    assert mgr.patch(f"/api/users/{user['id']}", json={"password": "brand-new-pass"}).status_code == 200
    assert next(u for u in mgr.get("/api/users").json() if u["username"] == "lock4")["locked"] is False
    assert _login(TestClient(app), "lock4", "brand-new-pass").status_code == 200
