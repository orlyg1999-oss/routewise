"""Success metrics: gap answer after "done", debt amount and actual visits from the paper forms, report and CSV."""
import csv
import io
import os
import tempfile

os.environ.setdefault("ROUTEWISE_DB", os.path.join(tempfile.mkdtemp(), "test.db"))
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "")

from fastapi.testclient import TestClient  # noqa: E402

from app import geocode  # noqa: E402
from app.db import get_conn  # noqa: E402
from app.main import app  # noqa: E402
from app.metrics import gap_answer, round_metrics, route_metrics  # noqa: E402
from tests.auth_helpers import SURVEYOR_PASSWORD, as_manager, make_surveyor_user  # noqa: E402


def _csv(prefix, n=8):
    lines = ["מזהה נכס,כתובת,שכונה,lat,lon,פער,חוב"]
    lines += [f"{prefix}{i},{prefix} {i},רחביה,{31.77 + i / 1000},35.21,{i % 2},{100 * (i + 1)}" for i in range(n)]
    return "\n".join(lines).encode("utf-8")


def _setup(name):
    """An approved round with one route, opened by its surveyor. Returns (manager, surveyor, rid, route, stops)."""
    geocode.geocode = lambda a: None
    mgr = as_manager(TestClient(app))
    with get_conn() as conn:
        sid = conn.execute("INSERT INTO surveyors(name) VALUES (?)", (f"סוקר {name}",)).lastrowid
    make_surveyor_user(mgr, name, sid)
    s = TestClient(app)
    assert s.post("/api/auth/login", json={"username": name, "password": SURVEYOR_PASSWORD}).status_code == 200
    rid = mgr.post("/api/rounds", data={"name": name}, files={"file": (f"{name}.csv", _csv(name))}).json()["id"]
    assert mgr.put(f"/api/rounds/{rid}/assignments", json={"רחביה": sid}).status_code == 200
    assert mgr.post(f"/api/rounds/{rid}/approve").status_code == 200
    route = s.get(f"/api/surveyor/{sid}/routes").json()["routes"][0]["id"]
    stops = [x["property_id"] for x in s.post(f"/api/routes/{route}/open", json={"lat": 31.77, "lon": 35.21}).json()["stops"]]
    return mgr, s, rid, route, stops


def _mark(c, route, pid, action, **kw):
    r = c.post(f"/api/routes/{route}/stops/{pid}", json={"action": action, **kw})
    assert r.status_code == 200, r.text


def _gap(c, route, pid, found):
    return c.post(f"/api/routes/{route}/stops/{pid}/gap", json={"found": found})


def _report(mgr, rid):
    rep = mgr.get(f"/api/rounds/{rid}/report").json()
    return rep, rep["routes"][0]


def test_gap_answer_needs_done():
    mgr, s, rid, route, stops = _setup("gap1")
    r = _gap(s, route, stops[0], True)
    assert r.status_code == 400 and "בוצע" in r.json()["detail"]
    _mark(s, route, stops[0], "done")
    r = _gap(s, route, stops[0], True)
    assert r.status_code == 200 and r.json()["gap"] is True
    assert _gap(s, route, stops[0], True).json()["gap"] is True  # sending it again changes nothing
    assert _gap(s, route, 999999, True).status_code == 404


def test_full_metrics_flow():
    mgr, s, rid, route, stops = _setup("gap2")
    for pid in stops[:4]:
        _mark(s, route, pid, "done")
    _mark(s, route, stops[4], "not_done", reason="locked")
    _gap(s, route, stops[0], True)
    _gap(s, route, stops[1], True)
    _gap(s, route, stops[2], False)
    # stops[3] done but not answered

    # the manager enters the amounts and the paper count
    assert mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": 1200}).status_code == 200
    assert mgr.put(f"/api/routes/{route}/actual-visits", json={"count": 5}).status_code == 200

    rep, r = _report(mgr, rid)
    assert (r["gaps_yes"], r["gaps_no"], r["gaps_unanswered"]) == (2, 1, 1)
    assert r["debt_total"] == 1200 and r["debt_missing"] == 1        # stops[1] waits for its amount
    assert r["actual_visits"] == 5 and r["adoption"] == 0.8          # 4 marked done out of 5 really made
    assert r["work_days"] == 1 and r["debt_per_day"] == 1200 and r["done_per_day"] == 4
    m = rep["metrics"]
    assert m["debt_total"] == 1200 and m["surveyor_days"] == 1 and m["debt_per_surveyor_day"] == 1200
    assert m["visits_per_surveyor_day"] == 4 and m["adoption"] == 0.8 and m["adoption_routes"] == 1
    by_pid = {x["property_id"]: x for x in r["stops"]}
    assert by_pid[stops[0]]["gap"] is True and by_pid[stops[2]]["gap"] is False and by_pid[stops[3]]["gap"] is None

    # report CSV: two new columns
    rows = list(csv.reader(io.StringIO(mgr.get(f"/api/rounds/{rid}/report.csv").content.decode("utf-8-sig"))))
    assert rows[0][-2:] == ["נמצא פער", "סכום חוב (₪)"]
    by_ext = {row[3]: row for row in rows[1:]}
    labels = sorted(row[-2] for row in rows[1:] if row[7] == "בוצע")
    assert labels == ["כן", "כן", "לא", "לא נענה"]
    assert "1200" in {row[-1].split(".")[0] for row in by_ext.values()}

    # metrics CSV: one row per route and a total row
    mrows = list(csv.reader(io.StringIO(mgr.get(f"/api/rounds/{rid}/metrics.csv").content.decode("utf-8-sig"))))
    assert mrows[0][0] == "שכונה" and "שיעור אימוץ" in mrows[0]
    assert len(mrows) == 3 and mrows[-1][0] == 'סה"כ' and mrows[-1][-1] == "80%"


def test_debt_only_for_a_gap_and_in_range():
    mgr, s, rid, route, stops = _setup("gap3")
    _mark(s, route, stops[0], "done")
    _gap(s, route, stops[0], False)
    r = mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": 500})
    assert r.status_code == 400 and "פער" in r.json()["detail"]
    _gap(s, route, stops[0], True)
    assert mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": -1}).status_code == 400
    assert mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": 10**9}).status_code == 400
    assert mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": 750.5}).status_code == 200
    assert mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": None}).status_code == 200  # clear
    assert mgr.put(f"/api/routes/{route}/actual-visits", json={"count": -1}).status_code == 400
    assert mgr.put("/api/routes/999999/actual-visits", json={"count": 1}).status_code == 404


def test_answer_no_clears_the_amount():
    mgr, s, rid, route, stops = _setup("gap4")
    _mark(s, route, stops[0], "done")
    _gap(s, route, stops[0], True)
    mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": 900})
    _gap(s, route, stops[0], False)
    _, r = _report(mgr, rid)
    assert r["debt_total"] == 0 and r["gaps_yes"] == 0 and r["gaps_no"] == 1


def test_undo_drops_the_answer_until_answered_again():
    mgr, s, rid, route, stops = _setup("gap5")
    _mark(s, route, stops[0], "done")
    _gap(s, route, stops[0], True)
    mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": 400})
    _mark(s, route, stops[0], "undo")
    _, r = _report(mgr, rid)
    assert r["gaps_yes"] == 0 and r["debt_total"] == 0
    _mark(s, route, stops[0], "done")                       # done again: the old answer belongs to the old "done"
    _, r = _report(mgr, rid)
    assert r["gaps_yes"] == 0 and r["gaps_unanswered"] == 1 and r["debt_total"] == 0
    _gap(s, route, stops[0], True)
    _, r = _report(mgr, rid)
    assert r["gaps_yes"] == 1


def test_who_may_do_what():
    mgr, s, rid, route, stops = _setup("gap6")
    _mark(s, route, stops[0], "done")
    # the manager may answer for the surveyor (from the paper form); the surveyor may not enter amounts
    assert _gap(mgr, route, stops[0], True).status_code == 200
    assert s.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": 1}).status_code == 403
    assert s.put(f"/api/routes/{route}/actual-visits", json={"count": 1}).status_code == 403
    # another surveyor can't answer on this route
    mgr2, other, *_ = _setup("gap7")
    assert _gap(other, route, stops[0], False).status_code == 403
    # an archived round is read-only
    mgr.post(f"/api/rounds/{rid}/archive", json={"archived": True})
    assert mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": 5}).status_code == 409
    assert mgr.put(f"/api/routes/{route}/actual-visits", json={"count": 3}).status_code == 409
    assert _gap(s, route, stops[0], False).status_code == 409


def test_metrics_math():
    def stop(status, gap=None, debt=None, day="2026-12-01", marked="2026-12-01T08:00:00.000000Z",
             gap_at="2026-12-01T08:01:00.000000Z"):
        return {"status": status, "gap_found": gap, "gap_at": gap_at if gap is not None else None,
                "marked_at": marked, "debt_amount": debt, "updated_at": f"{day}T10:00:00"}

    assert gap_answer(stop("done", 1)) is True
    assert gap_answer(stop("done", 0)) is False
    assert gap_answer(stop("not_done", 1)) is None
    assert gap_answer(stop("done", 1, gap_at="2026-12-01T07:00:00.000000Z")) is None   # older than the "done"
    assert gap_answer(stop("done", 1, marked=None)) is True                               # marked before 0006
    stops = [stop("done", 1, 1000), stop("done", 1, 500, day="2026-12-02"), stop("done", 0), stop("pending")]
    r = route_metrics(stops, actual_visits=None)
    assert r["work_days"] == 2 and r["debt_total"] == 1500 and r["debt_per_day"] == 750 and r["adoption"] is None
    t = round_metrics([{**r, "done": 3}, {**route_metrics([], 0), "done": 0}])
    assert t["debt_per_surveyor_day"] == 750 and t["adoption"] is None and t["adoption_routes"] == 0
    assert round_metrics([])["debt_per_surveyor_day"] is None


# ---- part B: the surveyor's answer, through the phone's mark queue ----
import json  # noqa: E402
import re  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

FRONT = Path(__file__).resolve().parent.parent / "frontend"
node = pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")


def test_route_shows_the_answer_but_not_the_amount():
    mgr, s, rid, route, stops = _setup("gap8")
    _mark(s, route, stops[0], "done")
    r = _gap(s, route, stops[0], True)
    body = r.json()
    # the answer comes back as a whole route, like a mark: the phone's queue takes only that as "sent"
    assert isinstance(body["stops"], list) and body["gap"] is True
    mgr.put(f"/api/routes/{route}/stops/{stops[0]}/debt", json={"amount": 300})
    view = {x["property_id"]: x for x in s.get(f"/api/routes/{route}").json()["stops"]}
    assert view[stops[0]]["gap"] is True and view[stops[1]]["gap"] is None
    assert all(k not in view[stops[0]] for k in ("debt_amount", "gap_found", "gap_at"))


def test_queue_replay_done_then_answer_sent_twice_after_a_lost_reply():
    """What mark-queue.js sends: "done" with its id and time, then the answer with its time. A lost reply makes
    the phone send the answer again; the result is the same."""
    from datetime import datetime, timezone
    mgr, s, rid, route, stops = _setup("gap9")
    ts = datetime.now(timezone.utc).isoformat()
    assert s.post(f"/api/routes/{route}/stops/{stops[0]}",
                  json={"action": "done", "reason": None, "client_mark_id": "mark-abcdef12", "client_ts": ts}).status_code == 200
    for _ in range(2):
        r = s.post(f"/api/routes/{route}/stops/{stops[0]}/gap", json={"found": True, "client_ts": ts})
        assert r.status_code == 200 and r.json()["gap"] is True
    _, rep = _report(mgr, rid)
    assert rep["gaps_yes"] == 1 and rep["gaps_unanswered"] == 0
    assert s.post(f"/api/routes/{route}/stops/{stops[0]}/gap", json={"found": True, "client_ts": "bad"}).status_code == 400


def test_the_page_asks_through_the_queue():
    js = (FRONT / "surveyor.js").read_text(encoding="utf-8")
    q = (FRONT / "mark-queue.js").read_text(encoding="utf-8")
    assert '"gap_yes", "gap_no"' in q and "/gap" in q
    assert 'case "gap_yes": return act("gap_yes", pid);' in js and 'case "gap_no": return act("gap_no", pid);' in js
    assert "נמצא פער?" in js and "gapQuestion()" in js


def _run_queue_js(body):
    prelude = "const Q = require(process.argv[1]); const out = (v) => process.stdout.write(JSON.stringify(v));"
    code = prelude + "(async () => {" + body + "})().catch((e) => { console.error(e); process.exit(1); });"
    r = subprocess.run(["node", "-e", code, str(FRONT / "mark-queue.js")], capture_output=True, text=True,
                       encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@node
def test_queue_sends_the_answer_to_the_gap_endpoint():
    got = _run_queue_js("""
      const calls = [];
      const fetchFn = async (url, init) => { calls.push([url, JSON.parse(init.body)]);
        return { ok: true, redirected: false, json: async () => ({ id: 1, stops: [], counts: {} }) }; };
      const send = Q.httpSender(fetchFn);
      await send({ id: 'a1b2c3d4e5', routeId: 1, propertyId: 9, action: 'gap_yes', ts: 'T1' });
      await send({ id: 'a1b2c3d4e6', routeId: 1, propertyId: 9, action: 'gap_no', ts: 'T2' });
      await send({ id: 'a1b2c3d4e7', routeId: 1, propertyId: 9, action: 'done', ts: 'T0' });
      out(calls);
    """)
    assert got[0] == ["/api/routes/1/stops/9/gap", {"found": True, "client_ts": "T1"}]
    assert got[1] == ["/api/routes/1/stops/9/gap", {"found": False, "client_ts": "T2"}]
    assert got[2][0] == "/api/routes/1/stops/9" and got[2][1]["action"] == "done"


@node
def test_waiting_answer_shows_on_a_done_stop_only():
    got = _run_queue_js("""
      const route = { id: 1, stops: [
        { property_id: 1, seq: 1, status: 'pending', gap: null },
        { property_id: 2, seq: 2, status: 'pending', gap: null },
        { property_id: 3, seq: 3, status: 'done', gap: true } ] };
      const items = [
        { routeId: 1, propertyId: 1, action: 'done', ts: 'T1', state: 'waiting' },
        { routeId: 1, propertyId: 1, action: 'gap_no', ts: 'T2', state: 'waiting' },
        { routeId: 1, propertyId: 2, action: 'gap_yes', ts: 'T3', state: 'waiting' },   // not done: ignored
        { routeId: 1, propertyId: 3, action: 'undo', ts: 'T4', state: 'waiting' } ];   // undo drops the answer
      const v = Q.applyQueued(route, items);
      out(v.stops.map((s) => [s.property_id, s.status, s.gap]));
    """)
    assert sorted(got) == [[1, "done", False], [2, "pending", None], [3, "pending", None]]


def test_answer_texts_do_not_address_one_gender():
    text = (FRONT / "surveyor.js").read_text(encoding="utf-8")
    assert not re.search(r"(?<![א-ת])ת[א-ת]{1,7}י(?![א-ת])", text)


def test_old_amount_does_not_come_back_after_undo_and_a_new_yes():
    """Found in Orly's review of #35: done, yes, the manager enters 1800, undo, done again, yes -> the old 1800
    came back and counted. The amount belongs to the "yes" it was entered for."""
    mgr, s, rid, route, stops = _setup("gap10")
    pid = stops[0]
    _mark(s, route, pid, "done")
    _gap(s, route, pid, True)
    assert mgr.put(f"/api/routes/{route}/stops/{pid}/debt", json={"amount": 1800}).status_code == 200
    _gap(s, route, pid, True)                                  # the same "yes" sent again keeps the amount
    _, r = _report(mgr, rid)
    assert r["debt_total"] == 1800

    _mark(s, route, pid, "undo")
    _mark(s, route, pid, "done")
    _gap(s, route, pid, True)
    rep, r = _report(mgr, rid)
    stop = next(x for x in r["stops"] if x["property_id"] == pid)
    assert stop["gap"] is True and stop["debt_amount"] is None
    assert r["debt_total"] == 0 and r["debt_missing"] == 1 and rep["metrics"]["debt_total"] == 0

    rows = list(csv.reader(io.StringIO(mgr.get(f"/api/rounds/{rid}/report.csv").content.decode("utf-8-sig"))))
    done_rows = [row for row in rows[1:] if row[7] == "בוצע"]
    assert [row[-2:] for row in done_rows] == [["כן", ""]]
    mrows = list(csv.reader(io.StringIO(mgr.get(f"/api/rounds/{rid}/metrics.csv").content.decode("utf-8-sig"))))
    header = mrows[0]
    debt_col = header.index("חובות חדשים (₪)")
    assert float(mrows[1][debt_col]) == 0 and float(mrows[-1][debt_col]) == 0


def test_work_days_are_counted_in_israel_time():
    """Stored times are UTC (app/clock.py). 22:30 UTC on Dec 1 is 00:30 on Dec 2 in Israel: the same working day
    as a visit on Dec 2 at 08:00 UTC."""
    def done(ts):
        return {"status": "done", "gap_found": None, "gap_at": None, "marked_at": None, "debt_amount": None,
                "updated_at": ts}
    r = route_metrics([done("2026-12-01T22:30:00"), done("2026-12-02T08:00:00")], actual_visits=None)
    assert r["work_days"] == 1 and r["done_per_day"] == 2


def test_csv_text_that_looks_like_a_formula_stays_text():
    from app.api.manager import _csv_row
    assert _csv_row(["=1+1", "+972", "-5", "@SUM(A1)", " =1+1", "\t=1+1"]) == \
        ["'=1+1", "'+972", "'-5", "'@SUM(A1)", "' =1+1", "'\t=1+1"]
    assert _csv_row(["עזה 5", "", 3, -2.5, None, "50%"]) == ["עזה 5", "", 3, -2.5, None, "50%"]

    mgr = as_manager(TestClient(app))
    data = "כתובת,שכונה,lat,lon,חוב\nעזה 1,=1+1,31.77,35.21,100\n".encode("utf-8")
    rid = mgr.post("/api/rounds", data={"name": "נוסחה"}, files={"file": ("f.csv", data)}).json()["id"]
    assert mgr.put(f"/api/rounds/{rid}/assignments", json={"=1+1": 1}).status_code == 200
    assert mgr.post(f"/api/rounds/{rid}/approve").status_code == 200
    route = next(r["id"] for r in mgr.get("/api/surveyor/1/routes").json()["routes"] if r["neighborhood"] == "=1+1")
    assert mgr.post(f"/api/routes/{route}/open", json={}).status_code == 200
    for name in ("report.csv", "metrics.csv"):
        rows = list(csv.reader(io.StringIO(mgr.get(f"/api/rounds/{rid}/{name}").content.decode("utf-8-sig"))))
        assert rows[1][0] == "'=1+1"
