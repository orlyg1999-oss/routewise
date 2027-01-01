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


def _own_browser(mgr, username):
    """A new surveyor with a login, and a browser that has already logged in with it."""
    sid = mgr.post("/api/surveyors", json={"name": f"סוקר {username}"}).json()["id"]
    make_surveyor_user(mgr, username, sid)
    c = TestClient(app)
    assert _login(c, username, SURVEYOR_PASSWORD).status_code == 200
    return c


def test_a_stranger_cannot_lock_a_user_out_of_their_own_browser():
    mgr = as_manager(TestClient(app))
    own = _own_browser(mgr, "lock5")
    _fail_until_locked(TestClient(app), "lock5")  # someone else fails on purpose
    assert _login(TestClient(app), "lock5", SURVEYOR_PASSWORD).status_code == 429
    assert _login(own, "lock5", SURVEYOR_PASSWORD).status_code == 200
    # the login above did not lift the stranger's lock
    assert _login(TestClient(app), "lock5", SURVEYOR_PASSWORD).status_code == 429


def test_a_known_browser_is_limited_too_and_only_for_its_own_user():
    mgr = as_manager(TestClient(app))
    _own_browser(mgr, "lock7")
    own = _own_browser(mgr, "lock6")
    _fail_until_locked(own, "lock6")
    assert _login(own, "lock6", SURVEYOR_PASSWORD).status_code == 429
    # for another username it is a browser like any other
    _fail_until_locked(own, "lock7")
    assert _login(TestClient(app), "lock7", SURVEYOR_PASSWORD).status_code == 429
    # a password reset lifts the lock of the known browser as well, and forgets that browser
    user = next(u for u in mgr.get("/api/users").json() if u["username"] == "lock6")
    assert mgr.patch(f"/api/users/{user['id']}", json={"password": "brand-new-pass"}).status_code == 200
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM known_devices WHERE user_id = ?", (user["id"],)).fetchone()["n"] == 0
    assert _login(own, "lock6", "brand-new-pass").status_code == 200
