"""Delete rounds with no activity for a given number of days, with everything that belongs to them.

The team decided to keep a round for 12 months after its last activity (--days 365).
Not scheduled: deleting is permanent, so someone runs it by hand, after downloading the report CSV.
Run inside backend/:
    python -m app.retention --days 365            # list what would be deleted; changes nothing
    python -m app.retention --days 365 --delete   # delete, permanently
"""
import argparse
from datetime import datetime, timedelta

from .clock import utc_now
from .db import get_conn
from .migrate import pending


def old_rounds(conn, days: int, now: datetime | None = None) -> list[dict]:
    """Rounds whose last activity is more than `days` days ago.

    Activity is the upload, the approval, a route being opened, or a visit being marked.
    An approved round whose approval time is unknown (approved before `approved_at` existed)
    is never listed: deleting is permanent, so when in doubt the round stays.
    """
    if days < 1:
        raise ValueError("days must be at least 1")
    cutoff = ((now or utc_now()) - timedelta(days=days)).isoformat(timespec="seconds")
    rows = conn.execute("""SELECT r.id, r.name, r.status, r.created_at FROM rounds r
                           WHERE r.created_at < ?
                             AND NOT (r.status = 'approved' AND (r.approved_at IS NULL OR r.approved_at >= ?))
                             AND NOT EXISTS (SELECT 1 FROM routes rt WHERE rt.round_id = r.id AND rt.built_at >= ?)
                             AND NOT EXISTS (SELECT 1 FROM visit_events ev JOIN routes rt ON rt.id = ev.route_id
                                             WHERE rt.round_id = r.id AND ev.ts >= ?)
                           ORDER BY r.id""", (cutoff, cutoff, cutoff, cutoff)).fetchall()
    return [dict(r) for r in rows]


def delete_old_rounds(conn, days: int, now: datetime | None = None) -> list[dict]:
    rounds = old_rounds(conn, days, now)
    # properties, assignments, routes, stops and events follow by ON DELETE CASCADE (migration 0002)
    conn.executemany("DELETE FROM rounds WHERE id = ?", [(r["id"],) for r in rounds])
    return rounds


def main() -> None:
    ap = argparse.ArgumentParser(description="Delete old rounds")
    ap.add_argument("--days", type=int, required=True, help="delete rounds with no activity for this many days")
    ap.add_argument("--delete", action="store_true", help="really delete; without it, only list")
    args = ap.parse_args()
    if args.days < 1:
        ap.error("--days must be at least 1")
    with get_conn() as conn:
        if pending(conn):
            ap.error("the database has pending migrations; run `python -m app.migrate` first")
        rounds = (delete_old_rounds if args.delete else old_rounds)(conn, args.days)
    for r in rounds:
        print(f"{r['id']}\t{r['created_at']}\t{r['status']}\t{r['name']}")
    print(f"{'Deleted' if args.delete else 'Would delete'}: {len(rounds)} rounds")


if __name__ == "__main__":
    main()
