"""Local wall-clock times across DST nights."""

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from custom_components.glance_glow.core.clock import local_datetime, start_of_day

TZ = ZoneInfo("Europe/Berlin")  # spring forward 29 Mar 2026 02:00 -> 03:00; back 25 Oct 03:00 -> 02:00


def test_ordinary_time() -> None:
    assert local_datetime(date(2026, 12, 1), time(19, 0), TZ) == datetime(2026, 12, 1, 19, 0, tzinfo=TZ)


def test_missing_time_is_the_first_valid_instant_after() -> None:
    got = local_datetime(date(2026, 3, 29), time(2, 30), TZ)
    assert got.astimezone(UTC) == datetime(2026, 3, 29, 1, 0, tzinfo=UTC)
    assert got.astimezone(TZ).hour == 3 and got.astimezone(TZ).minute == 0


def test_ambiguous_time_is_the_first() -> None:
    got = local_datetime(date(2026, 10, 25), time(2, 30), TZ)
    assert got.astimezone(UTC) == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)


def test_start_of_day_on_dst_days() -> None:
    assert start_of_day(date(2026, 3, 29), TZ).astimezone(UTC) == datetime(2026, 3, 28, 23, 0, tzinfo=UTC)
    assert start_of_day(date(2026, 10, 25), TZ).astimezone(UTC) == datetime(2026, 10, 24, 22, 0, tzinfo=UTC)
