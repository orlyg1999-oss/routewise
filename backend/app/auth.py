"""Password hashing, login sessions and role checks.

Roles: `manager` (assessment manager, sees everything) and `surveyor` (linked to one row of
`surveyors`; sees and marks only that surveyor's routes).
"""
import hashlib
import hmac
import math
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request

from .db import get_conn

COOKIE = "rw_session"
SESSION_HOURS = 12
ROLES = {"manager", "surveyor"}
MIN_PASSWORD = 8
# Brute-force guard: after this many failed logins in a row, the username is locked for LOCK_MINUTES.
MAX_FAILED_LOGINS = 5
LOCK_MINUTES = 15
# A browser that has logged in before is counted on its own, so nobody can lock a user out of their own
# computer by failing on purpose from somewhere else.
DEVICE_COOKIE = "rw_device"
DEVICE_DAYS = 90

_UTC_FMT = "%Y-%m-%dT%H:%M:%S"

_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(got.hex(), digest)
    except (ValueError, TypeError):
        return False


# Spent on unknown usernames, so a failed login takes the same time either way.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


def _utc(dt: datetime | None = None) -> str:
    return (dt or datetime.now(timezone.utc)).strftime(_UTC_FMT)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def public_user(u) -> dict:
    return {"id": u["id"], "username": u["username"], "full_name": u["full_name"], "role": u["role"],
            "surveyor_id": u["surveyor_id"], "active": bool(u["active"])}


def authenticate(conn, username: str, password: str):
    u = conn.execute("SELECT * FROM users WHERE username = ?", (username.strip().lower(),)).fetchone()
    if not u:
        verify_password(password, _DUMMY_HASH)
        return None
    if not verify_password(password, u["password_hash"]) or not u["active"]:
        return None
    return u


def surveyor_deactivated(conn, user) -> bool:
    """Is this the login of a field surveyor the manager has deactivated? They may not enter the system."""
    if user["surveyor_id"] is None:
        return False
    s = conn.execute("SELECT active FROM surveyors WHERE id = ?", (user["surveyor_id"],)).fetchone()
    return not s or not s["active"]


def _parse_utc(s: str) -> datetime:
    return datetime.strptime(s, _UTC_FMT).replace(tzinfo=timezone.utc)


def _norm(username: str) -> str:
    return username.strip().lower()


def _device_known(conn, username: str, device: str | None) -> bool:
    return bool(device) and conn.execute(
        """SELECT 1 AS ok FROM known_devices d JOIN users u ON u.id = d.user_id
           WHERE d.token_hash = ? AND u.username = ? AND d.expires_at > ?""",
        (_token_hash(device), _norm(username), _utc())).fetchone() is not None


def attempts_key(conn, username: str, device: str | None) -> str:
    """Under which name failed logins are counted: the username, or the username on this known browser."""
    name = _norm(username)
    return f"{name}|{_token_hash(device)}" if _device_known(conn, name, device) else name


def remember_device(conn, user, device: str | None) -> str | None:
    """After a successful login: a new token for the device cookie, or None if this browser is already known."""
    if _device_known(conn, user["username"], device):
        return None
    now = datetime.now(timezone.utc)
    conn.execute("DELETE FROM known_devices WHERE expires_at < ?", (_utc(now),))
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO known_devices(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                 (_token_hash(token), user["id"], _utc(now + timedelta(days=DEVICE_DAYS))))
    return token


def reset_login_guard(conn, user) -> None:
    """After a password reset: lift every lock of this user and forget their known browsers."""
    name = _norm(user["username"])
    conn.execute("DELETE FROM login_attempts WHERE username = ? OR substr(username, 1, ?) = ?",
                 (name, len(name) + 1, name + "|"))
    conn.execute("DELETE FROM known_devices WHERE user_id = ?", (user["id"],))


def lock_seconds_left(conn, username: str) -> int:
    """How long this name (see attempts_key) is still locked out of login (0 = not locked)."""
    row = conn.execute("SELECT locked_until FROM login_attempts WHERE username = ?", (_norm(username),)).fetchone()
    if not row or not row["locked_until"]:
        return 0
    left = (_parse_utc(row["locked_until"]) - datetime.now(timezone.utc)).total_seconds()
    return max(0, math.ceil(left))


def record_failed_login(conn, username: str) -> int:
    """Count one failed login and lock the username once it reaches MAX_FAILED_LOGINS.

    Failures older than LOCK_MINUTES no longer count, so the count also starts over after a lock ends.
    Unknown usernames are counted too, so the answer doesn't reveal which usernames exist.
    Returns the number of failures in a row.
    """
    name, now = _norm(username), datetime.now(timezone.utc)
    conn.execute("DELETE FROM login_attempts WHERE last_failed_at < ?", (_utc(now - timedelta(days=1)),))
    row = conn.execute("SELECT failures, last_failed_at FROM login_attempts WHERE username = ?", (name,)).fetchone()
    recent = row and _parse_utc(row["last_failed_at"]) > now - timedelta(minutes=LOCK_MINUTES)
    failures = row["failures"] + 1 if recent else 1
    locked_until = _utc(now + timedelta(minutes=LOCK_MINUTES)) if failures >= MAX_FAILED_LOGINS else None
    if row:
        conn.execute("UPDATE login_attempts SET failures = ?, last_failed_at = ?, locked_until = ? WHERE username = ?",
                     (failures, _utc(now), locked_until, name))
    else:
        conn.execute("INSERT INTO login_attempts(username, failures, last_failed_at, locked_until) VALUES (?, ?, ?, ?)",
                     (name, failures, _utc(now), locked_until))
    return failures


def clear_failed_logins(conn, username: str) -> None:
    conn.execute("DELETE FROM login_attempts WHERE username = ?", (_norm(username),))


def start_session(conn, user_id: int) -> str:
    now = datetime.now(timezone.utc)
    conn.execute("DELETE FROM auth_tokens WHERE expires_at < ?", (_utc(now),))
    token = secrets.token_urlsafe(32)
    conn.execute("INSERT INTO auth_tokens(token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                 (_token_hash(token), user_id, _utc(now + timedelta(hours=SESSION_HOURS))))
    return token


def end_session(conn, token: str) -> None:
    conn.execute("DELETE FROM auth_tokens WHERE token_hash = ?", (_token_hash(token),))


def end_user_sessions(conn, user_id: int) -> None:
    conn.execute("DELETE FROM auth_tokens WHERE user_id = ?", (user_id,))


def end_surveyor_sessions(conn, surveyor_id: int) -> None:
    conn.execute("DELETE FROM auth_tokens WHERE user_id IN (SELECT id FROM users WHERE surveyor_id = ?)",
                 (surveyor_id,))


def current_user(request: Request) -> dict:
    token = request.cookies.get(COOKIE)
    if token:
        with get_conn() as conn:
            u = conn.execute(
                """SELECT u.* FROM auth_tokens t JOIN users u ON u.id = t.user_id
                   LEFT JOIN surveyors s ON s.id = u.surveyor_id
                   WHERE t.token_hash = ? AND t.expires_at > ? AND u.active = 1
                     AND (u.surveyor_id IS NULL OR s.active = 1)""",
                (_token_hash(token), _utc())).fetchone()
        if u:
            return dict(u)
    raise HTTPException(401, "יש להתחבר למערכת")


def require_manager(user: dict = Depends(current_user)) -> dict:
    if user["role"] != "manager":
        raise HTTPException(403, "אין לך הרשאה למסך הזה")
    return user


def check_surveyor(user: dict, surveyor_id: int) -> None:
    """Surveyors may only act as themselves; managers may act for anyone."""
    if user["role"] != "manager" and user["surveyor_id"] != surveyor_id:
        raise HTTPException(403, "המסלול הזה לא משויך למשתמש שלך")
