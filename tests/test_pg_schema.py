"""The Postgres schema must split cleanly on ";" (both Postgres runners do that)."""
from app import db


def test_pg_schema_has_no_comments_and_splits_into_whole_statements():
    pg = db._pg_schema(db.SCHEMA)
    assert "--" not in pg
    stmts = [s.strip() for s in pg.split(";") if s.strip()]
    assert stmts, "schema is empty"
    for s in stmts:
        assert s.upper().startswith("CREATE "), s[:80]
        assert s.count("(") == s.count(")"), s[:80]


def test_pg_schema_keeps_every_table():
    pg = db._pg_schema(db.SCHEMA)
    sqlite_tables = db.SCHEMA.count("CREATE TABLE")
    assert pg.count("CREATE TABLE") == sqlite_tables
    assert "auth_tokens" in pg and "users" in pg
