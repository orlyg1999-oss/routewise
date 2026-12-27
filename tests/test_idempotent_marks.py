"""Marks that carry an id and the phone's time: sent twice -> recorded once; a late mark never overwrites a newer one.
Runs on SQLite, and on Postgres in CI (TEST_DATABASE_URL)."""
import os
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from tests.auth_helpers import as_manager  # noqa: E402

from app import geocode  # noqa: E402
from app.db import get_conn  # noqa: E402
from app.main import app  # noqa: E402
from scripts.make_synthetic import main as make_file  # noqa: E402

geocode.geocode = lambda a: None


def _route(c):
    """An opened route with synthetic stops. Returns (route_id, [property ids in visit order])."""
    path = os.path.join(tempfile.mkdtemp(), "p.xlsx")
    make_file(path)
    with open(path, "rb") as f:
        rnd = c.post("/api/rounds", data={"name": "סבב סימונים"}, files={"file": ("p.xlsx", f.read())}).json()
    rid, hood = rnd["id"], rnd["neighborhoods"][0]["neighborhood"]
    c.put(f"/api/rounds/{rid}/assignments", json={hood: 2})
    c.post(f"/api/rounds/{rid}/approve")
    route_id = next(r["id"] for r in c.get("/api/surveyor/2/routes").json()["routes"] if r["round_id"] == rid)
    route = c.post(f"/api/routes/{route_id}/open", json={}).json()
    return route_id, [s["property_id"] for s in route["stops"]]


def _url(route_id, pid):
    return f"/api/routes/{route_id}/stops/{pid}"


def _iso(delta=timedelta(0)):
    return (datetime.now(timezone.utc) + delta).isoformat()


def _mid():
    return uuid.uuid4().hex


def _events(route_id, pid=None):
    with get_conn() as conn:
        q, args = "SELECT * FROM visit_events WHERE route_id = ? AND action != 'reroute'", [route_id]
        if pid is not None:
            q, args = q + " AND property_id = ?", args + [pid]
        return [dict(r) for r in conn.execute(q + " ORDER BY id", args).fetchall()]


def _stop(route, pid):
    return next(s for s in route["stops"] if s["property_id"] == pid)


def test_same_mark_id_sent_twice_is_recorded_once():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    body = {"action": "done", "client_mark_id": _mid(), "client_ts": _iso()}
    first = c.post(_url(rid, pids[0]), json=body)
    again = c.post(_url(rid, pids[0]), json=body)
    assert first.status_code == again.status_code == 200
    assert first.json()["mark_result"] == "applied" and again.json()["mark_result"] == "duplicate"
    assert _stop(again.json(), pids[0])["status"] == "done"              # the current state comes back
    assert len(_events(rid, pids[0])) == 1
    assert c.get(f"/api/routes/{rid}").json()["counts"]["done"] == 1


def test_a_resent_skip_does_not_skip_a_second_stop():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    body = {"action": "skip", "client_mark_id": _mid(), "client_ts": _iso()}
    c.post(_url(rid, pids[0]), json=body)
    after_first = c.get(f"/api/routes/{rid}").json()
    again = c.post(_url(rid, pids[0]), json=body).json()
    assert [s["property_id"] for s in again["stops"]] == [s["property_id"] for s in after_first["stops"]]
    assert _stop(again, pids[0])["skips"] == 1 and len(_events(rid, pids[0])) == 1


def test_phone_time_and_server_time_are_both_kept():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    pressed = datetime.now(timezone.utc) - timedelta(hours=2)
    r = c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": _mid(), "client_ts": pressed.isoformat()})
    assert r.status_code == 200
    ev = _events(rid, pids[0])[0]
    assert ev["client_ts"] == pressed.isoformat()                         # as the phone sent it
    assert ev["client_mark_id"] and ev["ts"]                              # and when the server received it
    received = datetime.fromisoformat(ev["ts"])
    assert abs((received - datetime.now()).total_seconds()) < 120         # server local time, like before
    # the visit shows the time it really happened, not the time the server heard about it
    shown = datetime.fromisoformat(_stop(r.json(), pids[0])["updated_at"])
    assert abs((shown - (pressed.astimezone().replace(tzinfo=None))).total_seconds()) < 2


def test_future_or_invalid_time_is_rejected_in_hebrew_and_changes_nothing():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    bad = [
        (_iso(timedelta(hours=1)), "בעתיד"),
        ("אתמול בערב", "לא תקינה"),
        ("2026-13-45T99:00:00Z", "לא תקינה"),
        (datetime.now().isoformat(), "לא תקינה"),                       # no time zone: which clock is it?
        (_iso(timedelta(days=-30)), "ישנה"),
        # outside the range datetime can hold once converted to UTC: used to be a 500 (OverflowError)
        ("0001-01-01T00:00:00+14:00", "לא תקינה"),
        ("0001-01-01T00:00:00+23:59", "לא תקינה"),
        ("9999-12-31T23:59:59-14:00", "לא תקינה"),
        ("9999-12-31T23:59:59-23:59", "לא תקינה"),
    ]
    for ts, word in bad:
        r = c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": _mid(), "client_ts": ts})
        assert r.status_code == 400, ts
        assert "שעת הסימון" in r.json()["detail"] and word in r.json()["detail"]
    r = c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": "bad id!", "client_ts": _iso()})
    assert r.status_code == 400 and "מזהה" in r.json()["detail"]
    assert _events(rid) == []
    assert _stop(c.get(f"/api/routes/{rid}").json(), pids[0])["status"] == "pending"


def test_small_clock_skew_ahead_is_accepted():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    r = c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": _mid(), "client_ts": _iso(timedelta(minutes=2))})
    assert r.status_code == 200 and r.json()["mark_result"] == "applied"


def test_late_old_mark_does_not_overwrite_a_newer_one():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    older, newer = _iso(timedelta(minutes=-30)), _iso(timedelta(minutes=-10))
    c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": _mid(), "client_ts": newer})
    old_id = _mid()
    late = {"action": "not_done", "reason": "locked", "client_mark_id": old_id, "client_ts": older}
    r = c.post(_url(rid, pids[0]), json=late)
    assert r.status_code == 200 and r.json()["mark_result"] == "stale"
    assert _stop(r.json(), pids[0])["status"] == "done" and _stop(r.json(), pids[0])["reason"] is None
    assert c.post(_url(rid, pids[0]), json=late).json()["mark_result"] == "stale"   # still ignored when retried
    assert [e["action"] for e in _events(rid, pids[0])] == ["done"]                  # nothing recorded for it
    # an old undo is ignored too, a newer mark still wins
    undo = {"action": "undo", "client_mark_id": _mid(), "client_ts": older}
    assert c.post(_url(rid, pids[0]), json=undo).json()["mark_result"] == "stale"
    r = c.post(_url(rid, pids[0]), json={"action": "undo", "client_mark_id": _mid(), "client_ts": _iso()})
    assert r.json()["mark_result"] == "applied" and _stop(r.json(), pids[0])["status"] == "pending"


def test_marks_on_different_stops_are_independent_of_each_other_order():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": _mid(), "client_ts": _iso()})
    r = c.post(_url(rid, pids[1]), json={"action": "done", "client_mark_id": _mid(), "client_ts": _iso(timedelta(minutes=-20))})
    assert r.json()["mark_result"] == "applied"     # older than another stop's mark, but a different stop


def test_requests_without_an_id_work_as_before():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    r = c.post(_url(rid, pids[0]), json={"action": "done"})
    assert r.status_code == 200 and "mark_result" not in r.json()
    assert _stop(r.json(), pids[0])["status"] == "done"
    # the same plain request twice is two events, exactly like today
    c.post(_url(rid, pids[1]), json={"action": "not_done", "reason": "locked"})
    c.post(_url(rid, pids[1]), json={"action": "not_done", "reason": "locked"})
    assert len(_events(rid, pids[1])) == 2
    assert all(e["client_mark_id"] is None for e in _events(rid))
    # a plain mark is never treated as late, even after a mark whose phone clock was a little ahead
    c.post(_url(rid, pids[2]), json={"action": "done", "client_mark_id": _mid(), "client_ts": _iso(timedelta(minutes=4))})
    r = c.post(_url(rid, pids[2]), json={"action": "undo"})
    assert _stop(r.json(), pids[2])["status"] == "pending"
    assert c.post(_url(rid, pids[0]), json={"action": "nonsense"}).status_code == 400
    assert c.post(_url(rid, pids[0]), json={"action": "not_done"}).status_code == 400


def test_the_same_id_on_two_routes_is_not_a_duplicate():
    c = as_manager(TestClient(app))
    rid1, pids1 = _route(c)
    rid2, pids2 = _route(c)
    mid = _mid()
    a = c.post(_url(rid1, pids1[0]), json={"action": "done", "client_mark_id": mid}).json()
    b = c.post(_url(rid2, pids2[0]), json={"action": "done", "client_mark_id": mid}).json()
    assert a["mark_result"] == b["mark_result"] == "applied"


def test_simultaneous_sends_of_the_same_id_record_one_row():
    login = as_manager(TestClient(app))
    rid, pids = _route(login)
    body = {"action": "skip", "client_mark_id": _mid(), "client_ts": _iso()}
    clients = [as_manager(TestClient(app)) for _ in range(8)]

    def send(cl):
        return cl.post(_url(rid, pids[0]), json=body)

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(send, clients))
    assert [r.status_code for r in responses] == [200] * 8, [r.text for r in responses if r.status_code != 200]
    results = sorted(r.json()["mark_result"] for r in responses)
    assert results == ["applied"] + ["duplicate"] * 7
    assert len(_events(rid, pids[0])) == 1
    assert _stop(login.get(f"/api/routes/{rid}").json(), pids[0])["skips"] == 1


def test_database_rejects_a_second_row_with_the_same_mark_id():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    mid = _mid()
    sql = "INSERT INTO visit_events(route_id, property_id, action, ts, client_mark_id) VALUES (?,?,?,?,?)"
    with get_conn() as conn:
        assert conn.execute(sql + " ON CONFLICT DO NOTHING RETURNING id", (rid, pids[0], "done", "2026-01-01T00:00:00", mid)).fetchall()
        assert not conn.execute(sql + " ON CONFLICT DO NOTHING RETURNING id", (rid, pids[0], "done", "2026-01-01T00:00:00", mid)).fetchall()
        # rows without an id never collide
        for _ in range(2):
            assert conn.execute(sql + " RETURNING id", (rid, pids[0], "done", "2026-01-01T00:00:00", None)).fetchall()


def test_year_1_and_9999_times_get_a_400_not_a_500():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    for ts, word in [("0001-01-01T00:00:00Z", "ישנה"), ("9999-12-31T23:59:59Z", "בעתיד"),
                     ("0001-01-01T00:00:00+14:00", "לא תקינה"), ("9999-12-31T23:59:59-14:00", "לא תקינה")]:
        r = c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": _mid(), "client_ts": ts})
        assert r.status_code == 400 and word in r.json()["detail"], (ts, r.status_code, r.text)
    assert _events(rid) == []


# ---- a skip for a stop that is no longer waiting: duplicate and stale are decided before the 400 ----

def test_resent_skip_after_the_stop_was_marked_done_is_a_duplicate_not_a_400():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    skip = {"action": "skip", "client_mark_id": _mid(), "client_ts": _iso(timedelta(minutes=-5))}
    assert c.post(_url(rid, pids[0]), json=skip).json()["mark_result"] == "applied"
    # the stop comes back to the front after the others, and is then marked done
    c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": _mid(), "client_ts": _iso()})
    r = c.post(_url(rid, pids[0]), json=skip)             # the phone did not get the first answer, so it sends again
    assert r.status_code == 200 and r.json()["mark_result"] == "duplicate"
    assert _stop(r.json(), pids[0])["status"] == "done"
    assert [e["action"] for e in _events(rid, pids[0])] == ["skip", "done"]


def test_late_old_skip_after_the_stop_was_marked_done_is_stale_not_a_400():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": _mid(), "client_ts": _iso(timedelta(minutes=-10))})
    late = {"action": "skip", "client_mark_id": _mid(), "client_ts": _iso(timedelta(minutes=-30))}
    r = c.post(_url(rid, pids[0]), json=late)
    assert r.status_code == 200 and r.json()["mark_result"] == "stale"
    assert _stop(r.json(), pids[0])["status"] == "done"
    assert c.post(_url(rid, pids[0]), json=late).json()["mark_result"] == "stale"   # still ignored when retried
    assert [e["action"] for e in _events(rid, pids[0])] == ["done"]                  # nothing recorded for it


def test_a_new_skip_for_a_stop_that_is_not_waiting_is_still_a_400():
    c = as_manager(TestClient(app))
    rid, pids = _route(c)
    c.post(_url(rid, pids[0]), json={"action": "done", "client_mark_id": _mid(), "client_ts": _iso(timedelta(minutes=-10))})
    for body in ({"action": "skip", "client_mark_id": _mid(), "client_ts": _iso()},   # newer than the stop's state
                 {"action": "skip", "client_mark_id": _mid()},                         # no time at all
                 {"action": "skip"}):                                                  # no id: as before
        r = c.post(_url(rid, pids[0]), json=body)
        assert r.status_code == 400 and "ממתין" in r.json()["detail"]
    assert [e["action"] for e in _events(rid, pids[0])] == ["done"]                    # the failed ones left nothing
    assert c.get(f"/api/routes/{rid}").json()["counts"]["done"] == 1
