"""One home for the two clocks this project stores.

``played_at`` (runs, metrics JSON) is **naive UTC**: slider decodes the .osr
timestamp as UTC and drops the offset. Proof on real data: a replay saved as
``Insane_2026-11-16_1805`` (local file name, CET) has ``played_at`` 17:05.

The app's own stamps (``created``, ``indexed_at``, ``generated``) are naive
local time. Never compare the two without converting.

Rules:
- compare against ``played_at`` with :func:`utc_now` / :func:`utc_cutoff`;
- group by day or week, or display, with :func:`play_local`;
- format for a person with :func:`play_label`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def utc_now() -> datetime:
    """Naive UTC now, the same clock as ``played_at``."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_cutoff(days: float, now: datetime | None = None) -> str:
    """ISO string ``days`` before now, comparable with ``played_at``."""
    return ((now or utc_now()) - timedelta(days=days)).isoformat()


def _parse(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def play_utc(value) -> datetime | None:
    """A ``played_at`` value as naive UTC (an explicit offset is honoured)."""
    dt = _parse(value)
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def play_local(value) -> datetime | None:
    """A ``played_at`` value as naive local wall-clock time."""
    dt = play_utc(value)
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def play_label(value, with_time: bool = True) -> str:
    """``YYYY-MM-DD HH:MM`` in local time; '' for a missing value."""
    dt = play_local(value)
    if dt is None:
        return "" if value in (None, "") else str(value)[:16].replace("T", " ")
    return dt.strftime("%Y-%m-%d %H:%M" if with_time else "%Y-%m-%d")
