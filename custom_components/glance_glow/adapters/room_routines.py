"""Room Routines: the one place Glance Glow talks to Room Routines.

Room Routines (0.18.0 and later) holds room lights for other integrations, the way its own Informs
do: Glance Glow asks, Room Routines stays the only writer to its lights. Its public API (its
``services.yaml`` and README "For other integrations"):

- ``room_routines.inform_start`` (``source``, ``name``, ``lights`` = a look per light, ``flash``,
  ``effect``): one hold per source, a repeat with the same source replaces it, an identical repeat
  does nothing. Refused (``ServiceValidationError``, nothing applied) when a light is in no room or
  only powers a room's lights, and when Room Routines isn't set up.
- ``room_routines.inform_end`` (``source``): the source's lights go back. Fires no event.
- ``room_routines.get_rooms`` (response only): ``{"rooms": {id: {name, area_id, mode, lights,
  can_hold}}, "holds": {source: {name, lights, since, rooms}}}``; ``{"rooms": {}, "holds": {}}``
  when Room Routines isn't set up (no error).
- The event ``room_routines_rooms_changed`` (no data) fires at the end of its setup and after an
  unload.

``RoomRoutines`` (one per config entry, made by the runtime and handed to the drivers) caches the
``get_rooms`` answer. It is refreshed at the first evaluation, on the event, when Room Routines
loads (the component, or its ``inform_start`` service, registered) and on the 15-minute backstop.
**It is never cleared**: an empty answer (Room Routines unloaded or reloading) or a failed call keeps
the last known one.

``room_lights()`` is every light some room controls, for the Light block's guard (Glance Glow never
writes a room light itself). Before any ``get_rooms`` answer, and on Room Routines older than 0.18.0,
it falls back to reading, **read-only**, Room Routines' private options
(``options["rooms"][<id>]["lights"]``, pinned by a contract test), keeping the last set read while
Room Routines is reloading. The fallback goes once the minimum supported Room Routines is 0.18.0.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_COMPONENT_LOADED, EVENT_SERVICE_REGISTERED
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceNotFound, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store

from ..const import DOMAIN

_LOGGER = logging.getLogger(__package__)

ROOM_ROUTINES = "room_routines"
SERVICE_START = "inform_start"
SERVICE_END = "inform_end"
SERVICE_GET_ROOMS = "get_rooms"
EVENT_ROOMS_CHANGED = f"{ROOM_ROUTINES}_rooms_changed"
SOURCE_PREFIX = f"{DOMAIN}."  # every hold Glance Glow starts: glance_glow.<alert id>
CALL_TIMEOUT = 30  # seconds per Room Routines call
STORE_KEY = f"{DOMAIN}.room_routines"  # the last known room lights, for the next start
STORE_VERSION = 1
EMPTY_RECHECK = 300  # seconds: an empty answer after its event, asked again, then believed
# Entry states in which Room Routines may be driving its lights (or about to): the guard reads
# their options while get_rooms hasn't answered.
_NOT_RUNNING = frozenset({ConfigEntryState.NOT_LOADED, ConfigEntryState.SETUP_ERROR,
                          ConfigEntryState.MIGRATION_ERROR})
ISSUE_ID = "room_routines_lights"


def source_for(alert_id: str) -> str:
    """The Room Routines source of an alert's hold (one per alert, a Test included)."""
    return f"{SOURCE_PREFIX}{alert_id}"


# --- what Room Routines answers ---------------------------------------------------------------


def _strings(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(str(v) for v in value)
    return ()


def _by_room(value: Any) -> dict[str, tuple[str, ...]]:
    if not isinstance(value, Mapping):
        return {}
    return {str(room): _strings(lights) for room, lights in value.items()}


@dataclass(frozen=True)
class Room:
    name: str
    area_id: str | None
    mode: str | None  # off / log_only / live
    lights: tuple[str, ...]  # every light the room controls, power circuits included
    can_hold: tuple[str, ...]  # the lights a hold can take (no power circuits)


@dataclass(frozen=True)
class Hold:
    name: str
    lights: tuple[str, ...]
    since: str | None
    rooms: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # room → lights it took


@dataclass(frozen=True)
class RoomsAnswer:
    """A ``get_rooms`` answer, read tolerantly (missing or odd keys are skipped)."""

    rooms: Mapping[str, Room]
    holds: Mapping[str, Hold]

    @classmethod
    def parse(cls, raw: Any) -> RoomsAnswer | None:
        """None when the answer can't be used: not a mapping, or no rooms (Room Routines isn't
        set up, or is reloading)."""
        if not isinstance(raw, Mapping) or not isinstance(raw.get("rooms"), Mapping):
            return None
        rooms: dict[str, Room] = {}
        for room_id, room in raw["rooms"].items():
            if not isinstance(room, Mapping):
                continue
            can_hold = _strings(room.get("can_hold"))
            lights = _strings(room.get("lights")) or can_hold
            rooms[str(room_id)] = Room(
                name=str(room.get("name") or room_id),
                area_id=room.get("area_id") if isinstance(room.get("area_id"), str) else None,
                mode=room.get("mode") if isinstance(room.get("mode"), str) else None,
                lights=lights, can_hold=can_hold)
        if not rooms:
            return None
        holds: dict[str, Hold] = {}
        raw_holds = raw.get("holds")
        for source, hold in (raw_holds.items() if isinstance(raw_holds, Mapping) else ()):
            if not isinstance(hold, Mapping):
                continue
            holds[str(source)] = Hold(
                name=str(hold.get("name") or source), lights=_strings(hold.get("lights")),
                since=hold.get("since") if isinstance(hold.get("since"), str) else None,
                rooms=_by_room(hold.get("rooms")))
        return cls(rooms, holds)


class Outcome(StrEnum):
    OK = "ok"
    REFUSED = "refused"  # Room Routines' own refusal: nothing was applied
    UNAVAILABLE = "unavailable"  # missing, older than 0.18.0, not set up, or not answering


@dataclass(frozen=True)
class HoldResult:
    outcome: Outcome
    reason: str = ""
    rooms: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # inform_start: taken

    @property
    def ok(self) -> bool:
        return self.outcome is Outcome.OK


# --- calling Room Routines ---------------------------------------------------------------------


def _has_holds(hass: HomeAssistant) -> bool:
    return ROOM_ROUTINES in hass.config.components and hass.services.has_service(
        ROOM_ROUTINES, SERVICE_START)


async def _async_get_rooms(hass: HomeAssistant,
                           timeout: float = CALL_TIMEOUT) -> RoomsAnswer | None:
    """Room Routines' rooms and holds, or None (missing, not set up, or failing)."""
    if not hass.services.has_service(ROOM_ROUTINES, SERVICE_GET_ROOMS):
        return None
    try:
        async with asyncio.timeout(timeout):
            raw = await hass.services.async_call(ROOM_ROUTINES, SERVICE_GET_ROOMS, {},
                                                 blocking=True, return_response=True)
    except (HomeAssistantError, vol.Invalid, TimeoutError) as err:
        _LOGGER.debug("room_routines.get_rooms failed: %s", err or type(err).__name__)
        return None
    except Exception:  # noqa: BLE001 - another integration's bug must not stop Glance Glow
        _LOGGER.exception("room_routines.get_rooms failed")
        return None
    return RoomsAnswer.parse(raw)


def _present(hass: HomeAssistant) -> bool:
    """Room Routines is set up here (a config entry in any state)."""
    return bool(hass.config_entries.async_entries(ROOM_ROUTINES))


def _fallback_lights(hass: HomeAssistant) -> frozenset[str] | None:
    """Every light in Room Routines' private options (before 0.18.0, and until the first
    ``get_rooms`` answer), read from entries that are loaded or loading, reloading or
    unloading; None when there is none."""
    lights: set[str] = set()
    loaded = False
    for entry in hass.config_entries.async_entries(ROOM_ROUTINES):
        if entry.state in _NOT_RUNNING:
            continue
        loaded = True
        rooms = entry.options.get("rooms")
        if not isinstance(rooms, dict):
            continue
        for room in rooms.values():
            if isinstance(room, dict):
                lights.update(_strings(room.get("lights")))
    return frozenset(lights) if loaded else None


def room_routines_lights(hass: HomeAssistant) -> frozenset[str]:
    """Every light in Room Routines' private options; empty when it isn't loaded. The Light
    driver's guard until it moves onto ``RoomRoutines.room_lights()``."""
    return _fallback_lights(hass) or frozenset()


class RoomRoutines:
    """Room Routines for one Glance Glow entry: availability, the cached rooms and holds, and
    starting and ending holds. Every call goes through one lock, in order."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._answer: RoomsAnswer | None = None
        # The last known room lights (an answer or the options), kept in a store (the
        # runtime's ``async_load``) so a start while Room Routines is still loading is guarded.
        self._known: frozenset[str] = frozenset()
        self._store: Store[dict[str, Any]] | None = None
        self._lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        self._refresh_pending = False
        self._recheck: CALLBACK_TYPE | None = None
        self.refreshed = False  # a refresh has been tried since the start
        self._stopped = False

    async def async_load(self) -> None:
        """Read the last known room lights (the runtime, at start) and keep them from now on."""
        self._store = Store(self.hass, STORE_VERSION, STORE_KEY)
        try:
            data = await self._store.async_load()
        except Exception:  # noqa: BLE001 - the options and a fresh answer still guard
            _LOGGER.warning("The last known Room Routines lights can't be read", exc_info=True)
            return
        if isinstance(data, Mapping):
            self._known = frozenset(_strings(data.get("room_lights")))

    def _remember(self, lights: frozenset[str]) -> None:
        if lights == self._known:
            return
        self._known = lights
        if self._store is not None:
            self._store.async_delay_save(lambda: {"room_lights": sorted(self._known)}, 1)

    def _check_present(self) -> bool:
        """Room Routines removed (no entry left): its rooms are forgotten."""
        if _present(self.hass):
            return True
        self._answer = None
        self._remember(frozenset())
        return False

    # --- what Room Routines says ----------------------------------------------------------------

    @property
    def available(self) -> bool:
        """Room Routines is loaded and offers holds (0.18.1 or later)."""
        return _has_holds(self.hass)

    @property
    def present(self) -> bool:
        """Room Routines is set up here (an entry in any state, loaded or not yet)."""
        return _present(self.hass)

    @property
    def answered(self) -> bool:
        """A ``get_rooms`` answer is cached (since the start)."""
        return self._check_present() and self._answer is not None

    def rooms(self) -> Mapping[str, Room]:
        return self._answer.rooms if self.answered and self._answer is not None else {}

    def room_lights(self) -> frozenset[str]:
        """Every light some room controls (power circuits included): never to be written by
        Glance Glow itself. Without an answer yet: Room Routines' options (an entry that is
        loaded or loading), else the last known set (kept across Glance Glow's restarts)."""
        if not self._check_present():
            return frozenset()
        if self._answer is not None:
            lights = frozenset(light for room in self._answer.rooms.values()
                               for light in (*room.lights, *room.can_hold))
        else:
            read = _fallback_lights(self.hass)
            lights = read if read is not None else self._known
        self._remember(lights)
        return lights

    def holdable(self) -> frozenset[str]:
        """The lights a hold can take (every room's ``can_hold``); empty before an answer."""
        if not self.answered or self._answer is None:
            return frozenset()
        return frozenset(light for room in self._answer.rooms.values() for light in room.can_hold)

    def holds(self) -> Mapping[str, Hold]:
        """The holds by source, as of the last answer (Glance Glow's and everyone else's)."""
        return self._answer.holds if self.answered and self._answer is not None else {}

    # --- refreshing -----------------------------------------------------------------------------

    async def async_refresh(self, timeout: float = CALL_TIMEOUT) -> bool:
        """Ask ``get_rooms`` again. True when it answered (the cache was replaced); otherwise
        the last known answer stays. ``timeout`` bounds the whole wait (a page's request
        passes a short one)."""
        try:
            async with asyncio.timeout(timeout):
                async with self._lock:
                    return await self._async_refresh_locked(timeout)
        except TimeoutError:
            _LOGGER.debug("Room Routines' rooms not read within %s s", timeout)
            return False

    async def _async_refresh_locked(self, timeout: float = CALL_TIMEOUT) -> bool:
        self.refreshed = True
        answer = await _async_get_rooms(self.hass, timeout)
        if answer is None:
            return False
        self._answer = answer
        self.room_lights()  # remembered for the next start
        return True

    @callback
    def async_listen(self) -> None:
        """Follow Room Routines: refresh on its event and when it loads, then tell listeners."""
        bus = self.hass.bus

        @callback
        def loaded(data: Mapping[str, Any]) -> bool:
            return data.get("component") == ROOM_ROUTINES

        @callback
        def registered(data: Mapping[str, Any]) -> bool:
            return (data.get("domain") == ROOM_ROUTINES
                    and data.get("service") in (SERVICE_START, SERVICE_GET_ROOMS))

        self._unsubs += [
            bus.async_listen(EVENT_ROOMS_CHANGED, self._changed),
            bus.async_listen(EVENT_COMPONENT_LOADED, self._changed, event_filter=loaded),
            bus.async_listen(EVENT_SERVICE_REGISTERED, self._changed, event_filter=registered),
        ]

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """``listener()`` after each refresh Room Routines caused (its event, it loading)."""
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    @callback
    def _changed(self, _event: Event) -> None:
        if self._stopped or self._refresh_pending:
            return  # one refresh for events that arrive together
        self._refresh_pending = True
        self.hass.async_create_task(self._async_refresh_and_tell(),
                                    f"{DOMAIN} room routines refresh", eager_start=False)

    async def _async_refresh_and_tell(self) -> None:
        self._refresh_pending = False
        if self._stopped:
            return
        answered = await self.async_refresh()
        if self._stopped:
            return
        self._cancel_recheck()
        if not answered and self._answer is not None \
                and self.hass.services.has_service(ROOM_ROUTINES, SERVICE_GET_ROOMS):
            # Empty after its event: reloading, or its rooms are gone. Ask again later; still
            # empty then, the cached rooms and holds are dropped (the guard keeps the options,
            # or the last known lights).
            self._recheck = async_call_later(self.hass, EMPTY_RECHECK, self._recheck_empty)
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("A Room Routines listener failed")

    def _cancel_recheck(self) -> None:
        if self._recheck is not None:
            self._recheck()
            self._recheck = None

    @callback
    def _recheck_empty(self, _now: Any) -> None:
        self._recheck = None
        if not self._stopped:
            self.hass.async_create_task(self._async_recheck_empty(),
                                        f"{DOMAIN} room routines recheck", eager_start=False)

    async def _async_recheck_empty(self) -> None:
        if not await self.async_refresh() and not self._stopped:
            _LOGGER.debug("Room Routines still lists no rooms: forgetting the cached ones")
            self._answer = None
            for listener in list(self._listeners):
                listener()

    @callback
    def async_stop(self) -> None:
        self._stopped = True
        self._cancel_recheck()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._listeners.clear()

    # --- holds ----------------------------------------------------------------------------------

    async def async_start(self, source: str, lights: Mapping[str, Mapping[str, Any]], *,
                          name: str | None = None, flash: bool = False,
                          effect: str | None = None) -> HoldResult:
        """Start or replace the source's hold: a look per light (``brightness_pct``,
        ``color_temp_kelvin``, ``rgb_color``). Room Routines does nothing for an unchanged
        repeat, and flashes (with ``flash``) only when the hold starts or its lights or looks
        change."""
        data: dict[str, Any] = {"source": source,
                                "lights": {light: dict(look) for light, look in lights.items()}}
        if name:
            data["name"] = name
        if flash:
            data["flash"] = True
        if effect:
            data["effect"] = effect
        async with self._lock:
            if not self.available:
                return HoldResult(Outcome.UNAVAILABLE, "Room Routines 0.18.1 or later isn't loaded")
            try:
                async with asyncio.timeout(CALL_TIMEOUT):
                    response = await self.hass.services.async_call(
                        ROOM_ROUTINES, SERVICE_START, data, blocking=True, return_response=True)
            except ServiceNotFound as err:
                return HoldResult(Outcome.UNAVAILABLE, str(err))
            except ServiceValidationError as err:
                # Room Routines refuses lights it can't hold, and also any call while it isn't
                # set up: an empty get_rooms tells the second apart.
                if not await self._async_refresh_locked():
                    return HoldResult(Outcome.UNAVAILABLE, str(err))
                _LOGGER.debug("Room Routines refused %s: %s", source, err)
                return HoldResult(Outcome.REFUSED, str(err))
            except vol.Invalid as err:  # its schema refused the data: nothing was applied
                _LOGGER.debug("Room Routines refused %s's data: %s", source, err)
                return HoldResult(Outcome.REFUSED, str(err))
            except (HomeAssistantError, TimeoutError) as err:
                return HoldResult(Outcome.UNAVAILABLE, str(err) or type(err).__name__)
            except Exception as err:  # noqa: BLE001 - another integration's bug
                _LOGGER.exception("room_routines.inform_start failed")
                return HoldResult(Outcome.UNAVAILABLE, str(err) or type(err).__name__)
        rooms = response.get("rooms") if isinstance(response, Mapping) else None
        return HoldResult(Outcome.OK, rooms=_by_room(rooms))

    async def async_end(self, source: str) -> HoldResult:
        """End the source's hold (its lights go back). An unknown source is not an error."""
        async with self._lock:
            if not self.available:
                return HoldResult(Outcome.UNAVAILABLE, "Room Routines 0.18.1 or later isn't loaded")
            return await _async_end(self.hass, source)


async def _async_end(hass: HomeAssistant, source: str) -> HoldResult:
    try:
        async with asyncio.timeout(CALL_TIMEOUT):
            await hass.services.async_call(ROOM_ROUTINES, SERVICE_END, {"source": source},
                                           blocking=True)
    except vol.Invalid as err:
        return HoldResult(Outcome.REFUSED, str(err))
    except (HomeAssistantError, TimeoutError) as err:
        # inform_end refuses nothing but a Room Routines that isn't set up.
        return HoldResult(Outcome.UNAVAILABLE, str(err) or type(err).__name__)
    except Exception as err:  # noqa: BLE001
        _LOGGER.exception("room_routines.inform_end failed")
        return HoldResult(Outcome.UNAVAILABLE, str(err) or type(err).__name__)
    return HoldResult(Outcome.OK)


async def async_end_all_holds(hass: HomeAssistant) -> int:
    """End every hold Glance Glow started (the integration is removed or disabled). Returns how
    many were ended. If Room Routines is down they stay, and the log says to end them on its
    page."""
    if ROOM_ROUTINES not in hass.config.components:
        return 0
    answer = await _async_get_rooms(hass)
    if answer is None:
        _LOGGER.warning("Room Routines isn't answering: any holds Glance Glow started stay until "
                        "they are ended on Room Routines' page")
        return 0
    ended = 0
    for source in sorted(s for s in answer.holds if s.startswith(SOURCE_PREFIX)):
        result = await _async_end(hass, source)
        if result.ok:
            ended += 1
        else:
            _LOGGER.warning("Couldn't end the Room Routines hold %s (end it on Room Routines' "
                            "page): %s", source, result.reason)
    return ended


# Every repair issue about Room Routines (the guard's, and per alert: needed, not holdable).
ISSUE_PREFIXES = (ISSUE_ID, "room_routines_needed_", "room_routines_not_holdable_")


def delete_stale_issues(hass: HomeAssistant, prefixes: Iterable[str] = ISSUE_PREFIXES,
                        keep: Iterable[str] = ()) -> None:
    """Delete Glance Glow's repair issues whose id starts with one of ``prefixes``, except
    ``keep`` (issues a previous run left: a deleted alert's, or the integration's on removal)."""
    prefixes, keep = tuple(prefixes), set(keep)
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN and issue_id.startswith(prefixes) and issue_id not in keep:
            ir.async_delete_issue(hass, DOMAIN, issue_id)


def update_issue(hass: HomeAssistant, guarded: Iterable[str]) -> None:
    """A repair issue naming the lights Glance Glow won't drive; deleted once none are left."""
    lights = sorted(set(guarded))
    if not lights:
        ir.async_delete_issue(hass, DOMAIN, ISSUE_ID)
        return
    ir.async_create_issue(
        hass, DOMAIN, ISSUE_ID, is_fixable=False, is_persistent=False,
        severity=ir.IssueSeverity.WARNING, translation_key=ISSUE_ID,
        translation_placeholders={"lights": ", ".join(lights)})
