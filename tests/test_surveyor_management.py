"""The manager adds, renames, deactivates and deletes field surveyors on the manager screen."""
import os
import sqlite3
import tempfile

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from app import db, geocode  # noqa: E402
from app.main import app  # noqa: E402
from app.migrate import load  # noqa: E402
from tests.auth_helpers import SURVEYOR_PASSWORD, as_manager  # noqa: E402


def _csv(prefix, n=6):
    lines = ["מזהה נכס,כתובת,שכונה,lat,lon,פער,חוב"]
    lines += [f"{prefix}{i},{prefix} {i},רחביה,{31.77 + i / 1000},35.21,{i % 2},{100 * (i + 1)}" for i in range(n)]
    return "\n".join(lines).encode("utf-8")


def _round(c, name):
    geocode.geocode = lambda a: None
    r = c.post("/api/rounds", data={"name": name}, files={"file": (f"{name}.csv", _csv(name))})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _add(c, name):
    r = c.post("/api/surveyors", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()


def test_add_rename_and_list():
    c = as_manager(TestClient(app))
    s = _add(c, "  שירה   כהן ")
    assert s["name"] == "שירה כהן" and s["active"] is True and s["in_use"] is False
    assert any(x["id"] == s["id"] for x in c.get("/api/surveyors").json())
    r = c.patch(f"/api/surveyors/{s['id']}", json={"name": "שירה כהן-לוי"})
    assert r.status_code == 200 and r.json()["name"] == "שירה כהן-לוי"


def test_names_must_be_unique_and_not_empty():
    c = as_manager(TestClient(app))
    a = _add(c, "תמר ישראלי")
    assert c.post("/api/surveyors", json={"name": "תמר   ישראלי"}).status_code == 409
    assert c.post("/api/surveyors", json={"name": "   "}).status_code == 400
    b = _add(c, "רון ישראלי")
    assert c.patch(f"/api/surveyors/{b['id']}", json={"name": "תמר ישראלי"}).status_code == 409
    assert c.patch(f"/api/surveyors/{a['id']}", json={"name": "תמר ישראלי"}).status_code == 200  # its own name is fine
    assert c.patch("/api/surveyors/99999", json={"name": "x"}).status_code == 404


def test_inactive_surveyor_cant_be_assigned_or_get_a_login():
    c = as_manager(TestClient(app))
    s = _add(c, "גל מושבת")
    rid = _round(c, "השבתה")
    c.patch(f"/api/surveyors/{s['id']}", json={"active": False})
    r = c.put(f"/api/rounds/{rid}/assignments", json={"רחביה": s["id"]})
    assert r.status_code == 400 and "מושבת" in r.json()["detail"]
    r = c.post("/api/users", json={"username": "gal", "full_name": "גל", "password": SURVEYOR_PASSWORD,
                                   "role": "surveyor", "surveyor_id": s["id"]})
    assert r.status_code == 400
    # active again: both work
    c.patch(f"/api/surveyors/{s['id']}", json={"active": True})
    assert c.put(f"/api/rounds/{rid}/assignments", json={"רחביה": s["id"]}).status_code == 200


def test_existing_assignment_of_a_deactivated_surveyor_can_stay():
    c = as_manager(TestClient(app))
    s = _add(c, "דור עוזב")
    rid = _round(c, "שיבוץ-קיים")
    assert c.put(f"/api/rounds/{rid}/assignments", json={"רחביה": s["id"]}).status_code == 200
    c.patch(f"/api/surveyors/{s['id']}", json={"active": False})
    # saving the same assignment again (e.g. after changing another neighborhood) is allowed
    assert c.put(f"/api/rounds/{rid}/assignments", json={"רחביה": s["id"]}).status_code == 200
    assert c.put(f"/api/rounds/{rid}/assignments", json={"רחביה": None}).status_code == 200


def test_delete_only_when_never_used():
    c = as_manager(TestClient(app))
    unused = _add(c, "חדש לגמרי")
    r = c.delete(f"/api/surveyors/{unused['id']}")
    assert r.status_code == 200
    assert all(x["id"] != unused["id"] for x in c.get("/api/surveyors").json())

    used = _add(c, "כבר שובץ")
    rid = _round(c, "בשימוש")
    c.put(f"/api/rounds/{rid}/assignments", json={"רחביה": used["id"]})
    assert next(x for x in c.get("/api/surveyors").json() if x["id"] == used["id"])["in_use"] is True
    r = c.delete(f"/api/surveyors/{used['id']}")
    assert r.status_code == 409 and "להשבית" in r.json()["detail"]

    with_login = _add(c, "עם משתמש")
    assert c.post("/api/users", json={"username": "withlogin", "full_name": "עם משתמש", "password": SURVEYOR_PASSWORD,
                                      "role": "surveyor", "surveyor_id": with_login["id"]}).status_code == 200
    listed = next(x for x in c.get("/api/surveyors").json() if x["id"] == with_login["id"])
    assert listed["username"] == "withlogin" and listed["in_use"] is True
    assert c.delete(f"/api/surveyors/{with_login['id']}").status_code == 409


def test_duplicate_leaves_out_inactive_surveyors():
    """Found in review of #33: the copy kept an inactive surveyor's assignment, and could be approved."""
    c = as_manager(TestClient(app))
    active, leaving = _add(c, "נשאר בצוות"), _add(c, "עוזב את הצוות")
    geocode.geocode = lambda a: None
    two = _csv("שכפול").decode("utf-8").replace("רחביה", "טלביה", 3).encode("utf-8")  # two neighborhoods
    rid = c.post("/api/rounds", data={"name": "שכפול"}, files={"file": ("d.csv", two)}).json()["id"]
    assert c.put(f"/api/rounds/{rid}/assignments", json={"רחביה": active["id"], "טלביה": leaving["id"]}).status_code == 200
    c.patch(f"/api/surveyors/{leaving['id']}", json={"active": False})

    copy = c.post(f"/api/rounds/{rid}/duplicate", json={}).json()
    assigned = {h["neighborhood"]: h["surveyor_id"] for h in copy["neighborhoods"]}
    assert assigned == {"רחביה": active["id"], "טלביה": None}
    # approving the copy sends a route only to the active surveyor
    assert c.post(f"/api/rounds/{copy['id']}/approve").status_code == 200
    with db.get_conn() as conn:
        routes = conn.execute("SELECT surveyor_id FROM routes WHERE round_id = ?", (copy["id"],)).fetchall()
    assert [r["surveyor_id"] for r in routes] == [active["id"]]


def test_surveyor_zero_is_not_found():
    """Found in review of #33: id 0 used to mean "all surveyors" and answered 200."""
    c = as_manager(TestClient(app))
    assert c.patch("/api/surveyors/0", json={"name": "אפס"}).status_code == 404
    assert c.delete("/api/surveyors/0").status_code == 404


def test_surveyor_management_needs_manager():
    assert TestClient(app).post("/api/surveyors", json={"name": "x"}).status_code == 401
    c = as_manager(TestClient(app))
    s = _add(c, "בודק הרשאות")
    c.post("/api/users", json={"username": "permcheck", "full_name": "בודק", "password": SURVEYOR_PASSWORD,
                               "role": "surveyor", "surveyor_id": s["id"]})
    sv = TestClient(app)
    assert sv.post("/api/auth/login", json={"username": "permcheck", "password": SURVEYOR_PASSWORD}).status_code == 200
    assert sv.post("/api/surveyors", json={"name": "x"}).status_code == 403
    assert sv.patch(f"/api/surveyors/{s['id']}", json={"name": "x"}).status_code == 403
    assert sv.delete(f"/api/surveyors/{s['id']}").status_code == 403


def test_renamed_default_surveyor_does_not_come_back_on_restart():
    """init_db used to add every missing default name on each start."""
    path = os.path.join(tempfile.mkdtemp(), "restart.db")
    db.init_db(path)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE surveyors SET name = 'דנה כהן-שמיר' WHERE name = 'דנה כהן'")
        conn.execute("DELETE FROM surveyors WHERE name = 'עומר שושן'")
    db.init_db(path)
    with sqlite3.connect(path) as conn:
        names = [r[0] for r in conn.execute("SELECT name FROM surveyors ORDER BY id")]
    assert "דנה כהן" not in names and "דנה כהן-שמיר" in names and "עומר שושן" not in names
    assert len(names) == 6


def test_seed_migration_matches_default_list():
    sql = dict(load("sqlite"))["0008_surveyors_managed"]
    for name in db.DEFAULT_SURVEYORS:
        assert sql.count(f"'{name}'") == 2, name  # in the SELECT and in the NOT EXISTS check


def test_deactivated_surveyor_is_logged_out_and_cant_log_in():
    c = as_manager(TestClient(app))
    s = _add(c, "נעה חסומה")
    creds = {"username": "noa-out", "password": SURVEYOR_PASSWORD}
    assert c.post("/api/users", json={**creds, "full_name": "נעה", "role": "surveyor",
                                      "surveyor_id": s["id"]}).status_code == 200
    phone = TestClient(app)
    assert phone.post("/api/auth/login", json=creds).status_code == 200
    assert phone.get(f"/api/surveyor/{s['id']}/routes").status_code == 200

    c.patch(f"/api/surveyors/{s['id']}", json={"active": False})
    assert phone.get("/api/auth/me").status_code == 401                     # out at once
    for _ in range(6):                                                      # not counted as a wrong password
        r = phone.post("/api/auth/login", json=creds)
        assert r.status_code == 403 and "מושבת" in r.json()["detail"] and "set-cookie" not in r.headers
    r = phone.post("/api/auth/login", json={**creds, "password": "wrong-password"})
    assert r.status_code == 401 and "מושבת" not in r.json()["detail"]       # a guesser learns nothing
    assert next(u for u in c.get("/api/users").json() if u["username"] == "noa-out")["surveyor_inactive"] is True

    c.patch(f"/api/surveyors/{s['id']}", json={"active": True})
    assert phone.get("/api/auth/me").status_code == 401                     # the old session does not come back
    assert phone.post("/api/auth/login", json=creds).status_code == 200


def test_session_of_an_inactive_surveyor_is_refused_even_if_it_still_exists():
    c = as_manager(TestClient(app))
    s = _add(c, "ליאת ישירה")
    creds = {"username": "liat-direct", "password": SURVEYOR_PASSWORD}
    c.post("/api/users", json={**creds, "full_name": "ליאת", "role": "surveyor", "surveyor_id": s["id"]})
    phone = TestClient(app)
    phone.post("/api/auth/login", json=creds)
    with db.get_conn() as conn:
        conn.execute("UPDATE surveyors SET active = 0 WHERE id = ?", (s["id"],))
    assert phone.get("/api/auth/me").status_code == 401
    assert c.get("/api/auth/me").status_code == 200  # managers have no surveyor and are not affected
