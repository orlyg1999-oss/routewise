"""Every Postgres migration must split cleanly on ";" (both Postgres runners do that)."""
from app import db
from app.migrate import load


def test_pg_migrations_have_no_comments_and_split_into_whole_statements():
    for version, sql in load("postgres"):
        pg = db._pg_schema(sql)
        assert "--" not in pg, version
        stmts = [s.strip() for s in pg.split(";") if s.strip()]
        assert stmts, f"{version} is empty"
        for s in stmts:
            assert s.split()[0].upper() in {"CREATE", "ALTER", "DROP", "INSERT", "UPDATE", "DELETE"}, s[:80]
            assert s.count("(") == s.count(")"), s[:80]


def test_pg_baseline_keeps_every_table():
    sql = dict(load("postgres"))["0001_baseline"]
    pg = db._pg_schema(sql)
    assert pg.count("CREATE TABLE") == sql.count("CREATE TABLE") == 10
    assert "auth_tokens" in pg and "users" in pg
