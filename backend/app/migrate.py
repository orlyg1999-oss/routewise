"""Schema migrations: numbered SQL files in backend/migrations/, each applied once per database.

`init_db` runs the pending ones on startup. From the command line (inside backend/):
    python -m app.migrate --check   # show pending migrations and broken references; changes nothing
    python -m app.migrate           # apply the pending migrations

See backend/migrations/README.md for how to add one.
"""
import argparse
import os
import re
from datetime import datetime, timezone

from .db import BACKEND_DIR, _HttpConn, _pg_schema, get_conn, is_postgres

MIGRATIONS_DIR = os.path.join(BACKEND_DIR, "migrations")
_FILE = re.compile(r"^(\d{4}_[a-z0-9_]+)(?:\.(sqlite|postgres))?\.sql$")
_LOCK = "SELECT pg_advisory_xact_lock(727401)"  # two servers starting together must not both migrate

# child table, column, parent table: every reference the schema enforces
REFERENCES = [
    ("properties", "round_id", "rounds"),
    ("assignments", "round_id", "rounds"),
    ("assignments", "surveyor_id", "surveyors"),
    ("routes", "round_id", "rounds"),
    ("routes", "surveyor_id", "surveyors"),
    ("route_stops", "route_id", "routes"),
    ("route_stops", "property_id", "properties"),
    ("visit_events", "route_id", "routes"),
    ("visit_events", "property_id", "properties"),
    ("users", "surveyor_id", "surveyors"),
    ("auth_tokens", "user_id", "users"),
    ("known_devices", "user_id", "users"),
]


def load(engine: str, folder: str = MIGRATIONS_DIR) -> list[tuple[str, str]]:
    """(version, sql) in order for "sqlite" or "postgres"."""
    found: dict[str, dict] = {}
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".sql"):
            continue
        m = _FILE.match(name)
        if not m:
            raise ValueError(f"Bad migration file name: {name}")
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            found.setdefault(m.group(1), {})[m.group(2) or "both"] = f.read()
    numbers = [v[:4] for v in found]
    if len(numbers) != len(set(numbers)):
        raise ValueError("Two migrations share a number; renumber the newer one")
    out = []
    for version, files in sorted(found.items()):
        if set(files) not in ({"both"}, {"sqlite", "postgres"}):
            raise ValueError(f"{version}: needs one .sql file, or both .sqlite.sql and .postgres.sql")
        out.append((version, files.get("both") or files[engine]))
    return out


def _tables(conn) -> set[str]:
    sql = ("SELECT table_name AS name FROM information_schema.tables WHERE table_schema = current_schema()"
           if is_postgres(conn) else "SELECT name FROM sqlite_master WHERE type = 'table'")
    return {r["name"] for r in conn.execute(sql).fetchall()}


def applied(conn) -> set[str]:
    if "schema_migrations" not in _tables(conn):
        return set()
    return {r["version"] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}


def pending(conn, folder: str = MIGRATIONS_DIR) -> list[tuple[str, str]]:
    have = applied(conn)
    return [m for m in load("postgres" if is_postgres(conn) else "sqlite", folder) if m[0] not in have]


def broken_references(conn) -> list[tuple[str, str, str, int]]:
    """Rows pointing at a parent that does not exist, as (table, column, parent, count)."""
    tables, out = _tables(conn), []
    for child, col, parent in REFERENCES:
        if child in tables and parent in tables:
            n = conn.execute(f"SELECT COUNT(*) AS n FROM {child} c WHERE c.{col} IS NOT NULL "
                             f"AND NOT EXISTS (SELECT 1 FROM {parent} p WHERE p.id = c.{col})").fetchone()["n"]
            if n:
                out.append((child, col, parent, n))
    return out


def _record(version: str) -> str:
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return f"INSERT INTO schema_migrations(version, applied_at) VALUES ('{version}', '{ts}')"


def _apply_sqlite(conn, version: str, sql: str) -> None:
    # SQLite changes a constraint by rebuilding the table, which needs enforcement off meanwhile.
    # The pragma is ignored inside a transaction, so it goes before BEGIN.
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript("BEGIN IMMEDIATE;\n" + sql)
        broken = conn.execute("PRAGMA foreign_key_check").fetchall()
        if broken:
            raise RuntimeError(f"{len(broken)} rows point at a missing parent, first in table {broken[0][0]}")
        conn.execute(_record(version))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def _apply_postgres(conn, version: str, sql: str) -> None:
    script = _pg_schema(sql).rstrip().rstrip(";") + ";\n" + _record(version)
    if isinstance(conn, _HttpConn):
        conn.executescript(f"{_LOCK};\n{script}")  # one transaction
        return
    try:
        conn.execute(_LOCK)
        if version not in applied(conn):  # another server may have applied it while we waited for the lock
            conn.executescript(script)
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def migrate(conn, folder: str = MIGRATIONS_DIR) -> list[str]:
    """Apply the pending migrations in order, each in its own transaction. Returns their versions."""
    todo = pending(conn, folder)
    if not todo:
        return []
    create = "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    if is_postgres(conn):
        conn.executescript(f"{_LOCK};\n{create}")
    else:
        conn.execute(create)
    conn.commit()
    for version, sql in todo:
        try:
            (_apply_postgres if is_postgres(conn) else _apply_sqlite)(conn, version, sql)
        except Exception as e:
            raise RuntimeError(f"Migration {version} failed and was rolled back: {e}") from e
    return [v for v, _ in todo]


def main() -> None:
    ap = argparse.ArgumentParser(description="Apply schema migrations")
    ap.add_argument("--check", action="store_true", help="report only, change nothing")
    args = ap.parse_args()
    with get_conn() as conn:
        print("Database:", "Postgres" if is_postgres(conn) else "SQLite")
        if not args.check:
            print("Applied:", ", ".join(migrate(conn)) or "nothing to do")
            return
        print("Pending:", ", ".join(v for v, _ in pending(conn)) or "none")
        broken = broken_references(conn)
        for child, col, parent, n in broken:
            print(f"Broken: {n} rows in {child}.{col} point at a missing row in {parent}")
        if not broken:
            print("References: all valid")


if __name__ == "__main__":
    main()
