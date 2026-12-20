"""Password hashing, login sessions and role checks.

Roles: `manager` (assessment manager, sees everything) and `surveyor` (linked to one row of
`surveyors`; sees and marks only that surveyor's routes).
"""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request

from .db import get_conn

COOKIE = "rw_session"
SESSION_HOURS = 12
ROLES = {"manager", "surveyor"}
MIN_PASSWORD = 8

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
    return (dt or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%S")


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


def current_user(request: Request) -> dict:
    token = request.cookies.get(COOKIE)
    if token:
        with get_conn() as conn:
            u = conn.execute(
                """SELECT u.* FROM auth_tokens t JOIN users u ON u.id = t.user_id
                   WHERE t.token_hash = ? AND t.expires_at > ? AND u.active = 1""",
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
