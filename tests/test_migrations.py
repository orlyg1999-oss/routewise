"""Migrations, foreign keys and deletion of old rounds, on SQLite and (when configured) Postgres."""
import os
import tempfile
import uuid
from datetime import datetime

import pytest

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from app import db  # noqa: E402
from app.migrate import REFERENCES, applied, broken_references, load, migrate, pending  # noqa: E402
from app.retention import delete_old_rounds, old_rounds  # noqa: E402

BASELINE = "0001_baseline"


@pytest.fixture(params=["sqlite", "postgres"])
def conn(request):
    """An empty database: a new SQLite file, or a new schema inside the throwaway Postgres."""
    if request.param == "sqlite":
        c = db.connect(os.path.join(tempfile.mkdtemp(), "m.db"))
        yield c
        c.close()
        return
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("TEST_DATABASE_URL is not set")
    name = "t_" + uuid.uuid4().hex
    c = db._PgConn(os.environ["TEST_DATABASE_URL"])
    c.execute(f"CREATE SCHEMA {name}")
    c.execute(f"SET search_path TO {name}")
    c.commit()
    yield c
    c.rollback()
    c.execute(f"DROP SCHEMA {name} CASCADE")
    c.commit()
    c.close()


def _old_database(conn):
    """A database created before migrations existed."""
    sql = dict(load("sqlite"))[BASELINE]
    conn.executescript(db._pg_schema(sql) if db.is_postgres(conn) else sql)
    conn.commit()


def _add_round(conn, ts, marked=None):
    sid = conn.execute("INSERT INTO surveyors(name) VALUES ('s')").lastrowid
    rid = conn.execute("INSERT INTO rounds(name, created_at) VALUES ('r', ?)", (ts,)).lastrowid
    pid = conn.execute("INSERT INTO properties(round_id, address, neighborhood, data_json) VALUES (?, 'a', 'n', '{}')",
                       (rid,)).lastrowid
    conn.execute("INSERT INTO assignments(round_id, neighborhood, surveyor_id) VALUES (?, 'n', ?)", (rid, sid))
    rt = conn.execute("INSERT INTO routes(round_id, surveyor_id, neighborhood, built_at) VALUES (?, ?, 'n', ?)",
                      (rid, sid, ts)).lastrowid
    conn.execute("INSERT INTO route_stops(route_id, property_id, seq, planned_seq) VALUES (?, ?, 1, 1)", (rt, pid))
    conn.execute("INSERT INTO visit_events(route_id, property_id, action, ts) VALUES (?, ?, 'done', ?)",
                 (rt, pid, marked or ts))
    conn.commit()
    return rid


def _count(conn, table):
    return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


def test_applies_each_migration_once(conn):
    versions = [v for v, _ in load("sqlite")]
    assert versions == [v for v, _ in load("postgres")]
    assert migrate(conn) == versions
    assert migrate(conn) == [] and applied(conn) == set(versions)


def test_old_database_keeps_its_data(conn):
    _old_database(conn)
    rid = _add_round(conn, "2026-01-01T10:00:00")
    migrate(conn)
    assert conn.execute("SELECT id FROM rounds").fetchone()["id"] == rid
    for t in ("properties", "assignments", "routes", "route_stops", "visit_events"):
        assert _count(conn, t) == 1, t
    assert _add_round(conn, "2026-01-02T10:00:00") > rid  # id counters still work


def test_login_and_lockout_work_on_an_old_database(conn):
    """The lockout table is added by a migration, so users who already exist can still log in."""
    from app.auth import MAX_FAILED_LOGINS, authenticate, hash_password, lock_seconds_left, record_failed_login

    _old_database(conn)
    conn.execute("INSERT INTO users(username, full_name, password_hash, role, created_at) VALUES (?, ?, ?, ?, ?)",
                 ("dana", "Dana", hash_password("good-password"), "manager", "2026-01-01T10:00:00"))
    conn.commit()
    migrate(conn)
    assert lock_seconds_left(conn, "dana") == 0 and authenticate(conn, "dana", "good-password")
    for _ in range(MAX_FAILED_LOGINS):
        record_failed_login(conn, "dana")
    assert lock_seconds_left(conn, "dana") > 0


def test_every_reference_is_enforced(conn):
    migrate(conn)
    if db.is_postgres(conn):
        rows = conn.execute("""SELECT c.relname AS child, a.attname AS col, p.relname AS parent FROM pg_constraint k
                               JOIN pg_class c ON c.oid = k.conrelid JOIN pg_class p ON p.oid = k.confrelid
                               JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.conkey[1]
                               WHERE k.contype = 'f' AND k.connamespace = current_schema()::regnamespace""")
        found = {(r["child"], r["col"], r["parent"]) for r in rows}
    else:
        tables = [r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()]
        found = {(t, r["from"], r["table"]) for t in tables for r in conn.execute(f"PRAGMA foreign_key_list({t})")}
    assert found == set(REFERENCES)
    with pytest.raises(Exception, match="(?i)foreign key"):
        conn.execute("INSERT INTO routes(round_id, surveyor_id, neighborhood) VALUES (999, 999, 'n')")


def test_broken_reference_stops_the_migration_and_loses_nothing(conn):
    _old_database(conn)
    conn.execute("INSERT INTO auth_tokens(token_hash, user_id, expires_at) VALUES ('t', 999, 'x')")
    conn.commit()
    assert broken_references(conn) == [("auth_tokens", "user_id", "users", 1)]
    with pytest.raises(RuntimeError, match="0002_foreign_keys"):
        migrate(conn)
    assert applied(conn) == {BASELINE} and _count(conn, "auth_tokens") == 1
    conn.execute("DELETE FROM auth_tokens")
    conn.commit()
    assert migrate(conn)[0] == "0002_foreign_keys" and not pending(conn)


def test_dashboard_indexes_exist(conn):
    migrate(conn)
    sql = ("SELECT indexname AS name FROM pg_indexes WHERE schemaname = current_schema()" if db.is_postgres(conn)
           else "SELECT name FROM sqlite_master WHERE type = 'index'")
    names = {r["name"] for r in conn.execute(sql).fetchall()}
    assert {"idx_routes_round", "idx_visit_events_route", "idx_properties_round"} <= names


def test_old_rounds_are_deleted_with_everything_in_them(conn):
    migrate(conn)
    old = _add_round(conn, "2026-01-01T10:00:00")
    _add_round(conn, "2026-01-01T10:00:00", marked="2026-06-01T10:00:00")  # old, but still being worked on
    _add_round(conn, "2026-06-01T10:00:00")
    now = datetime(2026, 6, 10)
    assert [r["id"] for r in old_rounds(conn, 30, now)] == [old]
    assert _count(conn, "rounds") == 3  # listing deletes nothing
    assert [r["id"] for r in delete_old_rounds(conn, 30, now)] == [old]
    for t in ("rounds", "properties", "assignments", "routes", "route_stops", "visit_events"):
        assert _count(conn, t) == 2, t
    assert _count(conn, "surveyors") == 3 + len(db.DEFAULT_SURVEYORS)  # untouched (0007 seeds the defaults)
    with pytest.raises(ValueError):
        old_rounds(conn, 0)


def _bare_round(conn, created, status="draft", approved_at=None):
    """A round that was only uploaded (and maybe approved): no route built, nothing marked."""
    rid = conn.execute("INSERT INTO rounds(name, created_at, status, approved_at) VALUES ('r', ?, ?, ?)",
                       (created, status, approved_at)).lastrowid
    conn.execute("INSERT INTO properties(round_id, address, neighborhood, data_json) VALUES (?, 'a', 'n', '{}')",
                 (rid,))
    sid = conn.execute("INSERT INTO surveyors(name) VALUES ('s')").lastrowid
    if status == "approved":
        conn.execute("INSERT INTO routes(round_id, surveyor_id, neighborhood) VALUES (?, ?, 'n')", (rid, sid))
    conn.commit()
    return rid


def test_approval_counts_as_activity(conn):
    migrate(conn)
    now = datetime(2026, 12, 1)
    long_ago = "2025-10-01T10:00:00"  # about 14 months before `now`
    never_used = _bare_round(conn, long_ago)  # uploaded, never approved
    approved_long_ago = _bare_round(conn, long_ago, "approved", long_ago)  # approved, nobody ever opened it
    approved_recently = _bare_round(conn, long_ago, "approved", "2026-11-20T10:00:00")  # the case from review
    approved_unknown = _bare_round(conn, long_ago, "approved", None)  # approved before approved_at existed
    assert [r["id"] for r in old_rounds(conn, 365, now)] == [never_used, approved_long_ago]
    assert {r["id"] for r in delete_old_rounds(conn, 365, now)} == {never_used, approved_long_ago}
    assert {r["id"] for r in conn.execute("SELECT id FROM rounds").fetchall()} == {approved_recently, approved_unknown}


def test_approve_endpoint_sets_approved_at():
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.auth_helpers import as_manager

    c = as_manager(TestClient(app))
    with db.get_conn() as conn:
        rid = conn.execute("INSERT INTO rounds(name, created_at) VALUES ('r', '2026-01-01T10:00:00')").lastrowid
        sid = conn.execute("SELECT id FROM surveyors ORDER BY id").fetchone()["id"]
        conn.execute("INSERT INTO assignments(round_id, neighborhood, surveyor_id) VALUES (?, 'n', ?)", (rid, sid))
    assert c.post(f"/api/rounds/{rid}/approve").status_code == 200
    with db.get_conn() as conn:
        row = conn.execute("SELECT status, approved_at FROM rounds WHERE id = ?", (rid,)).fetchone()
    assert row["status"] == "approved" and datetime.fromisoformat(row["approved_at"]) > datetime(2026, 1, 1)


def test_migration_files_are_checked(tmp_path):
    (tmp_path / "0001_a.sql").write_text("CREATE TABLE a (id INTEGER);")
    (tmp_path / "0001_b.sql").write_text("CREATE TABLE b (id INTEGER);")
    with pytest.raises(ValueError, match="share a number"):
        load("sqlite", str(tmp_path))
    (tmp_path / "0001_b.sql").unlink()
    (tmp_path / "0002_c.sqlite.sql").write_text("CREATE TABLE c (id INTEGER);")
    with pytest.raises(ValueError, match="both"):
        load("sqlite", str(tmp_path))


def test_assigning_an_unknown_surveyor_is_refused():
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.auth_helpers import as_manager

    c = as_manager(TestClient(app))
    with db.get_conn() as conn:
        rid = conn.execute("INSERT INTO rounds(name, created_at) VALUES ('r', '2026-01-01T10:00:00')").lastrowid
    assert c.put(f"/api/rounds/{rid}/assignments", json={"n": 99999}).status_code == 400
