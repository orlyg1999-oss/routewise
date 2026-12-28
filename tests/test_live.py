"""Rerouting from the surveyor's current location, and the manager's live dashboard."""
import os
import tempfile

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from tests.auth_helpers import as_manager  # noqa: E402

from app import geocode  # noqa: E402
from app.main import app  # noqa: E402
from app.routing import build_route  # noqa: E402
from scripts.make_synthetic import main as make_file  # noqa: E402

geocode.geocode = lambda a: None


def _approved_route(c):
    path = os.path.join(tempfile.mkdtemp(), "p.xlsx")
    make_file(path)
    with open(path, "rb") as f:
        rnd = c.post("/api/rounds", data={"name": "סבב מעקב"}, files={"file": ("p.xlsx", f.read())}).json()
    rid = rnd["id"]
    hood = rnd["neighborhoods"][0]["neighborhood"]
    c.put(f"/api/rounds/{rid}/assignments", json={hood: 2})
    c.post(f"/api/rounds/{rid}/approve")
    route_id = next(r["id"] for r in c.get("/api/surveyor/2/routes").json()["routes"] if r["round_id"] == rid)
    return rid, route_id


def test_reroute_reorders_pending_and_keeps_skips_last():
    c = as_manager(TestClient(app))
    rid, route_id = _approved_route(c)
    assert c.post(f"/api/routes/{route_id}/reroute", json={"lat": 31.77, "lon": 35.21}).status_code == 400  # not opened

    route = c.post(f"/api/routes/{route_id}/open", json={}).json()
    s1, s2 = route["stops"][0]["property_id"], route["stops"][1]["property_id"]
    url = f"/api/routes/{route_id}/stops"
    c.post(f"{url}/{s1}", json={"action": "done"})
    c.post(f"{url}/{s2}", json={"action": "skip"})

    pending = [s for s in c.get(f"/api/routes/{route_id}").json()["stops"] if s["status"] == "pending"]
    far = pending[len(pending) // 2]  # stand at a property in the middle of the remaining route
    assert c.post(f"/api/routes/{route_id}/reroute", json={}).status_code == 400            # no location
    assert c.post(f"/api/routes/{route_id}/reroute", json={"lat": 32.08, "lon": 34.78}).status_code == 400  # Tel Aviv

    new = c.post(f"/api/routes/{route_id}/reroute", json={"lat": far["lat"], "lon": far["lon"]}).json()
    new_pending = [s for s in new["stops"] if s["status"] == "pending"]
    assert {s["property_id"] for s in new_pending} == {s["property_id"] for s in pending}
    assert new_pending[-1]["property_id"] == s2                  # the skipped stop stays at the end
    fresh = [s for s in pending if s["property_id"] != s2]
    expected = build_route((far["lat"], far["lon"]), [(s["lat"], s["lon"]) for s in fresh], [s["score"] for s in fresh])
    assert [s["property_id"] for s in new_pending[:-1]] == [fresh[i]["property_id"] for i in expected]
    assert new["start"]["source"] == "reroute" and new["rerouted_at"]
    assert next(s for s in new["stops"] if s["property_id"] == s1)["status"] == "done"

    rep = c.get(f"/api/rounds/{rid}/report").json()["routes"][0]
    planned = [s["planned_seq"] for s in rep["stops"]]
    assert planned == sorted(planned) == list(range(1, len(planned) + 1))  # the report keeps the original plan


def test_live_dashboard():
    c = as_manager(TestClient(app))
    rid, route_id = _approved_route(c)
    d = c.get(f"/api/rounds/{rid}/live").json()
    assert d["routes"][0]["status"] == "not_opened" and d["events"] == [] and d["stops"] == []

    route = c.post(f"/api/routes/{route_id}/open", json={}).json()
    s1, s2 = route["stops"][0]["property_id"], route["stops"][1]["property_id"]
    url = f"/api/routes/{route_id}/stops"
    c.post(f"{url}/{s1}", json={"action": "done"})
    c.post(f"{url}/{s2}", json={"action": "not_done", "reason": "refused"})

    d = c.get(f"/api/rounds/{rid}/live").json()
    r = d["routes"][0]
    assert r["status"] == "active" and (r["done"], r["not_done"]) == (1, 1)
    assert r["pending"] == r["total"] - 2 and r["visited_value"] > 0
    assert r["last_event"]["action"] == "not_done" and r["minutes_since_activity"] == 0
    assert d["totals"]["done"] == 1 and d["totals"]["active_routes"] == 1
    assert [e["action"] for e in d["events"]] == ["not_done", "done"]   # newest first
    assert d["events"][0]["reason_label"] == "סירוב"
    nexts = [s for s in d["stops"] if s["is_next"]]
    assert len(nexts) == 1 and nexts[0]["address"] == r["next"]["address"]

    assert c.get("/api/rounds/99999/live").status_code == 404


def test_route_is_idle_only_after_ninety_minutes():
    from datetime import timedelta

    from app.clock import utc_now
    from app.db import get_conn

    c = as_manager(TestClient(app))
    rid, route_id = _approved_route(c)
    c.post(f"/api/routes/{route_id}/open", json={})
    for minutes, status in ((80, "active"), (91, "idle")):
        opened = (utc_now() - timedelta(minutes=minutes)).isoformat(timespec="seconds")
        with get_conn() as conn:
            conn.execute("UPDATE routes SET built_at = ? WHERE id = ?", (opened, route_id))
        d = c.get(f"/api/rounds/{rid}/live").json()
        assert d["idle_minutes"] == 90 and d["routes"][0]["status"] == status
