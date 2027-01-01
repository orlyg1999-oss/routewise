"""Assessment-manager endpoints: upload, weights, scoring, ranking, assignment, approval, report."""
import csv
import io
from datetime import datetime

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from .. import geocode as geo
from ..auth import end_surveyor_sessions, require_manager
from ..clock import israel_text, now, utc_now
from ..db import get_conn, jdumps, jloads
from ..ingest import MAX_UPLOAD_MB, check_limits, read_table, upload_limits, validate
from ..metrics import gap_answer, round_metrics, route_metrics
from ..scoring import default_criteria, score_properties

router = APIRouter(prefix="/api", dependencies=[Depends(require_manager)])

REASONS = {"locked": "נעול", "no_answer": "אין מענה", "refused": "סירוב", "other": "אחר"}


def _round(conn, rid: int):
    r = conn.execute("SELECT * FROM rounds WHERE id = ?", (rid,)).fetchone()
    if not r:
        raise HTTPException(404, "סבב לא נמצא")
    return r


def _active_round(conn, rid: int):
    """The round, if it may still be changed: an archived round is read-only."""
    r = _round(conn, rid)
    if r["archived_at"]:
        raise HTTPException(409, "הסבב נמצא בארכיון. כדי לשנות אותו צריך קודם להחזיר אותו מהארכיון")
    return r


# ---------- field surveyors: the manager adds, renames, deactivates and deletes them ----------
def _surveyor_rows(conn, sid: int | None = None) -> list[dict]:
    rows = conn.execute(f"""SELECT s.id, s.name, s.active,
                                   (SELECT u.username FROM users u WHERE u.surveyor_id = s.id) AS username,
                                   (SELECT COUNT(*) FROM routes rt WHERE rt.surveyor_id = s.id) AS routes,
                                   (SELECT COUNT(*) FROM assignments a WHERE a.surveyor_id = s.id) AS assignments
                            FROM surveyors s {"WHERE s.id = ?" if sid is not None else ""} ORDER BY s.id""",
                        (sid,) if sid is not None else ()).fetchall()
    return [{"id": r["id"], "name": r["name"], "active": bool(r["active"]), "username": r["username"],
             # a surveyor who was ever assigned or has a login keeps their history: deactivate instead of deleting
             "in_use": bool(r["username"] or r["routes"] or r["assignments"])} for r in rows]


def _surveyor_name(conn, name: str, sid: int | None = None) -> str:
    name = " ".join(name.split())
    if not name:
        raise HTTPException(400, "יש למלא את שם הסוקר")
    if len(name) > 80:
        raise HTTPException(400, "השם ארוך מדי")
    for r in conn.execute("SELECT id, name FROM surveyors").fetchall():
        if r["id"] != sid and r["name"].casefold() == name.casefold():
            raise HTTPException(409, f"כבר יש סוקר בשם \"{name}\"")
    return name


def _surveyor(conn, sid: int) -> dict:
    rows = _surveyor_rows(conn, sid)
    if not rows:
        raise HTTPException(404, "הסוקר לא נמצא")
    return rows[0]


@router.get("/surveyors")
def surveyors():
    with get_conn() as conn:
        return _surveyor_rows(conn)


class SurveyorIn(BaseModel):
    name: str


class SurveyorPatch(BaseModel):
    name: str | None = None
    active: bool | None = None


@router.post("/surveyors")
def create_surveyor(body: SurveyorIn):
    with get_conn() as conn:
        cur = conn.execute("INSERT INTO surveyors(name, active) VALUES (?, 1)", (_surveyor_name(conn, body.name),))
        return _surveyor(conn, cur.lastrowid)


@router.patch("/surveyors/{sid}")
def update_surveyor(sid: int, body: SurveyorPatch):
    """Rename, deactivate or reactivate. Past rounds and reports show the current name."""
    with get_conn() as conn:
        _surveyor(conn, sid)
        if body.name is not None:
            conn.execute("UPDATE surveyors SET name = ? WHERE id = ?", (_surveyor_name(conn, body.name, sid), sid))
        if body.active is not None:
            conn.execute("UPDATE surveyors SET active = ? WHERE id = ?", (1 if body.active else 0, sid))
            if not body.active:
                end_surveyor_sessions(conn, sid)  # out at once; the login works again after reactivation
        return _surveyor(conn, sid)


@router.delete("/surveyors/{sid}")
def delete_surveyor(sid: int):
    """Only a surveyor who was never used (no login, assignment or route); otherwise deactivate."""
    with get_conn() as conn:
        s = _surveyor(conn, sid)
        if s["in_use"]:
            raise HTTPException(409, f"ל\"{s['name']}\" יש היסטוריה במערכת (משתמש, שיבוץ או מסלולים), "
                                     "ולכן אי אפשר למחוק. אפשר להשבית במקום זה")
        conn.execute("DELETE FROM surveyors WHERE id = ?", (sid,))
    return {"ok": True, "id": sid, "name": s["name"]}


@router.get("/rounds")
def list_rounds():
    with get_conn() as conn:
        rows = conn.execute("""SELECT r.id, r.name, r.created_at, r.status, r.archived_at, COUNT(p.id) AS properties
                               FROM rounds r LEFT JOIN properties p ON p.round_id = r.id
                               GROUP BY r.id, r.name, r.created_at, r.status, r.archived_at
                               ORDER BY r.id DESC""").fetchall()
        return [dict(r) for r in rows]


@router.get("/upload-limits")
def get_upload_limits():
    return upload_limits()


@router.post("/rounds")
def create_round(name: str = Form(...), file: UploadFile = File(...)):
    # A plain `def`, so it runs in a worker thread: geocoding can take minutes and must not hold up other requests.
    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    content = file.file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(413, f"הקובץ גדול מדי. הגודל המקסימלי הוא {MAX_UPLOAD_MB}MB. "
                                 "כדאי לפצל אותו לכמה סבבים, למשל לפי שכונה")
    try:
        headers, data = read_table(file.filename or "", content)
        check_limits(headers, data)
        report = validate(headers, data, geocode=geo.geocode)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not report["properties"]:
        raise HTTPException(400, "אין בקובץ אף שורה תקינה")
    criteria = default_criteria(report["criteria"])
    with get_conn() as conn:
        cur = conn.execute("INSERT INTO rounds(name, created_at, criteria_json, validation_json) VALUES (?,?,?,?)",
                           (name.strip() or file.filename, now(), jdumps(criteria),
                            jdumps({"issues": report["issues"], "summary": report["summary"],
                                    "info_columns": report["info_columns"], "filename": file.filename})))
        rid = cur.lastrowid
        conn.executemany(
            "INSERT INTO properties(round_id, ext_id, address, neighborhood, lat, lon, data_json) VALUES (?,?,?,?,?,?,?)",
            [(rid, p["ext_id"], p["address"], p["neighborhood"], p["lat"], p["lon"],
              jdumps({"values": p["values"], "info": p["info"]})) for p in report["properties"]])
        _score(conn, rid, criteria)
    return get_round(rid)


@router.get("/rounds/{rid}")
def get_round(rid: int):
    with get_conn() as conn:
        r = _round(conn, rid)
        hoods = conn.execute("""SELECT neighborhood, COUNT(*) AS n, SUM(score) AS total, AVG(lat) AS lat, AVG(lon) AS lon
                                FROM properties WHERE round_id = ? GROUP BY neighborhood
                                ORDER BY SUM(score) DESC""", (rid,)).fetchall()
        assigns = {a["neighborhood"]: a["surveyor_id"] for a in
                   conn.execute("SELECT * FROM assignments WHERE round_id = ?", (rid,))}
        return {
            "id": r["id"], "name": r["name"], "created_at": r["created_at"], "status": r["status"],
            "archived_at": r["archived_at"],
            "criteria": jloads(r["criteria_json"], []),
            "validation": jloads(r["validation_json"], {}),
            "neighborhoods": [{**dict(h), "surveyor_id": assigns.get(h["neighborhood"])} for h in hoods],
        }


class Criterion(BaseModel):
    name: str
    role: str  # prob | amount | ignore
    weight: float = 1.0
    invert: bool = False


def _score(conn, rid: int, criteria: list[dict]):
    rows = conn.execute("SELECT id, data_json FROM properties WHERE round_id = ?", (rid,)).fetchall()
    props = [{"id": r["id"], "values": jloads(r["data_json"])["values"]} for r in rows]
    results = score_properties(props, criteria)
    conn.executemany("UPDATE properties SET score=?, prob=?, amount=?, breakdown_json=?, rank=? WHERE id=?",
                     [(x["score"], x["prob"], x["amount"], jdumps(x["breakdown"]), x["rank"], x["id"]) for x in results])
    conn.execute("UPDATE rounds SET criteria_json = ?, status = 'scored' WHERE id = ?", (jdumps(criteria), rid))


@router.put("/rounds/{rid}/criteria")
def set_criteria(rid: int, criteria: list[Criterion]):
    for c in criteria:
        if c.role not in ("prob", "amount", "ignore") or c.weight < 0:
            raise HTTPException(400, f"הגדרה לא תקינה לקריטריון {c.name}")
    if not any(c.role == "amount" and c.weight > 0 for c in criteria):
        raise HTTPException(400, "צריך לפחות קריטריון אחד מסוג 'סכום' (₪) – אחרת הציון תמיד 0")
    with get_conn() as conn:
        if _active_round(conn, rid)["status"] == "approved":
            raise HTTPException(409, "הסבב כבר אושר ונשלח לסוקרים – אי אפשר לשנות משקלים")
        _score(conn, rid, [c.model_dump() for c in criteria])
    return get_round(rid)


@router.get("/rounds/{rid}/ranking")
def ranking(rid: int, neighborhood: str | None = None):
    with get_conn() as conn:
        _round(conn, rid)
        q = "SELECT * FROM properties WHERE round_id = ?"
        args: list = [rid]
        if neighborhood:
            q += " AND neighborhood = ?"
            args.append(neighborhood)
        rows = conn.execute(q + " ORDER BY rank", args).fetchall()
        out = []
        for r in rows:
            d = jloads(r["data_json"])
            out.append({"id": r["id"], "ext_id": r["ext_id"], "address": r["address"],
                        "neighborhood": r["neighborhood"], "lat": r["lat"], "lon": r["lon"],
                        "rank": r["rank"], "score": r["score"], "prob": r["prob"], "amount": r["amount"],
                        "breakdown": jloads(r["breakdown_json"], []), "info": d.get("info", {})})
        return out


@router.put("/rounds/{rid}/assignments")
def set_assignments(rid: int, assignments: dict[str, int | None]):
    with get_conn() as conn:
        if _active_round(conn, rid)["status"] == "approved":
            raise HTTPException(409, "הסבב כבר אושר – אי אפשר לשנות שיבוץ")
        known = {s["id"]: s for s in conn.execute("SELECT id, name, active FROM surveyors")}
        if any(s and s not in known for s in assignments.values()):
            raise HTTPException(400, "הסוקר לא נמצא")
        # an inactive surveyor can't get a new neighborhood, but an existing assignment may stay
        current = {a["neighborhood"]: a["surveyor_id"] for a in
                   conn.execute("SELECT neighborhood, surveyor_id FROM assignments WHERE round_id = ?", (rid,))}
        for hood, s in assignments.items():
            if s and not known[s]["active"] and current.get(hood) != s:
                raise HTTPException(400, f"הסוקר \"{known[s]['name']}\" מושבת, ואי אפשר לשבץ אותו")
        conn.execute("DELETE FROM assignments WHERE round_id = ?", (rid,))
        conn.executemany("INSERT INTO assignments(round_id, neighborhood, surveyor_id) VALUES (?,?,?)",
                         [(rid, h, s) for h, s in assignments.items() if s])
    return get_round(rid)


@router.post("/rounds/{rid}/approve")
def approve(rid: int):
    with get_conn() as conn:
        r = _active_round(conn, rid)
        if r["status"] == "approved":
            raise HTTPException(409, "הסבב כבר אושר")
        assigns = conn.execute("SELECT * FROM assignments WHERE round_id = ? AND surveyor_id IS NOT NULL",
                               (rid,)).fetchall()
        if not assigns:
            raise HTTPException(400, "צריך לשבץ סוקר לפחות לשכונה אחת לפני האישור")
        for a in assigns:
            # the route itself is built when the surveyor opens it, from where they stand
            conn.execute("INSERT INTO routes(round_id, surveyor_id, neighborhood) VALUES (?,?,?)",
                         (rid, a["surveyor_id"], a["neighborhood"]))
        conn.execute("UPDATE rounds SET status = 'approved', approved_at = ? WHERE id = ?", (now(), rid))
    return get_round(rid)


# ---------- round management: archive, delete, duplicate ----------
class ArchiveIn(BaseModel):
    archived: bool


@router.post("/rounds/{rid}/archive")
def archive_round(rid: int, body: ArchiveIn):
    """Move a round to the archive (read-only, hidden from surveyors) or bring it back."""
    with get_conn() as conn:
        _round(conn, rid)
        conn.execute("UPDATE rounds SET archived_at = ? WHERE id = ?", (now() if body.archived else None, rid))
    return get_round(rid)


@router.delete("/rounds/{rid}")
def delete_round(rid: int):
    """Delete a round with everything that belongs to it, permanently.

    An approved round holds the surveyors' field work, so it must be archived first:
    deleting it takes two separate steps and can't happen by one wrong click.
    """
    with get_conn() as conn:
        r = _round(conn, rid)
        if r["status"] == "approved" and not r["archived_at"]:
            raise HTTPException(409, "הסבב אושר ונשלח לסוקרים. כדי למחוק אותו צריך קודם להעביר אותו לארכיון")
        # properties, assignments, routes, stops and visit events follow by ON DELETE CASCADE (migration 0002)
        conn.execute("DELETE FROM rounds WHERE id = ?", (rid,))
    return {"ok": True, "id": rid, "name": r["name"]}


class DuplicateIn(BaseModel):
    name: str | None = None


@router.post("/rounds/{rid}/duplicate")
def duplicate_round(rid: int, body: DuplicateIn):
    """A new, unapproved round with the same properties, weights and assignments. No routes or visits.

    Assignments of a surveyor who is inactive now are left out: the copy must not send a route to them.
    """
    with get_conn() as conn:
        r = _round(conn, rid)
        name = (body.name or "").strip() or f"{r['name']} (עותק)"
        cur = conn.execute("INSERT INTO rounds(name, created_at, criteria_json, validation_json) VALUES (?,?,?,?)",
                           (name, now(), r["criteria_json"], r["validation_json"]))
        new_id = cur.lastrowid
        props = conn.execute("SELECT ext_id, address, neighborhood, lat, lon, data_json FROM properties "
                             "WHERE round_id = ? ORDER BY id", (rid,)).fetchall()
        conn.executemany(
            "INSERT INTO properties(round_id, ext_id, address, neighborhood, lat, lon, data_json) VALUES (?,?,?,?,?,?,?)",
            [(new_id, p["ext_id"], p["address"], p["neighborhood"], p["lat"], p["lon"], p["data_json"]) for p in props])
        # only active surveyors: an inactive one can't get a new neighborhood (set_assignments refuses it too)
        assigns = conn.execute("""SELECT a.neighborhood, a.surveyor_id FROM assignments a
                                  JOIN surveyors s ON s.id = a.surveyor_id
                                  WHERE a.round_id = ? AND s.active = 1""", (rid,)).fetchall()
        conn.executemany("INSERT INTO assignments(round_id, neighborhood, surveyor_id) VALUES (?,?,?)",
                         [(new_id, a["neighborhood"], a["surveyor_id"]) for a in assigns])
        _score(conn, new_id, jloads(r["criteria_json"], []))
    return get_round(new_id)


def _report(conn, rid: int) -> dict:
    _round(conn, rid)
    routes = conn.execute("""SELECT rt.*, s.name AS surveyor FROM routes rt JOIN surveyors s ON s.id = rt.surveyor_id
                             WHERE rt.round_id = ? ORDER BY rt.neighborhood""", (rid,)).fetchall()
    out = []
    for rt in routes:
        stops = conn.execute("""SELECT st.*, p.address, p.ext_id, p.score, p.rank FROM route_stops st
                                JOIN properties p ON p.id = st.property_id
                                WHERE st.route_id = ? ORDER BY st.planned_seq""", (rt["id"],)).fetchall()
        stops = [dict(s) | {"reason_label": REASONS.get(s["reason"], s["reason"])} for s in stops]
        for s in stops:
            s["gap"] = gap_answer(s)  # True / False / None, for the current "done" only
            if s["gap"] is not True:
                s["debt_amount"] = None  # an amount left from an answer that no longer counts is not shown
        done = [s for s in stops if s["status"] == "done"]
        times = sorted(s["updated_at"] for s in stops if s["status"] != "pending" and s["updated_at"])
        days = {israel_text(t)[:10] for t in times}  # the surveyor's calendar day, not the UTC one
        out.append({
            "route_id": rt["id"], "neighborhood": rt["neighborhood"], "surveyor": rt["surveyor"],
            "opened": rt["built_at"] is not None, "built_at": rt["built_at"],
            "done": len(done), "not_done": sum(1 for s in stops if s["status"] == "not_done"),
            "pending": sum(1 for s in stops if s["status"] == "pending"), "total": len(stops),
            "visited_value": round(sum(s["score"] or 0 for s in done), 2),
            "visits_per_day": round(len(done) / len(days), 1) if days else 0,
            "first_mark": times[0] if times else None, "last_mark": times[-1] if times else None,
            **route_metrics(stops, rt["actual_visits"]),
            "stops": stops,
        })
    return {"round_id": rid, "routes": out, "metrics": round_metrics(out)}


# ---------- success metrics: what the manager enters from the paper forms ----------
MAX_DEBT = 10_000_000
MAX_ACTUAL_VISITS = 1000


def _route_for_manager(conn, route_id: int):
    rt = conn.execute("SELECT * FROM routes WHERE id = ?", (route_id,)).fetchone()
    if not rt:
        raise HTTPException(404, "מסלול לא נמצא")
    _active_round(conn, rt["round_id"])
    return rt


class DebtIn(BaseModel):
    amount: float | None  # None clears it


@router.put("/routes/{route_id}/stops/{pid}/debt")
def set_debt(route_id: int, pid: int, body: DebtIn):
    """The debt amount of a property where the surveyor found a gap, from the paper form (₪ per year)."""
    with get_conn() as conn:
        _route_for_manager(conn, route_id)
        st = conn.execute("SELECT * FROM route_stops WHERE route_id = ? AND property_id = ?", (route_id, pid)).fetchone()
        if not st:
            raise HTTPException(404, "הנכס לא נמצא במסלול")
        if body.amount is not None:
            if gap_answer(st) is not True:
                raise HTTPException(400, "אפשר להזין סכום חוב רק לנכס שבוצע ונמצא בו פער")
            if not 0 <= body.amount <= MAX_DEBT:
                raise HTTPException(400, f"סכום החוב צריך להיות בין 0 ל-{MAX_DEBT:,} ₪")
        conn.execute("UPDATE route_stops SET debt_amount = ? WHERE route_id = ? AND property_id = ?",
                     (None if body.amount is None else round(body.amount, 2), route_id, pid))
    return {"ok": True, "amount": body.amount}


class ActualVisitsIn(BaseModel):
    count: int | None  # None clears it


@router.put("/routes/{route_id}/actual-visits")
def set_actual_visits(route_id: int, body: ActualVisitsIn):
    """How many visits were really made on the route, counted from the paper forms (for adoption)."""
    with get_conn() as conn:
        _route_for_manager(conn, route_id)
        if body.count is not None and not 0 <= body.count <= MAX_ACTUAL_VISITS:
            raise HTTPException(400, f"מספר הביקורים צריך להיות בין 0 ל-{MAX_ACTUAL_VISITS}")
        conn.execute("UPDATE routes SET actual_visits = ? WHERE id = ?", (body.count, route_id))
    return {"ok": True, "count": body.count}


# An open route with no mark for this long is flagged on the dashboard. The planned pace is 7 visits in an
# assumed 8-hour day, a mark every ~69 minutes, so a shorter limit would flag surveyors who are on pace.
IDLE_MINUTES = 90
ACTIONS = {"done": "בוצע", "not_done": "לא בוצע", "skip": "דילוג", "undo": "ביטול סימון", "reroute": "בנייה מחדש"}


def _minutes_since(ts: str | None, now_dt: datetime) -> int | None:
    return int((now_dt - datetime.fromisoformat(ts)).total_seconds() // 60) if ts else None


@router.get("/rounds/{rid}/live")
def live(rid: int):
    """Live status for the manager's dashboard: per route progress, every stop's status, recent activity.

    The surveyor's own location is not tracked; "where they are" is shown as the last property they marked.
    """
    now_dt = utc_now()
    with get_conn() as conn:
        _round(conn, rid)
        routes = conn.execute("""SELECT rt.id, rt.neighborhood, rt.built_at, s.name AS surveyor
                                 FROM routes rt JOIN surveyors s ON s.id = rt.surveyor_id
                                 WHERE rt.round_id = ? ORDER BY rt.neighborhood""", (rid,)).fetchall()
        stops = conn.execute("""SELECT st.route_id, st.property_id, st.seq, st.status, st.reason, st.updated_at,
                                       p.address, p.lat, p.lon, p.score
                                FROM route_stops st JOIN properties p ON p.id = st.property_id
                                JOIN routes rt ON rt.id = st.route_id
                                WHERE rt.round_id = ? ORDER BY st.route_id, st.seq""", (rid,)).fetchall()
        events = conn.execute("""SELECT ev.route_id, ev.property_id, ev.action, ev.reason, ev.ts,
                                        p.address, rt.neighborhood, s.name AS surveyor
                                 FROM visit_events ev JOIN routes rt ON rt.id = ev.route_id
                                 JOIN surveyors s ON s.id = rt.surveyor_id
                                 JOIN properties p ON p.id = ev.property_id
                                 WHERE rt.round_id = ? ORDER BY ev.id DESC LIMIT 30""", (rid,)).fetchall()

    by_route: dict[int, list] = {}
    for s in stops:
        by_route.setdefault(s["route_id"], []).append(dict(s))
    last_event = {}
    for e in events:  # newest first
        last_event.setdefault(e["route_id"], e)

    out_routes, out_stops = [], []
    for rt in routes:
        rs = by_route.get(rt["id"], [])
        pending = [s for s in rs if s["status"] == "pending"]
        done = [s for s in rs if s["status"] == "done"]
        nxt = pending[0] if pending else None
        ev = last_event.get(rt["id"])
        idle_for = _minutes_since(ev["ts"] if ev else rt["built_at"], now_dt)
        if rt["built_at"] is None:
            status = "not_opened"
        elif not pending:
            status = "finished"
        elif idle_for is not None and idle_for >= IDLE_MINUTES:
            status = "idle"
        else:
            status = "active"
        out_routes.append({
            "route_id": rt["id"], "neighborhood": rt["neighborhood"], "surveyor": rt["surveyor"], "status": status,
            "done": len(done), "not_done": sum(1 for s in rs if s["status"] == "not_done"),
            "pending": len(pending), "total": len(rs),
            "visited_value": round(sum(s["score"] or 0 for s in done), 2),
            "next": {"address": nxt["address"], "lat": nxt["lat"], "lon": nxt["lon"]} if nxt else None,
            "last_event": {"action": ev["action"], "action_label": ACTIONS.get(ev["action"], ev["action"]),
                           "address": ev["address"], "ts": ev["ts"]} if ev else None,
            "minutes_since_activity": idle_for,
        })
        for s in rs:
            out_stops.append({"route_id": rt["id"], "property_id": s["property_id"], "address": s["address"],
                              "lat": s["lat"], "lon": s["lon"], "status": s["status"],
                              "reason_label": REASONS.get(s["reason"]), "updated_at": s["updated_at"],
                              "is_next": nxt is not None and s["property_id"] == nxt["property_id"]})

    totals = {k: sum(r[k] for r in out_routes) for k in ("done", "not_done", "pending", "total")}
    totals["visited_value"] = round(sum(r["visited_value"] for r in out_routes), 2)
    totals["active_routes"] = sum(1 for r in out_routes if r["status"] == "active")
    return {
        "round_id": rid, "as_of": now_dt.isoformat(timespec="seconds"), "idle_minutes": IDLE_MINUTES,
        "totals": totals, "routes": out_routes, "stops": out_stops,
        "events": [{"route_id": e["route_id"], "surveyor": e["surveyor"], "neighborhood": e["neighborhood"],
                    "address": e["address"], "action": e["action"],
                    "action_label": ACTIONS.get(e["action"], e["action"]),
                    "reason_label": REASONS.get(e["reason"]), "ts": e["ts"]} for e in events],
    }


@router.get("/rounds/{rid}/report")
def report(rid: int):
    with get_conn() as conn:
        return _report(conn, rid)


@router.get("/rounds/{rid}/report.csv")
def report_csv(rid: int):
    with get_conn() as conn:
        rep = _report(conn, rid)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["שכונה", "סוקר", "סדר מתוכנן", "מזהה נכס", "כתובת", "דירוג", "ציון (₪ צפוי)",
                "סטטוס", "סיבה", "דילוגים", "זמן סימון", "נמצא פער", "סכום חוב (₪)"])
    status = {"done": "בוצע", "not_done": "לא בוצע", "pending": "ממתין"}
    for rt in rep["routes"]:
        for s in rt["stops"]:
            w.writerow(_csv_row([rt["neighborhood"], rt["surveyor"], s["planned_seq"], s["ext_id"], s["address"], s["rank"],
                        s["score"], status.get(s["status"], s["status"]), s["reason_label"] or "", s["skips"],
                        israel_text(s["updated_at"]) if s["status"] != "pending" else "",
                        _gap_label(s), "" if s["debt_amount"] is None else s["debt_amount"]]))
    return _csv_response(buf, f"routewise-report-{rid}.csv")


def _csv_row(values: list) -> list:
    """Uploaded text such as an address may start with = + - @, which Excel would run as a formula.
    A leading apostrophe makes it plain text. Numbers are left as they are."""
    return ["'" + v if isinstance(v, str) and v.lstrip()[:1] in ("=", "+", "-", "@") else v for v in values]


def _gap_label(s: dict) -> str:
    if s["status"] != "done":
        return ""
    return {True: "כן", False: "לא", None: "לא נענה"}[s["gap"]]


def _csv_response(buf: io.StringIO, filename: str) -> StreamingResponse:
    data = "﻿" + buf.getvalue()  # BOM so Excel shows Hebrew correctly
    return StreamingResponse(iter([data.encode("utf-8")]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": f"attachment; filename={filename}"})


@router.get("/rounds/{rid}/metrics.csv")
def metrics_csv(rid: int):
    """The success metrics: one row per route and a total row."""
    with get_conn() as conn:
        rep = _report(conn, rid)
    pct = lambda v: "" if v is None else f"{round(v * 100)}%"  # noqa: E731
    num = lambda v: "" if v is None else v  # noqa: E731
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["שכונה", "סוקר", "ימי עבודה", "ביקורים שסומנו", "ביקורים ליום", "נמצא פער", "לא נמצא פער",
                "לא נענה", "חובות חדשים (₪)", "חוב ליום עבודה (₪)", "ממתינים לסכום", "ביקורים בפועל (טפסים)",
                "שיעור אימוץ"])
    for r in rep["routes"]:
        w.writerow(_csv_row([r["neighborhood"], r["surveyor"], r["work_days"], r["done"], num(r["done_per_day"]),
                    r["gaps_yes"], r["gaps_no"], r["gaps_unanswered"], r["debt_total"], num(r["debt_per_day"]),
                    r["debt_missing"], num(r["actual_visits"]), pct(r["adoption"])]))
    m = rep["metrics"]
    w.writerow(["סה\"כ", "", m["surveyor_days"], sum(r["done"] for r in rep["routes"]), num(m["visits_per_surveyor_day"]),
                m["gaps_yes"], m["gaps_no"], m["gaps_unanswered"], m["debt_total"], num(m["debt_per_surveyor_day"]),
                m["debt_missing"], sum(r["actual_visits"] or 0 for r in rep["routes"]) or "", pct(m["adoption"])])
    return _csv_response(buf, f"routewise-metrics-{rid}.csv")
