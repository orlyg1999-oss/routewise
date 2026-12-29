"""Login, logout, first-run setup and user management (managers only)."""
import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from ..auth import (COOKIE, LOCK_MINUTES, MAX_FAILED_LOGINS, MIN_PASSWORD, ROLES, SESSION_HOURS,
                    authenticate, clear_failed_logins, current_user, end_session, end_user_sessions,
                    hash_password, lock_seconds_left, public_user, record_failed_login, require_manager,
                    start_session, surveyor_deactivated, _utc)
from ..db import get_conn

router = APIRouter(prefix="/api")


def secure_cookie(env) -> bool:
    """Send the session cookie over HTTPS only? ROUTEWISE_SECURE_COOKIE (1/0) decides. When it is not set:
    yes on Railway, which always serves HTTPS and sets RAILWAY_ENVIRONMENT_NAME, and no on localhost."""
    value = env.get("ROUTEWISE_SECURE_COOKIE", "").strip()
    return value == "1" if value else bool(env.get("RAILWAY_ENVIRONMENT_NAME"))


SECURE_COOKIE = secure_cookie(os.environ)


class LoginIn(BaseModel):
    username: str
    password: str


class NewUserIn(BaseModel):
    username: str
    full_name: str
    password: str
    role: str = "surveyor"
    surveyor_id: int | None = None


class UserPatch(BaseModel):
    active: bool | None = None
    password: str | None = None


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(COOKIE, token, max_age=SESSION_HOURS * 3600, httponly=True,
                        samesite="lax", secure=SECURE_COOKIE, path="/")


def _user_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]


def _check_password(pw: str) -> None:
    if len(pw) < MIN_PASSWORD:
        raise HTTPException(400, f"הסיסמה צריכה להכיל לפחות {MIN_PASSWORD} תווים")


def _create_user(conn, body: NewUserIn) -> dict:
    username = body.username.strip().lower()
    full_name = " ".join(body.full_name.split())
    if not username or not full_name:
        raise HTTPException(400, "יש למלא שם משתמש ושם מלא")
    if body.role not in ROLES:
        raise HTTPException(400, "תפקיד לא חוקי")
    _check_password(body.password)
    surveyor_id = None
    if body.role == "surveyor":
        if body.surveyor_id is None:
            raise HTTPException(400, "יש לבחור לאיזה סוקר שייך המשתמש")
        s = conn.execute("SELECT active FROM surveyors WHERE id = ?", (body.surveyor_id,)).fetchone()
        if not s:
            raise HTTPException(400, "הסוקר לא נמצא")
        if not s["active"]:
            raise HTTPException(400, "הסוקר מושבת. כדי ליצור לו משתמש צריך קודם להפעיל אותו")
        if conn.execute("SELECT id FROM users WHERE surveyor_id = ?", (body.surveyor_id,)).fetchone():
            raise HTTPException(409, "לסוקר הזה כבר יש משתמש")
        surveyor_id = body.surveyor_id
    if conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone():
        raise HTTPException(409, "שם המשתמש הזה כבר קיים")
    cur = conn.execute(
        "INSERT INTO users(username, full_name, password_hash, role, surveyor_id, active, created_at) VALUES (?, ?, ?, ?, ?, 1, ?)",
        (username, full_name, hash_password(body.password), body.role, surveyor_id, _utc()))
    return public_user(conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone())


@router.get("/auth/status")
def auth_status():
    with get_conn() as conn:
        return {"setup_needed": _user_count(conn) == 0}


@router.post("/auth/setup")
def setup_first_manager(body: NewUserIn, response: Response):
    """Create the first manager account. Works only while there are no users at all."""
    with get_conn() as conn:
        if _user_count(conn) > 0:
            raise HTTPException(409, "המערכת כבר הוגדרה")
        user = _create_user(conn, NewUserIn(**{**body.model_dump(), "role": "manager", "surveyor_id": None}))
        _set_cookie(response, start_session(conn, user["id"]))
    return user


def _locked_message(seconds: int) -> str:
    minutes = max(1, -(-seconds // 60))
    return (f"החשבון ננעל זמנית אחרי {MAX_FAILED_LOGINS} ניסיונות כושלים. "
            f"אפשר לנסות שוב בעוד {minutes} דקות, או לבקש מהמנהל לאפס את הסיסמה.")


@router.post("/auth/login")
def login(body: LoginIn, response: Response):
    # Raise only after the `with` block: an exception inside it rolls back, and the failure count must be saved.
    deactivated = False
    with get_conn() as conn:
        locked = lock_seconds_left(conn, body.username)
        if not locked:
            u = authenticate(conn, body.username, body.password)
            deactivated = bool(u) and surveyor_deactivated(conn, u)
            if u:
                clear_failed_logins(conn, body.username)
            if u and not deactivated:
                _set_cookie(response, start_session(conn, u["id"]))
                return public_user(u)
            if not deactivated:
                failures = record_failed_login(conn, body.username)
                locked = lock_seconds_left(conn, body.username)
    if deactivated:  # said only after the right password, so it reveals nothing to someone guessing
        raise HTTPException(403, "הסוקר מושבת במערכת, ולכן אי אפשר להיכנס. לפרטים אפשר לפנות למנהל השומה")
    if locked:
        raise HTTPException(429, _locked_message(locked), headers={"Retry-After": str(locked)})
    left = MAX_FAILED_LOGINS - failures
    msg = "שם משתמש או סיסמה שגויים"
    if left <= 2:
        tries = "נשאר ניסיון אחד" if left == 1 else f"נשארו {left} ניסיונות"
        msg += f". {tries} לפני נעילה ל-{LOCK_MINUTES} דקות"
    raise HTTPException(401, msg)


@router.post("/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token:
        with get_conn() as conn:
            end_session(conn, token)
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me")
def me(user: dict = Depends(current_user)):
    return public_user(user)


@router.get("/users")
def list_users(_: dict = Depends(require_manager)):
    with get_conn() as conn:
        rows = conn.execute("""SELECT u.*, s.name AS surveyor_name, s.active AS surveyor_active, a.locked_until FROM users u
                               LEFT JOIN surveyors s ON s.id = u.surveyor_id
                               LEFT JOIN login_attempts a ON a.username = u.username
                               ORDER BY u.role, u.full_name""").fetchall()
        now = _utc()
        return [{**public_user(r), "surveyor_name": r["surveyor_name"],
                 "surveyor_inactive": r["surveyor_id"] is not None and not r["surveyor_active"],
                 "locked": bool(r["locked_until"] and r["locked_until"] > now)} for r in rows]


@router.post("/users")
def create_user(body: NewUserIn, _: dict = Depends(require_manager)):
    with get_conn() as conn:
        return _create_user(conn, body)


@router.patch("/users/{uid}")
def update_user(uid: int, body: UserPatch, me: dict = Depends(require_manager)):
    with get_conn() as conn:
        u = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404, "המשתמש לא נמצא")
        if body.active is not None:
            if uid == me["id"] and not body.active:
                raise HTTPException(400, "אי אפשר לחסום את המשתמש שאיתו מחוברים כרגע")
            conn.execute("UPDATE users SET active = ? WHERE id = ?", (1 if body.active else 0, uid))
            if not body.active:
                end_user_sessions(conn, uid)
        if body.password is not None:
            _check_password(body.password)
            conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(body.password), uid))
            clear_failed_logins(conn, u["username"])  # a password reset also lifts a lockout
            if uid != me["id"]:
                end_user_sessions(conn, uid)
        return public_user(conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone())
