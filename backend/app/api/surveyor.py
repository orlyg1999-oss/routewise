"""Field-surveyor endpoints: get today's route, mark done / not done / skip."""
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from ..auth import check_surveyor, current_user
from ..db import get_conn, jloads
from ..metrics import gap_answer
from ..routing import build_route, haversine_m, route_stats

router = APIRouter(prefix="/api")

MAX_GPS_DISTANCE_M = 5000  # farther than this from the neighborhood -> start from its center
CLIENT_MARK_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")  # a UUID fits
CLOCK_SKEW = timedelta(minutes=5)  # a phone clock may run this far ahead of the server
MAX_MARK_AGE = timedelta(days=7)   # a mark older than this was not made on this round's route


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@router.get("/surveyor/{sid}/routes")
def my_routes(sid: int, user: dict = Depends(current_user)):
    check_surveyor(user, sid)
    with get_conn() as conn:
        s = conn.execute("SELECT * FROM surveyors WHERE id = ?", (sid,)).fetchone()
        if not s:
            raise HTTPException(404, "סוקר לא נמצא")
        rows = conn.execute("""SELECT rt.id, rt.neighborhood, rt.built_at, r.name AS round_name, r.id AS round_id,
                                      (SELECT COUNT(*) FROM route_stops st WHERE st.route_id = rt.id AND st.status = 'pending') AS pending
                               FROM routes rt JOIN rounds r ON r.id = rt.round_id
                               WHERE rt.surveyor_id = ? AND r.archived_at IS NULL
                               ORDER BY rt.id DESC""", (sid,)).fetchall()
        return {"surveyor": dict(s), "routes": [dict(r) for r in rows]}


class OpenRequest(BaseModel):
    lat: float | None = None
    lon: float | None = None


def _get_route(conn, rid: int, user: dict):
    rt = conn.execute("SELECT rt.*, r.archived_at FROM routes rt JOIN rounds r ON r.id = rt.round_id "
                      "WHERE rt.id = ?", (rid,)).fetchone()
    if not rt:
        raise HTTPException(404, "מסלול לא נמצא")
    check_surveyor(user, rt["surveyor_id"])
    if rt["archived_at"]:
        raise HTTPException(409, "הסבב של המסלול הזה הועבר לארכיון")
    return rt


@router.post("/routes/{rid}/open")
def open_route(rid: int, req: OpenRequest, user: dict = Depends(current_user)):
    """Build the route on first open, starting from where the surveyor is."""
    with get_conn() as conn:
        rt = _get_route(conn, rid, user)
        if rt["built_at"] is None:
            props = conn.execute("SELECT id, lat, lon, score FROM properties WHERE round_id = ? AND neighborhood = ?",
                                 (rt["round_id"], rt["neighborhood"])).fetchall()
            points = [(p["lat"], p["lon"]) for p in props]
            center = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
            start, source = center, "centroid"
            if req.lat is not None and req.lon is not None and \
                    haversine_m((req.lat, req.lon), center) <= MAX_GPS_DISTANCE_M:
                start, source = (req.lat, req.lon), "gps"
            order = build_route(start, points, [p["score"] or 0.0 for p in props])
            conn.executemany("INSERT INTO route_stops(route_id, property_id, seq, planned_seq) VALUES (?,?,?,?)",
                             [(rid, props[i]["id"], n, n) for n, i in enumerate(order, start=1)])
            conn.execute("UPDATE routes SET start_lat=?, start_lon=?, start_source=?, built_at=? WHERE id=?",
                         (start[0], start[1], source, now(), rid))
    return get_route(rid, user)


@router.post("/routes/{rid}/reroute")
def reroute(rid: int, pos: OpenRequest, user: dict = Depends(current_user)):
    """Re-order the remaining stops from where the surveyor stands now.

    Stops the surveyor skipped stay at the end, in their current order: a skip means
    "come back later", so being close to one should not pull it to the front.
    Closed stops keep their place, and `planned_seq` (used by the report) is unchanged.
    """
    if pos.lat is None or pos.lon is None:
        raise HTTPException(400, "המיקום שלך לא זמין. צריך לאפשר גישה למיקום כדי לבנות מסלול מחדש")
    here = (pos.lat, pos.lon)
    with get_conn() as conn:
        rt = _get_route(conn, rid, user)
        if rt["built_at"] is None:
            raise HTTPException(400, "המסלול עדיין לא נפתח")
        stops = conn.execute("""SELECT st.property_id, st.seq, st.skips, p.lat, p.lon, p.score
                                FROM route_stops st JOIN properties p ON p.id = st.property_id
                                WHERE st.route_id = ? AND st.status = 'pending' ORDER BY st.seq""", (rid,)).fetchall()
        if not stops:
            raise HTTPException(400, "אין נכסים שנותרו במסלול")
        all_pts = conn.execute("""SELECT p.lat, p.lon FROM route_stops st JOIN properties p ON p.id = st.property_id
                                  WHERE st.route_id = ?""", (rid,)).fetchall()
        center = (sum(p["lat"] for p in all_pts) / len(all_pts), sum(p["lon"] for p in all_pts) / len(all_pts))
        if haversine_m(here, center) > MAX_GPS_DISTANCE_M:
            raise HTTPException(400, "המיקום שלך רחוק מהשכונה (יותר מ-5 ק\"מ), ולכן המסלול לא נבנה מחדש")

        fresh = [s for s in stops if not s["skips"]]
        skipped = [s for s in stops if s["skips"]]
        order = build_route(here, [(s["lat"], s["lon"]) for s in fresh], [s["score"] or 0.0 for s in fresh])
        new_order = [fresh[i] for i in order] + skipped
        base = conn.execute("SELECT MAX(seq) FROM route_stops WHERE route_id = ?", (rid,)).fetchone()[0]
        ts = now()
        conn.executemany("UPDATE route_stops SET seq = ? WHERE route_id = ? AND property_id = ?",
                         [(base + n, rid, s["property_id"]) for n, s in enumerate(new_order, start=1)])
        conn.execute("UPDATE routes SET start_lat = ?, start_lon = ?, start_source = 'reroute' WHERE id = ?",
                     (pos.lat, pos.lon, rid))
        # logged against the new first stop, so the activity feed can say where the surveyor is heading
        conn.execute("INSERT INTO visit_events(route_id, property_id, action, reason, ts) VALUES (?,?,?,?,?)",
                     (rid, new_order[0]["property_id"], "reroute", None, ts))
    return get_route(rid, user)


@router.get("/routes/{rid}")
def get_route(rid: int, user: dict = Depends(current_user)):
    with get_conn() as conn:
        rt = _get_route(conn, rid, user)
        stops = conn.execute("""SELECT st.*, p.address, p.ext_id, p.lat, p.lon, p.score, p.rank, p.data_json
                                FROM route_stops st JOIN properties p ON p.id = st.property_id
                                WHERE st.route_id = ? ORDER BY st.seq""", (rid,)).fetchall()
        out = []
        for s in stops:
            d = dict(s)
            d["info"] = jloads(d.pop("data_json")).get("info", {})
            d["gap"] = gap_answer(d)  # "was a gap found?" for the current "done": True / False / None
            for k in ("gap_found", "gap_at", "debt_amount"):
                d.pop(k, None)        # the amount is the manager's, from the paper form
            out.append(d)
        pending = [s for s in out if s["status"] == "pending"]
        stats = None
        if rt["built_at"] and pending:
            stats = route_stats((rt["start_lat"], rt["start_lon"]), [(s["lat"], s["lon"]) for s in pending],
                                list(range(len(pending))))
        rerouted_at = conn.execute("SELECT MAX(ts) FROM visit_events WHERE route_id = ? AND action = 'reroute'",
                                   (rid,)).fetchone()[0]
        return {"id": rt["id"], "neighborhood": rt["neighborhood"], "built": rt["built_at"] is not None,
                "start": {"lat": rt["start_lat"], "lon": rt["start_lon"], "source": rt["start_source"]},
                "rerouted_at": rerouted_at,
                "stops": out, "remaining": stats,
                "counts": {k: sum(1 for s in out if s["status"] == k) for k in ("pending", "done", "not_done")}}


class Mark(BaseModel):
    action: str            # done | not_done | skip | undo
    reason: str | None = None
    client_mark_id: str | None = None   # unique per button press; the same id sent again is recorded once
    client_ts: str | None = None        # ISO time with a zone: when the surveyor really pressed the button


def _client_time(raw: str, received: datetime) -> datetime:
    """The phone's time of the mark, or 400 (in Hebrew) when it is not a usable time."""
    try:
        t = datetime.fromisoformat(raw.strip())
        if t.tzinfo is None:
            raise HTTPException(400, "שעת הסימון לא תקינה: חסר אזור זמן")
        # year 1 or 9999 with a zone offset leaves the range datetime can hold: OverflowError, not ValueError
        t = t.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        raise HTTPException(400, "שעת הסימון לא תקינה")
    if t > received + CLOCK_SKEW:
        raise HTTPException(400, "שעת הסימון היא בעתיד. יש לבדוק את השעון בטלפון")
    if t < received - MAX_MARK_AGE:
        raise HTTPException(400, "שעת הסימון ישנה מדי")
    return t


def _utc_text(t: datetime) -> str:
    return t.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")  # fixed width, so text order is time order


@router.post("/routes/{rid}/stops/{pid}")
def mark(rid: int, pid: int, m: Mark, user: dict = Depends(current_user)):
    """Mark a stop. With `client_mark_id`, sending the same mark again changes nothing, and a mark whose
    `client_ts` is older than the stop's current state is ignored. Without them it works as it always did.
    A request that carries an id also gets `mark_result`: applied | duplicate | stale."""
    received = datetime.now(timezone.utc)
    cid = m.client_mark_id
    if cid is not None and not CLIENT_MARK_ID.match(cid):
        raise HTTPException(400, "מזהה הסימון לא תקין")
    client_dt = _client_time(m.client_ts, received) if m.client_ts is not None else None
    # A phone clock slightly ahead is allowed, but it must not make a later mark look older, so cap at receipt.
    effective = min(client_dt, received) if client_dt else received
    marked_at = _utc_text(effective)
    ts = now()  # when the server received it
    stamp = effective.astimezone().replace(tzinfo=None).isoformat(timespec="seconds") if client_dt else ts
    result = "applied"
    with get_conn() as conn:
        _get_route(conn, rid, user)
        st = conn.execute("SELECT * FROM route_stops WHERE route_id = ? AND property_id = ?", (rid, pid)).fetchone()
        if not st:
            raise HTTPException(404, "הנכס לא נמצא במסלול")
        if m.action not in ("done", "not_done", "skip", "undo"):
            raise HTTPException(400, "פעולה לא מוכרת")
        if m.action == "not_done" and m.reason not in ("locked", "no_answer", "refused", "other"):
            raise HTTPException(400, "יש לבחור סיבה")
        not_waiting = m.action == "skip" and st["status"] != "pending"
        if not_waiting and cid is None:
            raise HTTPException(400, "אפשר לדלג רק על נכס שממתין")

        # Record the event first: the unique (route_id, client_mark_id) index makes this the single winner when
        # the same mark arrives twice at once, and the loser, which waits for it, changes nothing.
        ev = conn.execute("""INSERT INTO visit_events(route_id, property_id, action, reason, ts, client_mark_id, client_ts)
                             VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING id""",
                          (rid, pid, m.action, m.reason, ts, cid, m.client_ts)).fetchall()
        if not ev:
            result = "duplicate"
        elif not_waiting:
            # A new skip for a stop that is not waiting. Duplicate and stale were decided above, so a skip that was
            # already recorded, or one older than the stop's state, is not an error. Only a fresh one is a 400.
            conn.execute("DELETE FROM visit_events WHERE id = ?", (ev[0]["id"],))
            if client_dt is not None and st["marked_at"] is not None and st["marked_at"] > marked_at:
                result = "stale"
            else:
                raise HTTPException(400, "אפשר לדלג רק על נכס שממתין")
        else:
            # a mark that carries its own time must not overwrite a newer state of the same stop
            fresh = "" if client_dt is None else " AND (marked_at IS NULL OR marked_at <= ?)"
            tail = [marked_at] if client_dt is not None else []
            where = f"WHERE route_id = ? AND property_id = ?{fresh} RETURNING property_id"
            if m.action == "done":
                sql, args = "UPDATE route_stops SET status='done', reason=NULL, updated_at=?, marked_at=? ", [stamp, marked_at]
            elif m.action == "not_done":
                sql, args = "UPDATE route_stops SET status='not_done', reason=?, updated_at=?, marked_at=? ", [m.reason, stamp, marked_at]
            elif m.action == "skip":
                last = conn.execute("SELECT MAX(seq) FROM route_stops WHERE route_id = ?", (rid,)).fetchone()[0]
                sql, args = "UPDATE route_stops SET seq=?, skips=skips+1, updated_at=?, marked_at=? ", [last + 1, stamp, marked_at]
            else:
                sql, args = "UPDATE route_stops SET status='pending', reason=NULL, updated_at=?, marked_at=? ", [stamp, marked_at]
            if not conn.execute(sql + where, args + [rid, pid] + tail).fetchall():
                conn.execute("DELETE FROM visit_events WHERE id = ?", (ev[0]["id"],))
                result = "stale"
    out = get_route(rid, user)
    if cid is not None:
        out["mark_result"] = result
    return out


class GapIn(BaseModel):
    found: bool | None              # yes / no; None clears the answer
    client_ts: str | None = None    # when the surveyor really answered (ISO with a zone), as in Mark


@router.post("/routes/{rid}/stops/{pid}/gap")
def answer_gap(rid: int, pid: int, g: GapIn, user: dict = Depends(current_user)):
    """After "done": was a gap found between the record and the field? (PDR, team decision 1)

    Only for a stop that is done now. The answer belongs to that "done": after an undo and a new "done",
    an old answer no longer counts (app/metrics.py). Sending the same answer again changes nothing.
    A manager may set it too, from the paper form, when the surveyor did not answer.
    """
    received = datetime.now(timezone.utc)
    when = min(_client_time(g.client_ts, received), received) if g.client_ts is not None else received
    with get_conn() as conn:
        _get_route(conn, rid, user)
        st = conn.execute("SELECT * FROM route_stops WHERE route_id = ? AND property_id = ?", (rid, pid)).fetchone()
        if not st:
            raise HTTPException(404, "הנכס לא נמצא במסלול")
        if st["status"] != "done":
            raise HTTPException(400, "אפשר לענות על השאלה רק אחרי סימון \"בוצע\"")
        gap_at = _utc_text(when)
        if st["marked_at"] and gap_at < st["marked_at"]:
            gap_at = st["marked_at"]  # answered on the phone right after "done": never before it
        found = None if g.found is None else (1 if g.found else 0)
        # The amount belongs to the "yes" it was entered for. Keep it only when this "yes" repeats a "yes" that still
        # counts (gap_answer before the update). After an undo and a new "done", an old amount must not come back.
        keep_debt = found == 1 and gap_answer(st) is True
        conn.execute("UPDATE route_stops SET gap_found = ?, gap_at = ?, debt_amount = ? WHERE route_id = ? AND property_id = ?",
                     (found, gap_at, st["debt_amount"] if keep_debt else None, rid, pid))
        updated = conn.execute("SELECT * FROM route_stops WHERE route_id = ? AND property_id = ?", (rid, pid)).fetchone()
    # the whole route, like a mark: the phone's queue (mark-queue.js) takes only a route as "the server has it"
    return {**get_route(rid, user), "property_id": pid, "gap": gap_answer(updated)}
