"""The department has 7 field surveyors; databases seeded with the older list of 5 catch up."""
import os
import sqlite3
import tempfile

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from app import db  # noqa: E402
from app.migrate import load  # noqa: E402

OLD_FIVE = ["דנה כהן", "יוסי לוי", "מיכל אברהם", "אבי מזרחי", "רונית פרץ"]


def _names(path):
    with sqlite3.connect(path) as conn:
        return [r[0] for r in conn.execute("SELECT name FROM surveyors ORDER BY id")]


def test_seven_default_surveyors():
    assert len(db.DEFAULT_SURVEYORS) == 7 == len(set(db.DEFAULT_SURVEYORS))
    path = os.path.join(tempfile.mkdtemp(), "fresh.db")
    db.init_db(path)
    assert _names(path) == db.DEFAULT_SURVEYORS


def test_old_database_gets_the_missing_two_and_keeps_ids():
    path = os.path.join(tempfile.mkdtemp(), "old.db")
    with sqlite3.connect(path) as conn:
        conn.executescript(dict(load("sqlite"))["0001_baseline"])  # a database from before migrations
        conn.executemany("INSERT INTO surveyors(name) VALUES (?)", [(n,) for n in OLD_FIVE])
    db.init_db(path)
    assert _names(path)[:5] == OLD_FIVE          # existing surveyors keep ids 1-5
    assert len(_names(path)) == 7
    db.init_db(path)                             # running it again adds nothing
    assert len(_names(path)) == 7


def test_api_lists_seven():
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.auth_helpers import as_manager

    names = [s["name"] for s in as_manager(TestClient(app)).get("/api/surveyors").json()]
    assert set(db.DEFAULT_SURVEYORS) <= set(names)
