"""Local wall-clock times without DST surprises.

Build a local time with ``local_datetime(date, time, tz)``, never ``timedelta(days=N)`` on an aware
time. A wall time that doesn't exist (the hour skipped in spring) means the first valid instant
after it; an ambiguous one (the hour repeated in autumn) means the first of the two.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, tzinfo


def _exists(local: datetime) -> bool:
    back = local.astimezone(UTC).astimezone(local.tzinfo)
    return back.replace(tzinfo=None) == local.replace(tzinfo=None)


def local_datetime(day: date, at: time, tz: tzinfo) -> datetime:
    """``day`` at wall time ``at`` in ``tz``, with the DST rules above."""
    wall = datetime.combine(day, at.replace(tzinfo=None))
    local = wall.replace(tzinfo=tz, fold=0)
    if _exists(local):
        return local
    # In a gap: find the first instant whose wall time is not before ``wall``. The gap lies between
    # the two readings of the wall time (fold 0 and fold 1); search it to the second.
    low = wall.replace(tzinfo=tz, fold=1).astimezone(UTC)
    high = local.astimezone(UTC)
    if low > high:
        low, high = high, low
    while high - low > timedelta(seconds=1):
        mid = low + (high - low) / 2
        if mid.astimezone(tz).replace(tzinfo=None) >= wall:
            high = mid
        else:
            low = mid
    return high.replace(microsecond=0).astimezone(tz)


def start_of_day(day: date, tz: tzinfo) -> datetime:
    return local_datetime(day, time(0, 0), tz)
