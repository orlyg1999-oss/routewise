"""Success metrics (PDR "מדדי הצלחה" and "החלטות הצוות" 1).

- Main metric: new debt found per surveyor working day. The surveyor answers "was a gap found? yes / no"
  after "done"; the assessment manager enters the amount later, from the paper form.
- Visits per surveyor per day.
- Adoption: visits marked "done" in the app / visits really made (counted by the manager from the paper forms).

A surveyor working day is a (route, calendar day in Israel) with at least one "done": each route has one surveyor.
"""
from .clock import israel_text


def gap_answer(stop) -> bool | None:
    """True / False when the surveyor answered for the stop's current "done", else None.

    An answer older than the current "done" (left over from before an undo) does not count.
    `marked_at` is NULL only for stops marked before migration 0006; their answer counts.
    """
    if stop["status"] != "done" or stop["gap_found"] is None:
        return None
    if stop["marked_at"] and (not stop["gap_at"] or stop["gap_at"] < stop["marked_at"]):
        return None
    return bool(stop["gap_found"])


def _ratio(a, b, digits=2):
    return round(a / b, digits) if b else None


def route_metrics(stops: list[dict], actual_visits: int | None) -> dict:
    """Metrics of one route. Each stop needs status, gap_found, gap_at, marked_at, debt_amount, updated_at."""
    done = [s for s in stops if s["status"] == "done"]
    answers = [gap_answer(s) for s in done]
    gap_stops = [s for s, a in zip(done, answers) if a is True]
    debt = sum(s["debt_amount"] or 0 for s in gap_stops)
    # the surveyor's calendar day in Israel, not the UTC one (stored times are UTC, app/clock.py)
    work_days = sorted({israel_text(s["updated_at"])[:10] for s in done if s["updated_at"]})
    return {
        "gaps_yes": len(gap_stops),
        "gaps_no": sum(1 for a in answers if a is False),
        "gaps_unanswered": sum(1 for a in answers if a is None),
        "debt_total": round(debt, 2),
        "debt_missing": sum(1 for s in gap_stops if s["debt_amount"] is None),  # waiting for the manager
        "work_days": len(work_days),
        "debt_per_day": _ratio(debt, len(work_days)),
        "done_per_day": _ratio(len(done), len(work_days), 1),
        "actual_visits": actual_visits,
        # can be above 1 when the paper count is lower than the marks; shown as it is, so the manager notices
        "adoption": _ratio(len(done), actual_visits) if actual_visits else None,
    }


def round_metrics(routes: list[dict]) -> dict:
    """Totals over the routes of a round. Each route is a dict with `done` and the keys of route_metrics."""
    days = sum(r["work_days"] for r in routes)
    debt = sum(r["debt_total"] for r in routes)
    done = sum(r["done"] for r in routes)
    counted = [r for r in routes if r["actual_visits"]]  # adoption only where the paper count was entered
    return {
        "debt_total": round(debt, 2),
        "gaps_yes": sum(r["gaps_yes"] for r in routes),
        "gaps_no": sum(r["gaps_no"] for r in routes),
        "gaps_unanswered": sum(r["gaps_unanswered"] for r in routes),
        "debt_missing": sum(r["debt_missing"] for r in routes),
        "surveyor_days": days,
        "debt_per_surveyor_day": _ratio(debt, days),
        "visits_per_surveyor_day": _ratio(done, days, 1),
        "adoption": _ratio(sum(r["done"] for r in counted), sum(r["actual_visits"] for r in counted)),
        "adoption_routes": len(counted),
    }
