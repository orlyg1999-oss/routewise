"""Storage: Postgres (e.g. Neon) when DATABASE_URL is set, otherwise a local SQLite file.

The rest of the app writes sqlite-style SQL (`?` placeholders) against `get_conn()`.
For Postgres, `_PgConn` translates placeholders, adds `RETURNING id` so `cursor.lastrowid`
keeps working, and returns rows that allow both `row["col"]` and `row[0]`.
JSON columns hold flexible data as text in both engines.
"""
import json
import os
import re
import sqlite3
from contextlib import contextmanager

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The repo root when running from a checkout. On Railway the backend folder is the root.
ROOT = os.path.dirname(BACKEND_DIR)


def _load_dotenv(path: str = os.path.join(ROOT, ".env")) -> None:
    """Read KEY=VALUE lines from .env without overriding variables already set."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


_load_dotenv()

DB_PATH = os.environ.get("ROUTEWISE_DB", os.path.join(ROOT, "routewise.db"))


def database_url() -> str:
    """The Postgres connection string, or "" to use SQLite."""
    return os.environ.get("DATABASE_URL", "").strip()


SCHEMA = """
CREATE TABLE IF NOT EXISTS rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',          -- draft | scored | approved
    criteria_json TEXT NOT NULL DEFAULT '[]',      -- list of criterion configs
    validation_json TEXT NOT NULL DEFAULT '{}'     -- last upload report
);
CREATE TABLE IF NOT EXISTS properties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER NOT NULL REFERENCES rounds(id),
    ext_id TEXT,
    address TEXT NOT NULL,
    neighborhood TEXT NOT NULL,
    lat REAL, lon REAL,
    data_json TEXT NOT NULL,                       -- numeric criterion values
    score REAL, prob REAL, amount REAL,
    breakdown_json TEXT,
    rank INTEGER
);
CREATE TABLE IF NOT EXISTS surveyors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assignments (
    round_id INTEGER NOT NULL,
    neighborhood TEXT NOT NULL,
    surveyor_id INTEGER,
    PRIMARY KEY (round_id, neighborhood)
);
CREATE TABLE IF NOT EXISTS routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    round_id INTEGER NOT NULL,
    surveyor_id INTEGER NOT NULL,
    neighborhood TEXT NOT NULL,
    start_lat REAL, start_lon REAL,
    start_source TEXT,                             -- gps | centroid
    built_at TEXT
);
CREATE TABLE IF NOT EXISTS route_stops (
    route_id INTEGER NOT NULL,
    property_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    planned_seq INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',        -- pending | done | not_done
    reason TEXT,
    skips INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT,
    PRIMARY KEY (route_id, property_id)
);
CREATE TABLE IF NOT EXISTS visit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    route_id INTEGER NOT NULL,
    property_id INTEGER NOT NULL,
    action TEXT NOT NULL,                          -- done | not_done | skip
    reason TEXT,
    ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS geocache (
    address TEXT PRIMARY KEY,
    lat REAL, lon REAL
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,                 -- lower-case
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,                   -- scrypt$n$r$p$salt$hash
    role TEXT NOT NULL DEFAULT 'surveyor',         -- manager | surveyor
    surveyor_id INTEGER,                           -- for role surveyor: which field surveyor this login is
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_tokens (
    token_hash TEXT PRIMARY KEY,                   -- sha256 of the session cookie; the raw token is never stored
    user_id INTEGER NOT NULL,
    expires_at TEXT NOT NULL                       -- UTC ISO, compared as text
);
CREATE TABLE IF NOT EXISTS login_attempts (
    username TEXT PRIMARY KEY,                     -- as typed (lower-case), also for names that don't exist
    failures INTEGER NOT NULL,                     -- failed logins in a row
    last_failed_at TEXT NOT NULL,                  -- UTC ISO
    locked_until TEXT                              -- UTC ISO; logins are refused until then
);
"""

# Tables whose `id` is generated, so an INSERT into them should report the new id.
_ID_TABLES = {"rounds", "properties", "surveyors", "routes", "visit_events", "users"}


def _pg_schema(schema: str) -> str:
    """Translate the SQLite schema to Postgres types."""
    # Drop `--` comments first: the Postgres runners split the script on ";", and a ";" inside a comment
    # would cut a statement in half. The schema has no "--" inside string literals.
    s = re.sub(r"--[^\n]*", "", schema)
    s = s.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
    return re.sub(r"\bREAL\b", "DOUBLE PRECISION", s)  # Postgres REAL is 4-byte; keep lat/lon precision


# The department has 7 field surveyors (corrected PDR). Not to be confused with the ~7 visits per surveyor per day.
DEFAULT_SURVEYORS = ["דנה כהן", "יוסי לוי", "מיכל אברהם", "אבי מזרחי", "רונית פרץ", "נועה ביטון", "עומר שושן"]


class _Row(dict):
    """A dict row that also allows positional access, like sqlite3.Row."""

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


def _row_factory(cursor):
    names = [c.name for c in cursor.description] if cursor.description else []
    return lambda values: _Row(zip(names, values))


class _PgCursor:
    def __init__(self, cur, lastrowid=None):
        self._cur = cur
        self.lastrowid = lastrowid

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def __iter__(self):
        return iter(self._cur.fetchall())


class _PgConn:
    """The subset of the sqlite3.Connection API the app uses, on top of psycopg."""

    def __init__(self, url: str):
        import psycopg  # imported here so SQLite-only setups don't need it

        self._conn = psycopg.connect(url, row_factory=_row_factory)

    @staticmethod
    def _sql(sql: str) -> str:
        return sql.replace("%", "%%").replace("?", "%s")

    def execute(self, sql: str, params=()):
        cur = self._conn.cursor()
        m = re.match(r"\s*INSERT\s+INTO\s+(\w+)", sql, re.IGNORECASE)
        if m and m.group(1).lower() in _ID_TABLES and "RETURNING" not in sql.upper():
            cur.execute(self._sql(sql) + " RETURNING id", tuple(params))
            return _PgCursor(cur, cur.fetchone()["id"])
        cur.execute(self._sql(sql), tuple(params))
        return _PgCursor(cur)

    def executemany(self, sql: str, seq):
        rows = [tuple(p) for p in seq]
        if rows:
            with self._conn.cursor() as cur:
                cur.executemany(self._sql(sql), rows)

    def executescript(self, script: str):
        with self._conn.cursor() as cur:
            for stmt in script.split(";"):
                if stmt.strip():
                    cur.execute(stmt)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()


_INT_TYPES = {20, 21, 23, 26}          # int8, int2, int4, oid
_FLOAT_TYPES = {700, 701, 1700}        # float4, float8, numeric


def _http_value(value, type_id):
    if value is None:
        return None
    if type_id in _INT_TYPES:
        return int(value)
    if type_id in _FLOAT_TYPES:
        return float(value)
    if type_id == 16:
        return value in (True, "t", "true")
    return value


class _HttpResult:
    def __init__(self, payload: dict | None, lastrowid=None):
        rows = []
        if payload and payload.get("fields"):
            fields = payload["fields"]
            for raw in payload.get("rows", []):
                rows.append(_Row((f["name"], _http_value(v, f["dataTypeID"])) for f, v in zip(fields, raw)))
        self._rows = rows
        self.lastrowid = lastrowid

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _HttpConn:
    """Postgres over Neon's SQL-over-HTTPS endpoint (port 443), for networks that block port 5432.

    Each `execute` commits on its own; `executemany` and `executescript` each run as one
    transaction. So, unlike the other engines, a failure midway through a request does not
    undo the statements that already ran.
    """

    def __init__(self, url: str):
        import httpx

        host = url.split("@", 1)[1].split("/", 1)[0].split(":", 1)[0]
        self._endpoint = f"https://{host}/sql"
        self._client = httpx.Client(timeout=60, headers={"Neon-Connection-String": url, "Neon-Array-Mode": "true"})

    @staticmethod
    def _sql(sql: str) -> str:
        n = 0

        def number(_):
            nonlocal n
            n += 1
            return f"${n}"

        return re.sub(r"\?", number, sql)

    def _post(self, body: dict) -> dict:
        r = self._client.post(self._endpoint, json=body)
        if r.status_code != 200:
            try:
                msg = r.json().get("message", r.text)
            except ValueError:
                msg = r.text
            raise RuntimeError(f"Neon HTTP query failed ({r.status_code}): {msg}")
        return r.json()

    def execute(self, sql: str, params=()):
        query = self._sql(sql)
        m = re.match(r"\s*INSERT\s+INTO\s+(\w+)", sql, re.IGNORECASE)
        returning = bool(m and m.group(1).lower() in _ID_TABLES and "RETURNING" not in sql.upper())
        if returning:
            query += " RETURNING id"
        result = _HttpResult(self._post({"query": query, "params": list(params)}))
        if returning:
            result.lastrowid = result.fetchone()["id"]
        return result

    def executemany(self, sql: str, seq):
        query = self._sql(sql)
        batch = [{"query": query, "params": list(p)} for p in seq]
        for i in range(0, len(batch), 500):
            self._post({"queries": batch[i:i + 500]})

    def executescript(self, script: str):
        stmts = [{"query": s, "params": []} for s in script.split(";") if s.strip()]
        if stmts:
            self._post({"queries": stmts})

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        self._client.close()


def connect(path: str | None = None):
    url = database_url()
    if url and path is None:
        if os.environ.get("DB_TRANSPORT", "").strip().lower() == "https":
            return _HttpConn(url)
        return _PgConn(url)
    conn = sqlite3.connect(path or DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: str | None = None) -> None:
    with get_conn(path) as conn:
        conn.executescript(_pg_schema(SCHEMA) if isinstance(conn, (_PgConn, _HttpConn)) else SCHEMA)
        # add any default surveyor that is missing, so databases seeded with an older list catch up
        existing = {r["name"] for r in conn.execute("SELECT name FROM surveyors").fetchall()}
        missing = [(n,) for n in DEFAULT_SURVEYORS if n not in existing]
        if missing:
            conn.executemany("INSERT INTO surveyors(name) VALUES (?)", missing)


@contextmanager
def get_conn(path: str | None = None):
    conn = connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def jloads(s, default=None):
    return json.loads(s) if s else default


def jdumps(o) -> str:
    return json.dumps(o, ensure_ascii=False)
