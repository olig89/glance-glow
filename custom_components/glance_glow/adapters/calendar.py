"""Calendar events for Calendar blocks.

Each block says which calendar and how many days ahead it needs (``CalendarNeed``); its window is
``need.window(today, tz)``. Events are fetched with ``calendar.get_events`` (``return_response``),
one call per calendar and window however many blocks share it: on start, every 15 minutes, at
local midnight (the window moves) and whenever the calendar entity changes.

A failed call, or a calendar that is unavailable or missing, keeps the block's last good events
and says so in ``status`` (the block's ``ctx.calendar_status()``): it never clears a shown alert.
A block that has had no successful fetch yet (since the start, or since it was added) has a status
too, so the Calendar block holds what it showed before the restart. Each call is bounded
(``FETCH_TIMEOUT``). Before Home Assistant has started nothing is fetched: calendars are still
loading; the runtime calls ``async_refresh`` once it has started.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import (
    CALLBACK_TYPE,
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_state_change_event,
)
from homeassistant.util import dt as dt_util

from ..core.blocks.base import CalendarNeed
from ..core.clock import start_of_day
from ..core.model import CalendarEvent

_LOGGER = logging.getLogger(__package__)

REFRESH = timedelta(minutes=15)
FETCH_TIMEOUT = 60  # seconds per calendar.get_events call
NOT_FETCHED = "not fetched yet; showing what was shown before"

Window = tuple[datetime, datetime]


def _parse_when(value: Any, tz: tzinfo) -> tuple[datetime | date, bool]:
    """(the time, whether it is a date). A date string is all-day; a naive time is local."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        return value, True
    else:
        text = str(value)
        if len(text) == 10:
            return date.fromisoformat(text), True
        moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz)
    return moment.astimezone(tz), False


def parse_events(events: Iterable[Mapping[str, Any]], tz: tzinfo) -> tuple[CalendarEvent, ...]:
    """Events as ``calendar.get_events`` returns them, normalised: all-day events as dates with an
    exclusive end, timed ones as aware local times. Unreadable events are skipped and logged."""
    out: list[CalendarEvent] = []
    for raw in events:
        try:
            start, start_is_date = _parse_when(raw["start"], tz)
            end, end_is_date = _parse_when(raw.get("end", raw["start"]), tz)
            all_day = start_is_date and end_is_date
            if all_day and end <= start:  # type: ignore[operator]
                end = start + timedelta(days=1)  # type: ignore[operator]
            out.append(CalendarEvent(str(raw.get("summary") or ""), start, end, all_day))
        except (KeyError, TypeError, ValueError):
            _LOGGER.warning("Skipping a calendar event that can't be read: %s", raw)
    return tuple(sorted(out, key=lambda e: (_sort_key(e.start, tz), e.summary)))


def _sort_key(value: datetime | date, tz: tzinfo) -> datetime:
    return value if isinstance(value, datetime) else start_of_day(value, tz)


def parse_calendar_events(response: Mapping[str, Any],
                          tz: tzinfo) -> dict[str, tuple[CalendarEvent, ...]]:
    """A ``calendar.get_events`` response, ``{entity_id: {"events": [...]}}``, normalised."""
    return {entity_id: parse_events((body or {}).get("events") or (), tz)
            for entity_id, body in response.items()}


class CalendarAdapter:
    """Keeps every Calendar block's events (``events`` and ``status`` by block id) and calls
    ``on_change`` when they change."""

    def __init__(self, hass: HomeAssistant, on_change: Callable[[], None]) -> None:
        self.hass = hass
        self.on_change = on_change
        self.events: dict[str, tuple[CalendarEvent, ...]] = {}
        self.status: dict[str, str] = {}
        self._needs: tuple[CalendarNeed, ...] = ()
        self._state_unsub: CALLBACK_TYPE | None = None
        self._timer_unsub: CALLBACK_TYPE | None = None
        self._stopped = False

    async def async_set_needs(self, needs: Iterable[CalendarNeed]) -> None:
        self._needs = tuple(needs)
        block_ids = {n.block_id for n in self._needs}
        for mapping in (self.events, self.status):
            for block_id in [b for b in mapping if b not in block_ids]:
                mapping.pop(block_id)
        for block_id in block_ids:
            if block_id not in self.events:
                self.status.setdefault(block_id, NOT_FETCHED)
        if self._state_unsub is not None:
            self._state_unsub()
            self._state_unsub = None
        entities = sorted({n.entity_id for n in self._needs})
        if entities:
            self._state_unsub = async_track_state_change_event(
                self.hass, entities, self._calendar_changed)
        if self.hass.state is CoreState.running:
            await self.async_refresh()

    async def async_refresh(self, entity_ids: Iterable[str] | None = None) -> bool:
        """Fetch (only these calendars, if given). True when some block's events or status
        changed."""
        if self._stopped:
            return False
        only = set(entity_ids) if entity_ids is not None else None
        now = dt_util.now()
        tz = now.tzinfo
        assert tz is not None
        fetches: dict[tuple[str, Window], list[CalendarNeed]] = {}
        for need in self._needs:
            if only is None or need.entity_id in only:
                key = (need.entity_id, need.window(now.date(), tz))
                fetches.setdefault(key, []).append(need)
        changed = False
        for (entity_id, window), needs in fetches.items():
            events, problem = await self._async_fetch(entity_id, window, tz)
            for need in needs:
                if problem is None:
                    if self.events.get(need.block_id) != events:
                        self.events[need.block_id] = events  # type: ignore[assignment]
                        changed = True
                    if self.status.pop(need.block_id, None) is not None:
                        changed = True
                elif self.status.get(need.block_id) != problem:
                    self.status[need.block_id] = problem  # last good events stay
                    changed = True
        if only is None:
            self._schedule(now)
        return changed

    async def _async_fetch(self, entity_id: str, window: Window,
                           tz: tzinfo) -> tuple[tuple[CalendarEvent, ...] | None, str | None]:
        state = self.hass.states.get(entity_id)
        if state is None:
            return None, f"{entity_id} doesn't exist; showing the last events fetched"
        if state.state == STATE_UNAVAILABLE:
            return None, f"{entity_id} is unavailable; showing the last events fetched"
        try:
            async with asyncio.timeout(FETCH_TIMEOUT):
                response = await self.hass.services.async_call(
                    "calendar", "get_events",
                    {"entity_id": entity_id, "start_date_time": window[0].isoformat(),
                     "end_date_time": window[1].isoformat()},
                    blocking=True, return_response=True)
        except TimeoutError:
            _LOGGER.warning("Fetching events of %s took over %s s", entity_id, FETCH_TIMEOUT)
            return None, f"fetching {entity_id} timed out; showing the last events fetched"
        except Exception as err:  # noqa: BLE001 - any failure keeps the last good events
            _LOGGER.warning("Fetching events of %s failed: %s", entity_id, err)
            return None, f"fetching {entity_id} failed ({err}); showing the last events fetched"
        if not isinstance(response, Mapping) or entity_id not in response:
            return None, f"{entity_id} gave no events; showing the last events fetched"
        return parse_calendar_events({entity_id: response[entity_id]}, tz)[entity_id], None

    def _schedule(self, now: datetime) -> None:
        if self._timer_unsub is not None:
            self._timer_unsub()
            self._timer_unsub = None
        if not self._needs or self._stopped:
            return
        tz = now.tzinfo
        assert tz is not None
        midnight = start_of_day(now.date() + timedelta(days=1), tz)
        when = min(now + REFRESH, midnight)
        self._timer_unsub = async_track_point_in_utc_time(
            self.hass, self._at_timer, dt_util.as_utc(when))

    @callback
    def _at_timer(self, _now: datetime) -> None:
        self._timer_unsub = None
        self.hass.async_create_task(self._async_refresh_and_notify(None),
                                    "glance_glow calendar refresh")

    @callback
    def _calendar_changed(self, event: Event[EventStateChangedData]) -> None:
        self.hass.async_create_task(
            self._async_refresh_and_notify([event.data["entity_id"]]),
            "glance_glow calendar refresh")

    async def _async_refresh_and_notify(self, entity_ids: list[str] | None) -> None:
        if await self.async_refresh(entity_ids):
            self.on_change()

    @callback
    def async_stop(self) -> None:
        self._stopped = True
        if self._state_unsub is not None:
            self._state_unsub()
            self._state_unsub = None
        if self._timer_unsub is not None:
            self._timer_unsub()
            self._timer_unsub = None
