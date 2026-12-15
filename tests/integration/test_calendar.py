"""GG-07b: the calendar adapter: parsing get_events responses, fetching per window, and a
Calendar alert that shows at its time and survives a failed fetch."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from zoneinfo import ZoneInfo

from custom_components.glance_glow.adapters.calendar import parse_calendar_events
from custom_components.glance_glow.const import STORE_KEY
from custom_components.glance_glow.core.model import AlertState, CalendarEvent, Mode
from custom_components.glance_glow.core.state import AlertRuntime, RuntimeState
from custom_components.glance_glow.runtime import GlanceGlowRuntime

from .helpers import RecordingDriver, alert, block, house, setup_entry, stored

TZ = ZoneInfo("Europe/Berlin")
CAL = "calendar.waste_collection"


def test_parse_all_day_timed_multi_day_and_naive() -> None:
    response = {CAL: {"events": [
        {"start": "2026-12-16", "end": "2026-12-17", "summary": "Paper"},
        {"start": "2026-12-16T07:00:00+01:00", "end": "2026-12-16T08:00:00+01:00",
         "summary": "Mixed"},
        {"start": "2026-12-18", "end": "2026-12-21", "summary": "Holiday"},
        {"start": "2026-12-17T06:30:00", "end": "2026-12-17T07:00:00", "summary": "Bio"},
        {"start": "2026-12-16T05:00:00+00:00", "end": "2026-12-16T05:30:00+00:00",
         "summary": "Glass"},
        {"summary": "broken"},
    ]}, "calendar.other": {"events": []}}
    parsed = parse_calendar_events(response, TZ)
    assert parsed["calendar.other"] == ()
    events = {e.summary: e for e in parsed[CAL]}
    assert "broken" not in events
    assert events["Paper"] == CalendarEvent("Paper", date(2026, 12, 16), date(2026, 12, 17), True)
    assert events["Holiday"].end == date(2026, 12, 21) and events["Holiday"].all_day
    mixed = events["Mixed"]
    assert not mixed.all_day and mixed.start == datetime(2026, 12, 16, 7, tzinfo=TZ)
    assert events["Bio"].start == datetime(2026, 12, 17, 6, 30, tzinfo=TZ)  # naive = local
    glass = events["Glass"]
    assert glass.start == datetime(2026, 12, 16, 5, tzinfo=timezone.utc)
    assert glass.start.tzinfo == TZ  # shown in local time
    assert [e.summary for e in parsed[CAL]] == ["Paper", "Glass", "Mixed", "Bio", "Holiday"]


def test_an_all_day_event_without_an_end_lasts_its_day() -> None:
    parsed = parse_calendar_events({CAL: {"events": [{"start": "2026-12-16",
                                                      "end": "2026-12-16", "summary": "P"}]}},
                                   TZ)
    assert parsed[CAL][0].end == date(2026, 12, 17)


class FakeCalendar:
    def __init__(self, hass: HomeAssistant) -> None:
        self.events: list[dict[str, Any]] = []
        self.fail = False
        self.calls: list[dict[str, Any]] = []
        hass.services.async_register("calendar", "get_events", self.get_events,
                                     supports_response=SupportsResponse.ONLY)
        hass.states.async_set(CAL, "off")

    async def get_events(self, call: ServiceCall) -> dict[str, Any]:
        self.calls.append(dict(call.data))
        if self.fail:
            raise HomeAssistantError("the calendar service is down")
        return {call.data["entity_id"]: {"events": list(self.events)}}


def bins() -> dict:
    return house(alert("bins", block("cal", "calendar", calendar=CAL,
                                     kinds=[{"pattern": "Paper", "name": "Paper"}],
                                     days_before=1, show_at="18:00:00")))


@pytest.fixture
async def calendar_house(hass: HomeAssistant, freezer):
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to(datetime(2026, 12, 15, 17, 59, tzinfo=TZ))
    fake = FakeCalendar(hass)
    fake.events = [{"start": "2026-12-16", "end": "2026-12-17", "summary": "Paper"}]
    yield fake


@pytest.mark.usefixtures("stub_runtime")
async def test_a_calendar_alert_shows_at_its_time_and_survives_a_failed_fetch(
        hass: HomeAssistant, calendar_house: FakeCalendar, freezer) -> None:
    fake = calendar_house
    entry = await setup_entry(hass, bins())
    runtime: GlanceGlowRuntime = entry.runtime_data
    assert len(fake.calls) == 1
    window = fake.calls[0]
    assert datetime.fromisoformat(window["start_date_time"]) == datetime(2026, 12, 15, tzinfo=TZ)
    assert datetime.fromisoformat(window["end_date_time"]) == datetime(2026, 12, 17, tzinfo=TZ)
    assert runtime.view("bins").shown.state is AlertState.OFF

    freezer.move_to(datetime(2026, 12, 15, 18, 0, 1, tzinfo=TZ))  # the block's next run
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert runtime.view("bins").shown.state is AlertState.HEADS_UP

    fake.fail = True  # the 15-minute refresh fails: the last good events stay
    freezer.tick(timedelta(minutes=16))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(fake.calls) == 2
    view = runtime.view("bins")
    assert view.shown.state is AlertState.HEADS_UP
    assert runtime.calendar_status["cal"].startswith("fetching calendar.waste_collection failed")
    assert any("calendar:" in note for note in view.notes)

    hass.states.async_set(CAL, "unavailable")  # an unavailable calendar: not asked, kept
    await hass.async_block_till_done()
    assert len(fake.calls) == 2
    assert runtime.view("bins").shown.state is AlertState.HEADS_UP
    assert "unavailable" in runtime.calendar_status["cal"]

    fake.fail = False
    hass.states.async_set(CAL, "off")  # back: fetched at once, fresh again
    await hass.async_block_till_done()
    assert len(fake.calls) == 3
    assert "cal" not in runtime.calendar_status
    assert runtime.view("bins").shown.state is AlertState.HEADS_UP


@pytest.mark.usefixtures("stub_runtime")
async def test_blocks_sharing_a_calendar_and_window_share_one_fetch(
        hass: HomeAssistant, calendar_house: FakeCalendar) -> None:
    options = bins()
    options["alerts"].append(alert("bins2", block("cal2", "calendar", calendar=CAL,
                                                  kinds=[{"pattern": "Bio"}], days_before=1)))
    entry = await setup_entry(hass, options)
    assert len(calendar_house.calls) == 1
    runtime: GlanceGlowRuntime = entry.runtime_data
    assert set(runtime.calendars) == {"cal", "cal2"}


@pytest.mark.usefixtures("stub_runtime")
async def test_the_window_moves_at_midnight(hass: HomeAssistant, calendar_house: FakeCalendar,
                                            freezer) -> None:
    await setup_entry(hass, bins())
    freezer.move_to(datetime(2026, 12, 15, 23, 50, tzinfo=TZ))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    count = len(calendar_house.calls)
    freezer.move_to(datetime(2026, 12, 16, 0, 0, 1, tzinfo=TZ))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calendar_house.calls) == count + 1
    assert datetime.fromisoformat(calendar_house.calls[-1]["start_date_time"]) == \
        datetime(2026, 12, 16, tzinfo=TZ)
    assert dt_util.now().date() == date(2026, 12, 16)


@pytest.mark.usefixtures("stub_runtime")
async def test_a_restart_before_the_calendar_loads_keeps_the_light_and_never_flashes(
        hass: HomeAssistant, hass_storage, calendar_house: FakeCalendar, freezer) -> None:
    """GG-14: the first evaluation waits for Home Assistant to start; a calendar that isn't
    there yet holds the stored occurrence, and its arrival changes nothing on the light."""
    options = house(alert("bins", block("cal", "calendar", calendar=CAL,
                                        kinds=[{"pattern": "Paper", "name": "Paper"}],
                                        days_before=1, show_at="18:00:00"),
                          block("light", "flash_light", lights=["light.indicator_1"])))
    stored(hass_storage, RuntimeState(alerts={"bins": AlertRuntime(mode=Mode.LIVE)}))
    freezer.move_to(datetime(2026, 12, 15, 18, 30, tzinfo=TZ))
    entry = await setup_entry(hass, options)
    before = entry.runtime_data.view("bins").shown
    assert before.state is AlertState.HEADS_UP
    first = RecordingDriver.instances[-1]
    looks = first.sent["light.indicator_1"][0]
    assert looks is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass_storage[STORE_KEY]["data"]["lit"] == {"light": ["light.indicator_1"]}

    # Home Assistant restarts; the calendar integration hasn't loaded yet.
    hass.set_state(CoreState.not_running)
    hass.states.async_remove(CAL)
    freezer.tick(timedelta(minutes=5))
    calls = len(calendar_house.calls)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    driver = RecordingDriver.instances[-1]
    assert driver is not first
    assert driver.applies == []  # nothing evaluated before Home Assistant has started
    assert len(calendar_house.calls) == calls  # nor fetched

    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    runtime: GlanceGlowRuntime = entry.runtime_data
    shown = runtime.view("bins").shown
    assert (shown.state, shown.key, shown.since) == (before.state, before.key, before.since)
    assert driver.sends == [("light.indicator_1", looks, False, True)]  # same look, no flash
    assert "not fetched yet" not in runtime.calendar_status["cal"]  # it tried, and said why

    hass.states.async_set(CAL, "off")  # the calendar arrives: the same occurrence
    await hass.async_block_till_done()
    assert "cal" not in runtime.calendar_status
    shown = runtime.view("bins").shown
    assert (shown.key, shown.since, shown.reason) == (before.key, before.since, "Paper tomorrow")
    assert driver.sends == [("light.indicator_1", looks, False, True)]
