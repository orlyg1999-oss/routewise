"""Times are stored in UTC and shown in Israel time, whatever zone the server or the browser runs in."""
import csv
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from tests.test_live import _approved_route  # first: it points the app at a temporary database
from tests.auth_helpers import as_manager

from app import clock
from app.db import get_conn
from app.main import app

FRONT = pathlib.Path(__file__).resolve().parent.parent / "frontend"
node = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")


def test_israel_text_winter_summer_and_midnight():
    assert clock.israel_text("2026-12-27T09:32:48") == "2026-12-27T11:32:48"
    assert clock.israel_text("2026-07-01T09:00:00") == "2026-07-01T12:00:00"   # summer time
    assert clock.israel_text("2026-12-26T22:30:00") == "2026-12-27T00:30:00"   # already the next day in Israel


def test_server_stores_utc_and_the_report_uses_israel_time():
    c = as_manager(TestClient(app))
    rid, route_id = _approved_route(c)
    stops = c.post(f"/api/routes/{route_id}/open", json={}).json()["stops"]
    for s in stops[:2]:
        assert c.post(f"/api/routes/{route_id}/stops/{s['property_id']}", json={"action": "done"}).status_code == 200
    utc = datetime.now(timezone.utc).replace(tzinfo=None)
    with get_conn() as conn:
        rt = conn.execute("SELECT built_at FROM routes WHERE id = ?", (route_id,)).fetchone()
        ev = conn.execute("SELECT ts FROM visit_events WHERE route_id = ?", (route_id,)).fetchone()
        rnd = conn.execute("SELECT created_at, approved_at FROM rounds WHERE id = ?", (rid,)).fetchone()
        for ts in (rt["built_at"], ev["ts"], rnd["created_at"], rnd["approved_at"]):
            assert abs((datetime.fromisoformat(ts) - utc).total_seconds()) < 120
        # half past midnight and ten in the morning in Israel: one working day, but two UTC dates
        for s, ts in zip(stops, ("2026-12-26T22:30:00", "2026-12-27T08:00:00")):
            conn.execute("UPDATE route_stops SET updated_at = ? WHERE route_id = ? AND property_id = ?",
                         (ts, route_id, s["property_id"]))
    live = c.get(f"/api/rounds/{rid}/live").json()
    assert next(r for r in live["routes"] if r["route_id"] == route_id)["minutes_since_activity"] in (0, 1, 2)
    route = next(r for r in c.get(f"/api/rounds/{rid}/report").json()["routes"] if r["route_id"] == route_id)
    assert route["done"] == 2 and route["visits_per_day"] == 2
    rows = list(csv.reader(io.StringIO(c.get(f"/api/rounds/{rid}/report.csv").content.decode("utf-8-sig"))))
    marked = {r[rows[0].index("זמן סימון")] for r in rows[1:]} - {""}
    assert marked == {"2026-12-27T00:30:00", "2026-12-27T10:00:00"}


@node
@pytest.mark.parametrize("zone", ["UTC", "Asia/Jerusalem", "America/New_York"])
def test_screens_show_israel_time_in_any_browser_zone(zone):
    common = (FRONT / "common.js").read_text(encoding="utf-8")
    helpers = "\n".join(re.findall(r"^const (?:serverDate|fmtTime) = .*$", common, re.M))
    code = helpers + """
      const P = require(process.argv[1]);
      const sheet = (t) => P.buildPrintSheet({ neighborhood: "x", stops: [{ seq: 1, address: "a", status: "done", updated_at: t }] });
      const T = ["2026-12-27T09:32:48", "2026-12-27T09:32:48.000Z", "2026-07-01T09:32:48", "2026-12-26T22:30:00"];
      process.stdout.write(JSON.stringify({ screen: T.map(fmtTime), print: T.map((t) => /בוצע (\\d\\d:\\d\\d)/.exec(sheet(t))[1]), empty: fmtTime(null) }));"""
    r = subprocess.run(["node", "-e", code, str(FRONT / "print-route.js")], capture_output=True, text=True,
                       encoding="utf-8", timeout=60, env={**os.environ, "TZ": zone})
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["print"] == ["11:32", "11:32", "12:32", "00:30"]
    assert [re.search(r"\d{1,2}:\d\d", s).group().zfill(5) for s in out["screen"]] == out["print"]
    assert "27" in out["screen"][3] and out["empty"] == ""     # the date moves to the next day too
