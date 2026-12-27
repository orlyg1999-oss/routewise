"""One rule for time: the database holds UTC, people see Israel time.

Stored times are text without a zone ("2026-12-27T09:32:48") and always mean UTC, whatever the clock zone of the
computer that runs the server. The screens turn them into Israel time (`fmtTime` in frontend/common.js and
`formatTime` in frontend/print-route.js); `israel_text` does it for what the server itself writes or counts by day.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ISRAEL = ZoneInfo("Asia/Jerusalem")  # knows summer time; needs the `tzdata` package where the system has no zone data


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def now() -> str:
    return utc_now().isoformat(timespec="seconds")


def israel_text(ts: str) -> str:
    """A stored UTC time as Israel time, in the same format."""
    return (datetime.fromisoformat(ts).replace(tzinfo=timezone.utc).astimezone(ISRAEL)
            .replace(tzinfo=None).isoformat(timespec="seconds"))
