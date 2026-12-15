"""GG-04: the Calendar input, through the engine."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from custom_components.glance_glow.core.blocks.calendar import Calendar
from custom_components.glance_glow.core.catalogue import Catalogue, discover_kinds
from custom_components.glance_glow.core.engine import Engine, EngineInput, EngineResult
from custom_components.glance_glow.core.model import (
    DEFAULT_LOOKS,
    GESTURE_ACKNOWLEDGE,
    Alert,
    AlertState,
    BlockConfig,
    CalendarEvent,
    House,
    Look,
    Mode,
    Press,
)
from custom_components.glance_glow.core.state import RuntimeState

from .stubs import StubAcknowledge
from .test_engine import TZ

ENGINE = Engine(Catalogue([*discover_kinds(), StubAcknowledge]))
CATALOGUE = ENGINE.catalogue
BLUE = {"color": [0, 0, 255], "brightness": 80}
GREEN = {"color": [0, 200, 0], "brightness": 70}


def at(day: int, hour: int, minute: int = 0, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=TZ)


def bins(**settings) -> House:
    base = {"calendar": "calendar.waste_collection",
            "kinds": [{"pattern": "Paper", "name": "Paper", "look": BLUE},
                      {"pattern": "Bio", "name": "Bio"},
                      {"pattern": "Glass", "look": GREEN}],
            "days_before": 1, "show_at": "18:00", "backstop": "10:00"}
    return House(alerts=(Alert("bins", "Bins", blocks=(
        BlockConfig("cal", "calendar", {**base, **settings}),
        BlockConfig("ack", "stub_acknowledge", {}))),))


def all_day(title: str, day: date, days: int = 1) -> CalendarEvent:
    return CalendarEvent(title, day, day + timedelta(days=days), all_day=True)


def run(house: House, now: datetime, events=(), runtime: RuntimeState | None = None,
        press: str | None = None, restart: bool = False, status: str | None = None) -> EngineResult:
    return ENGINE.evaluate(house, EngineInput(
        now=now, tz=TZ, runtime=runtime or RuntimeState().with_mode("bins", Mode.LIVE),
        calendars={"cal": tuple(events)}, press=Press("bins", press, now) if press else None,
        restart=restart, calendar_status={"cal": status} if status else {}))


def shown(result: EngineResult):
    return result.alerts["bins"].shown


PAPER = [all_day("Paper collection", date(2026, 12, 3))]


def test_shows_from_the_evening_before_until_the_backstop() -> None:
    house = bins()
    before = run(house, at(2, 17, 59), PAPER)
    assert shown(before).state is AlertState.OFF
    assert before.alerts["bins"].next_run == at(2, 18)
    on = run(house, at(2, 18), PAPER)
    s = shown(on)
    assert (s.state, s.since, s.reason) == (AlertState.HEADS_UP, at(2, 18), "Paper tomorrow")
    assert s.looks.looks == (Look.from_dict(BLUE),)
    assert on.alerts["bins"].next_run == at(3, 10)
    morning = shown(run(house, at(3, 9, 59), PAPER))
    assert morning.reason == "Paper today" and morning.key == s.key
    assert shown(run(house, at(3, 10), PAPER)).state is AlertState.OFF


def test_no_event_and_unmatched_titles() -> None:
    result = run(bins(), at(2, 19), [all_day("Bulky waste", date(2026, 12, 3)),
                                     all_day("Bulky waste", date(2026, 12, 3))])
    assert shown(result).state is AlertState.OFF
    assert result.alerts["bins"].notes == ("calendar (cal): no kind matched: Bulky waste",)
    assert shown(run(bins(), at(2, 19))).state is AlertState.OFF


def test_two_kinds_on_one_day_alternate_and_one_kind_counts_once() -> None:
    events = [all_day("Bio", date(2026, 12, 3)), all_day("Paper collection", date(2026, 12, 3)),
              all_day("Paper (extra)", date(2026, 12, 3))]
    s = shown(run(bins(), at(2, 20), events))
    assert s.reason == "Paper and Bio tomorrow"
    assert s.looks.looks == (Look.from_dict(BLUE), DEFAULT_LOOKS[AlertState.HEADS_UP])
    assert s.looks.period == 3
    assert s.key == "2026-12-03|Paper+Bio|Bio+Paper (extra)+Paper collection"
    # No kind with a look: the alert's look applies (looks None on the proposal).
    bio_only = shown(run(bins(), at(2, 20), [all_day("Bio", date(2026, 12, 3))]))
    assert bio_only.looks.looks == (DEFAULT_LOOKS[AlertState.HEADS_UP],)


def test_days_before_two_and_an_acknowledged_day_lets_the_next_show() -> None:
    house = bins(days_before=2)
    events = [all_day("Paper", date(2026, 12, 3)), all_day("Glass", date(2026, 12, 4))]
    first = run(house, at(2, 18), events)
    assert shown(first).reason == "Paper tomorrow"
    acked = run(house, at(2, 18, 5), events, first.runtime, press=GESTURE_ACKNOWLEDGE)
    s = shown(acked)
    assert s.reason == "Glass in 2 days" and s.looks.looks == (Look.from_dict(GREEN),)


def test_without_a_backstop_it_shows_until_the_day_ends() -> None:
    house = bins(backstop=None)
    assert shown(run(house, at(3, 23, 59), PAPER)).state is AlertState.HEADS_UP
    assert shown(run(house, at(4, 0), PAPER)).state is AlertState.OFF


def test_acknowledged_then_a_restart_and_pruning() -> None:
    house = bins()
    first = run(house, at(2, 18), PAPER)
    acked = run(house, at(2, 19), PAPER, first.runtime, press=GESTURE_ACKNOWLEDGE)
    assert shown(acked).state is AlertState.OFF
    assert acked.runtime.alert("bins").blocks["cal"]["acked"] == [
        [shown(first).key, at(2, 19).isoformat(), at(2, 19).isoformat()]]
    restored = RuntimeState.from_dict(acked.runtime.to_dict())
    after = run(house, at(3, 8), PAPER, restored, restart=True)
    assert shown(after).state is AlertState.OFF
    # The event moves to another day: a new occurrence, shown again.
    moved = [all_day("Paper collection", date(2026, 12, 4))]
    assert shown(run(house, at(3, 18), moved, after.runtime)).state is AlertState.HEADS_UP
    # Seven days after the occurrence was last in its window (3 Dec, 08:00), the entry goes.
    kept = run(house, at(10, 7, 59), (), after.runtime)
    assert len(kept.runtime.alert("bins").blocks["cal"]["acked"]) == 1
    later = run(house, at(10, 8, 1), (), after.runtime)
    assert later.runtime.alert("bins").blocks["cal"]["acked"] == []


def test_an_acknowledgement_lasts_as_long_as_its_occurrence() -> None:
    # Shown 10 days ahead and acknowledged on the first day: still hidden on day 9 and on the
    # day itself, because the occurrence was in its window all along.
    house = bins(days_before=10, backstop=None)
    events = [all_day("Paper", date(2026, 12, 13))]
    first = run(house, at(3, 18), events)
    assert shown(first).state is AlertState.HEADS_UP
    result = run(house, at(3, 19), events, first.runtime, press=GESTURE_ACKNOWLEDGE)
    for day in range(4, 14):
        result = run(house, at(day, 12), events, result.runtime)
        assert shown(result).state is AlertState.OFF, day
    assert len(result.runtime.alert("bins").blocks["cal"]["acked"]) == 1


def test_a_stale_calendar_holds_the_last_occurrence_until_its_window_ends() -> None:
    house = bins()
    first = run(house, at(2, 18), PAPER)
    s = shown(first)
    # Restart: no events yet and the calendar unavailable: the same occurrence, same since.
    restored = RuntimeState.from_dict(first.runtime.to_dict())
    held = run(house, at(2, 21), (), restored, restart=True, status="calendar.x is unavailable")
    h = shown(held)
    assert (h.state, h.key, h.since) == (AlertState.HEADS_UP, s.key, s.since)
    assert h.looks == s.looks and h.reason.startswith("Paper tomorrow")
    # The events arrive: the same occurrence (no new since, so no flash).
    back = shown(run(house, at(2, 22), PAPER, held.runtime))
    assert (back.key, back.since, back.reason) == (s.key, s.since, "Paper tomorrow")
    # Fresh events without it: off. Stale past the window's end (the backstop): off.
    assert shown(run(house, at(2, 22), (), held.runtime)).state is AlertState.OFF
    assert shown(run(house, at(3, 10), (), held.runtime, status="stale")).state \
        is AlertState.OFF
    # An acknowledged occurrence isn't held.
    acked = run(house, at(2, 19), PAPER, first.runtime, press=GESTURE_ACKNOWLEDGE)
    assert shown(run(house, at(2, 20), (), acked.runtime, status="stale")).state \
        is AlertState.OFF


def test_all_day_events_across_the_spring_dst_night() -> None:
    house = bins()
    events = [all_day("Paper", date(2026, 3, 29))]
    s = shown(run(house, at(28, 18, month=3), events))
    assert s.state is AlertState.HEADS_UP and s.since.utcoffset() == timedelta(hours=1)
    result = run(house, at(29, 9, 30, month=3), events)
    assert shown(result).state is AlertState.HEADS_UP
    assert result.alerts["bins"].next_run == datetime(2026, 3, 29, 8, 0, tzinfo=UTC)  # 10:00 CEST
    # A show time inside the skipped hour means the first instant after it.
    early = bins(show_at="02:30")
    events = [all_day("Paper", date(2026, 3, 30))]
    assert shown(run(early, datetime(2026, 3, 29, 0, 59, tzinfo=UTC), events)).state \
        is AlertState.OFF
    s = shown(run(early, datetime(2026, 3, 29, 1, 0, tzinfo=UTC), events))
    assert s.state is AlertState.HEADS_UP and s.since == datetime(2026, 3, 29, 1, 0, tzinfo=UTC)


def test_an_ambiguous_autumn_show_time_is_the_first() -> None:
    house = bins(show_at="02:30")
    events = [all_day("Paper", date(2026, 10, 26))]
    s = shown(run(house, datetime(2026, 10, 25, 0, 30, tzinfo=UTC), events))  # 02:30 CEST
    assert s.state is AlertState.HEADS_UP
    # An ambiguous local time never compares equal across zones (PEP 495): compare in UTC.
    assert s.since.astimezone(UTC) == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)


def test_timed_events_use_their_local_day() -> None:
    house = bins()
    utc_start = datetime(2026, 12, 2, 23, 30, tzinfo=UTC)  # 00:30 on the 3rd in Berlin
    timed = [CalendarEvent("Paper", utc_start, utc_start + timedelta(hours=1))]
    assert shown(run(house, at(2, 18), timed)).reason == "Paper tomorrow"
    naive = [CalendarEvent("Paper", datetime(2026, 12, 3, 7, 0), datetime(2026, 12, 3, 8, 0))]
    assert shown(run(house, at(2, 18), naive)).reason == "Paper tomorrow"


def test_a_multi_day_event_shows_for_its_first_day_only() -> None:
    house = bins()
    events = [all_day("Paper", date(2026, 12, 3), days=3)]
    assert shown(run(house, at(2, 18), events)).state is AlertState.HEADS_UP
    assert shown(run(house, at(3, 18), events)).state is AlertState.OFF


def test_regex_matching_and_validation() -> None:
    house = bins(match="regex", kinds=[{"pattern": r"(?i)paper"}, {"pattern": "^Bio$"}])
    s = shown(run(house, at(2, 18), [all_day("Waste: PAPER", date(2026, 12, 3))]))
    assert s.reason == "(?i)paper tomorrow"
    assert shown(run(house, at(2, 18), [all_day("Bio extra", date(2026, 12, 3))])).state \
        is AlertState.OFF
    _, errors = Calendar.parse_settings({"calendar": "calendar.waste_collection", "match": "regex",
                                         "kinds": [{"pattern": "ok"}, {"pattern": "(broken"}]})
    assert [e.path for e in errors] == ["kinds[1].pattern"]
    # As a prefix, the same pattern is fine.
    _, errors = Calendar.parse_settings({"calendar": "calendar.waste_collection",
                                         "kinds": [{"pattern": "(broken"}]})
    assert errors == []
    _, errors = Calendar.parse_settings({"calendar": "calendar.waste_collection",
                                         "kinds": [{"pattern": "x"}], "days_before": 0,
                                         "show_at": "08:00", "backstop": "07:00"})
    assert [e.path for e in errors] == ["backstop"]
    _, errors = CATALOGUE.parse_alert({"id": "bins", "name": "Bins", "blocks": [
        {"id": "cal", "kind": "calendar", "settings": {"calendar": "light.x", "kinds": [{}]}}]})
    assert sorted(e.path for e in errors) == ["blocks[0].calendar", "blocks[0].kinds[0].pattern"]


def test_needs_and_a_stale_calendar() -> None:
    house = bins(days_before=2)
    [need] = ENGINE.needs(house).calendars
    assert (need.block_id, need.entity_id, need.days_ahead) == ("cal", "calendar.waste_collection", 2)
    assert ENGINE.needs(house).conditions == ()
    result = run(bins(), at(2, 18), PAPER, status="fetch failed; keeping the last good events")
    assert shown(result).reason == "Paper tomorrow (calendar not refreshed)"
    assert "calendar (cal): calendar: fetch failed; keeping the last good events" \
        in result.alerts["bins"].notes


def test_a_custom_state() -> None:
    s = shown(run(bins(state="needs_you"), at(3, 7), PAPER))
    assert s.state is AlertState.NEEDS_YOU
