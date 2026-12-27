"""Round management: archive, delete and duplicate."""
import os
import tempfile

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from app import geocode  # noqa: E402
from app.db import get_conn  # noqa: E402
from app.main import app  # noqa: E402
from tests.auth_helpers import SURVEYOR_PASSWORD, as_manager, make_surveyor_user  # noqa: E402

H = "מזהה נכס,כתובת,שכונה,lat,lon,פער,חוב"


def _csv(prefix, n=12):
    lines = [H]
    for i in range(n):
        hood = "רחביה" if i % 2 else "טלביה"
        lines.append(f"{prefix}{i},{prefix} רחוב {i},{hood},{31.77 + i / 1000},{35.21 + i / 1000},{i % 3},{100 * (i + 1)}")
    return "\n".join(lines).encode("utf-8")


def _new_round(c, name):
    r = c.post("/api/rounds", data={"name": name}, files={"file": (f"{name}.csv", _csv(name))})
    assert r.status_code == 200, r.text
    return r.json()


def _approved_round(c, name, surveyor_id=1):
    rnd = _new_round(c, name)
    hood = rnd["neighborhoods"][0]["neighborhood"]
    assert c.put(f"/api/rounds/{rnd['id']}/assignments", json={hood: surveyor_id}).status_code == 200
    assert c.post(f"/api/rounds/{rnd['id']}/approve").status_code == 200
    return rnd["id"], hood


def _count(table, where, args):
    with get_conn() as conn:
        return conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE {where}", args).fetchone()["n"]


def _surveyor_login(mgr, username):
    """A field surveyor of its own with a login (the 7 default ones are taken by other test files)."""
    with get_conn() as conn:
        sid = conn.execute("INSERT INTO surveyors(name) VALUES (?)", (f"סוקר {username}",)).lastrowid
    make_surveyor_user(mgr, username, sid)
    s = TestClient(app)
    assert s.post("/api/auth/login", json={"username": username, "password": SURVEYOR_PASSWORD}).status_code == 200
    return sid, s


def setup_module():
    geocode.geocode = lambda a: None


def test_delete_unapproved_round_removes_everything():
    c = as_manager(TestClient(app))
    rnd = _new_round(c, "מחיקה")
    rid = rnd["id"]
    c.put(f"/api/rounds/{rid}/assignments", json={rnd["neighborhoods"][0]["neighborhood"]: 1})
    assert _count("properties", "round_id = ?", (rid,)) == 12
    r = c.delete(f"/api/rounds/{rid}")
    assert r.status_code == 200 and r.json()["name"] == "מחיקה"
    assert c.get(f"/api/rounds/{rid}").status_code == 404
    assert _count("properties", "round_id = ?", (rid,)) == 0
    assert _count("assignments", "round_id = ?", (rid,)) == 0
    assert c.delete(f"/api/rounds/{rid}").status_code == 404


def test_approved_round_must_be_archived_before_delete():
    c = as_manager(TestClient(app))
    rid, _ = _approved_round(c, "מאושר")
    route = c.get("/api/surveyor/1/routes").json()["routes"]
    route_id = next(r["id"] for r in route if r["round_id"] == rid)
    opened = c.post(f"/api/routes/{route_id}/open", json={"lat": 31.77, "lon": 35.21}).json()
    pid = opened["stops"][0]["property_id"]
    assert c.post(f"/api/routes/{route_id}/stops/{pid}", json={"action": "done"}).status_code == 200

    r = c.delete(f"/api/rounds/{rid}")
    assert r.status_code == 409 and "ארכיון" in r.json()["detail"]
    assert c.post(f"/api/rounds/{rid}/archive", json={"archived": True}).status_code == 200
    assert c.delete(f"/api/rounds/{rid}").status_code == 200
    # routes, stops and visit events went with it
    assert _count("routes", "round_id = ?", (rid,)) == 0
    assert _count("route_stops", "route_id = ?", (route_id,)) == 0
    assert _count("visit_events", "route_id = ?", (route_id,)) == 0


def test_archive_hides_from_surveyor_and_locks_round():
    mgr = as_manager(TestClient(app))
    sid, s = _surveyor_login(mgr, "arch2")
    rid, hood = _approved_round(mgr, "ארכיון", surveyor_id=sid)
    mine = lambda: [r for r in s.get(f"/api/surveyor/{sid}/routes").json()["routes"] if r["round_id"] == rid]  # noqa: E731
    route_id = mine()[0]["id"]

    r = mgr.post(f"/api/rounds/{rid}/archive", json={"archived": True})
    assert r.status_code == 200 and r.json()["archived_at"]
    assert mine() == []                                                   # hidden from the surveyor
    assert s.post(f"/api/routes/{route_id}/open", json={"lat": 0, "lon": 0}).status_code == 409
    listed = next(x for x in mgr.get("/api/rounds").json() if x["id"] == rid)
    assert listed["archived_at"]                                         # still listed for the manager
    assert mgr.get(f"/api/rounds/{rid}/report").status_code == 200        # and its report is kept

    # back from the archive: visible again
    r = mgr.post(f"/api/rounds/{rid}/archive", json={"archived": False})
    assert r.status_code == 200 and r.json()["archived_at"] is None
    assert [x["id"] for x in mine()] == [route_id]


def test_archived_unapproved_round_is_read_only():
    c = as_manager(TestClient(app))
    rnd = _new_round(c, "נעול")
    rid, hood = rnd["id"], rnd["neighborhoods"][0]["neighborhood"]
    c.post(f"/api/rounds/{rid}/archive", json={"archived": True})
    assert c.put(f"/api/rounds/{rid}/assignments", json={hood: 1}).status_code == 409
    assert c.put(f"/api/rounds/{rid}/criteria", json=rnd["criteria"]).status_code == 409
    assert c.post(f"/api/rounds/{rid}/approve").status_code == 409
    c.post(f"/api/rounds/{rid}/archive", json={"archived": False})
    assert c.put(f"/api/rounds/{rid}/assignments", json={hood: 1}).status_code == 200


def test_duplicate_copies_properties_weights_and_assignments():
    c = as_manager(TestClient(app))
    rid, hood = _approved_round(c, "מקור")
    src = c.get(f"/api/rounds/{rid}").json()
    crit = [{**x, "weight": 3} if x["role"] == "prob" else x for x in src["criteria"]]

    copy = c.post(f"/api/rounds/{rid}/duplicate", json={}).json()
    assert copy["id"] != rid and copy["name"] == "מקור (עותק)"
    assert copy["status"] == "scored" and copy["archived_at"] is None
    assert copy["criteria"] == src["criteria"]
    assert {h["neighborhood"]: h["surveyor_id"] for h in copy["neighborhoods"]}[hood] == 1
    assert _count("properties", "round_id = ?", (copy["id"],)) == 12
    assert _count("routes", "round_id = ?", (copy["id"],)) == 0          # no routes until it is approved
    src_rank = [(p["ext_id"], p["score"]) for p in c.get(f"/api/rounds/{rid}/ranking").json()]
    copy_rank = [(p["ext_id"], p["score"]) for p in c.get(f"/api/rounds/{copy['id']}/ranking").json()]
    assert copy_rank == src_rank

    # the copy is independent: it can be changed while the source stays locked
    assert c.put(f"/api/rounds/{copy['id']}/criteria", json=crit).status_code == 200
    assert c.put(f"/api/rounds/{rid}/criteria", json=crit).status_code == 409
    # and deleting the copy leaves the source alone
    assert c.delete(f"/api/rounds/{copy['id']}").status_code == 200
    assert _count("properties", "round_id = ?", (rid,)) == 12


def test_duplicate_takes_a_name_and_works_from_the_archive():
    c = as_manager(TestClient(app))
    rnd = _new_round(c, "ישן")
    c.post(f"/api/rounds/{rnd['id']}/archive", json={"archived": True})
    copy = c.post(f"/api/rounds/{rnd['id']}/duplicate", json={"name": "  סבב ינואר  "}).json()
    assert copy["name"] == "סבב ינואר" and copy["archived_at"] is None


def test_round_management_needs_manager():
    mgr = as_manager(TestClient(app))
    rnd = _new_round(mgr, "הרשאות-ניהול")
    _, s = _surveyor_login(mgr, "arch3")
    rid = rnd["id"]
    assert s.delete(f"/api/rounds/{rid}").status_code == 403
    assert s.post(f"/api/rounds/{rid}/archive", json={"archived": True}).status_code == 403
    assert s.post(f"/api/rounds/{rid}/duplicate", json={}).status_code == 403
    assert TestClient(app).delete(f"/api/rounds/{rid}").status_code == 401
