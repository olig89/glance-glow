"""A fake Room Routines 0.18.0 for the Home Assistant layer tests.

Its three actions and its event, as Room Routines' own ``services.yaml`` and README "For other
integrations" describe them; the schemas are copied from its ``__init__.py`` and the hold rules
from its ``House.start_hold`` / ``end_hold`` / ``hold_status``. If Room Routines changes any of
this, the fake (and ``adapters/room_routines.py``) must follow.

Holds live in memory. What a real Room Routines would do to the lights is recorded instead:
``commands`` (a hold changed, so its lights were sent to) and ``flashes`` (a hold flashed).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from pytest_homeassistant_custom_component.common import MockConfigEntry

DOMAIN = "room_routines"
EVENT_ROOMS_CHANGED = f"{DOMAIN}_rooms_changed"

# --- copied from Room Routines 0.18.0 (custom_components/room_routines/__init__.py) ---
HOLD_LOOK_SCHEMA = vol.Schema(
    {
        vol.Optional("on", default=True): cv.boolean,
        vol.Optional("brightness_pct"): vol.All(vol.Coerce(float), vol.Range(min=0, max=100)),
        vol.Optional("color_temp_kelvin"): vol.All(vol.Coerce(int), vol.Range(min=1000, max=20000)),
        vol.Optional("rgb_color"): vol.All(vol.ExactSequence((cv.byte, cv.byte, cv.byte)),
                                           vol.Coerce(tuple)),
    }
)
SOURCE_SCHEMA = vol.All(cv.string, vol.Strip, vol.Length(min=1, max=200))
INFORM_START_SCHEMA = vol.Schema(
    {
        vol.Required("source"): SOURCE_SCHEMA,
        vol.Optional("name"): cv.string,
        vol.Required("lights"): vol.All({cv.entity_id: vol.Any(None, HOLD_LOOK_SCHEMA)},
                                        vol.Length(min=1)),
        vol.Optional("flash", default=False): cv.boolean,
        vol.Optional("effect"): vol.Any(None, cv.string),
    }
)
INFORM_END_SCHEMA = vol.Schema({vol.Required("source"): SOURCE_SCHEMA})
# ---


def room(name: str, lights: Iterable[str], power: Iterable[str] = (), mode: str = "live",
         area_id: str | None = None) -> dict[str, Any]:
    """A room as ``get_rooms`` lists it: ``power`` lights are power circuits (not ``can_hold``)."""
    lights, power = list(lights), set(power)
    return {"name": name, "area_id": area_id or name.lower(), "mode": mode,
            "lights": lights, "can_hold": [light for light in lights if light not in power]}


class FakeRoomRoutines:
    def __init__(self, hass: HomeAssistant, rooms: Mapping[str, Mapping[str, Any]],
                 *, set_up: bool = True) -> None:
        self.hass = hass
        self.rooms: dict[str, dict[str, Any]] = {k: dict(v) for k, v in rooms.items()}
        self.set_up = set_up
        self.holds: dict[str, dict[str, Any]] = {}  # source → its row, first started first
        self.calls: list[tuple[str, dict[str, Any]]] = []  # (service, validated data)
        self.commands: list[str] = []  # sources whose hold changed (lights sent to)
        self.flashes: list[str] = []
        self.ticks = 0  # stands in for "since"
        self.attempts = 0  # every inform_start / inform_end call, even refused or failed
        hass.services.async_register(DOMAIN, "inform_start", self._inform_start,
                                     schema=INFORM_START_SCHEMA,
                                     supports_response=SupportsResponse.OPTIONAL)
        hass.services.async_register(DOMAIN, "inform_end", self._inform_end,
                                     schema=INFORM_END_SCHEMA)
        hass.services.async_register(DOMAIN, "get_rooms", self._get_rooms,
                                     schema=vol.Schema({}),
                                     supports_response=SupportsResponse.ONLY)
        hass.config.components.add(DOMAIN)
        # Its config entry, whose private options also list each room's lights.
        self.entry = MockConfigEntry(domain=DOMAIN, options=self._options(),
                                     state=ConfigEntryState.LOADED if set_up
                                     else ConfigEntryState.NOT_LOADED)
        self.entry.add_to_hass(hass)

    def _options(self) -> dict[str, Any]:
        return {"rooms": {k: {"name": v["name"], "lights": list(v["lights"])}
                          for k, v in self.rooms.items()}}

    # --- the test's levers ------------------------------------------------------------------

    def unload(self) -> None:
        """Its entry unloads: get_rooms answers nothing, the actions refuse; the event fires."""
        self.set_up = False
        self.entry.mock_state(self.hass, ConfigEntryState.NOT_LOADED)
        self.hass.bus.async_fire(EVENT_ROOMS_CHANGED)

    def load(self, rooms: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        """Its entry sets up again (a reload), with the holds it stored; the event fires."""
        if rooms is not None:
            self.rooms = {k: dict(v) for k, v in rooms.items()}
        self.set_up = True
        self.entry.mock_state(self.hass, ConfigEntryState.LOADED)
        self.hass.config_entries.async_update_entry(self.entry, options=self._options())
        self.hass.bus.async_fire(EVENT_ROOMS_CHANGED)

    def end_on_page(self, source: str) -> None:
        """An administrator ends a hold from the room's card (no event)."""
        self.holds.pop(source, None)

    # --- the actions --------------------------------------------------------------------------

    def _check_set_up(self) -> None:
        if not self.set_up:
            raise ServiceValidationError("Room Routines isn't set up (or is reloading)")

    def _holdable(self, light: str) -> tuple[list[str], list[str]]:
        rooms, circuits = [], []
        for room_id, row in self.rooms.items():
            if light in row["can_hold"]:
                rooms.append(room_id)
            elif light in row["lights"]:
                circuits.append(room_id)
        return rooms, circuits

    def _held_by_room(self, source: str) -> dict[str, list[str]]:
        """Which lights each room gave this source: the first started hold keeps a light."""
        out: dict[str, list[str]] = {}
        for room_id, row in self.rooms.items():
            taken: dict[str, str] = {}
            for src, hold in self.holds.items():
                for light in hold["lights"]:
                    if light in row["can_hold"]:
                        taken.setdefault(light, src)
            lights = [light for light, src in taken.items() if src == source]
            if lights:
                out[room_id] = lights
        return out

    async def _inform_start(self, call: ServiceCall) -> ServiceResponse:
        self.attempts += 1
        self._check_set_up()
        self.calls.append(("inform_start", dict(call.data)))
        lights = {light: dict(HOLD_LOOK_SCHEMA(look or {}))
                  for light, look in call.data["lights"].items()}
        nowhere, circuits = [], []
        for light in lights:
            rooms, powering = self._holdable(light)
            if not rooms:
                (circuits if powering else nowhere).append(light)
        if nowhere:
            raise ServiceValidationError(
                f"{', '.join(sorted(nowhere))} {'is' if len(nowhere) == 1 else 'are'} in no Room "
                "Routines room: switch it directly")
        if circuits:
            raise ServiceValidationError(
                f"{', '.join(sorted(circuits))} only powers a room's lights: it can't be held")
        source = call.data["source"]
        old = self.holds.get(source)
        self.ticks += 1
        row = {
            "name": (call.data.get("name") or "").strip() or (old["name"] if old else source),
            "lights": lights,
            "flash": bool(call.data["flash"]),
            "effect": (call.data.get("effect") or "").strip() or None,
            "since": old["since"] if old else f"2026-12-15T12:00:{self.ticks:02d}+02:00",
        }
        if old != row:
            self.holds[source] = row
            self.commands.append(source)
            # Flash (if asked) when the hold starts, or when its lights or looks change.
            if row["flash"] and (old is None or old["lights"] != row["lights"]):
                self.flashes.append(source)
        taken = self._held_by_room(source)
        return {"rooms": taken} if call.return_response else None

    async def _inform_end(self, call: ServiceCall) -> None:
        self.attempts += 1
        self._check_set_up()
        self.calls.append(("inform_end", dict(call.data)))
        if self.holds.pop(call.data["source"], None) is not None:
            self.commands.append(call.data["source"])

    async def _get_rooms(self, call: ServiceCall) -> ServiceResponse:
        if not self.set_up:
            return {"rooms": {}, "holds": {}}
        return {
            "rooms": {k: dict(v) for k, v in self.rooms.items()},
            "holds": {source: {"name": h["name"], "lights": list(h["lights"]),
                               "since": h["since"], "rooms": self._held_by_room(source)}
                      for source, h in self.holds.items()},
        }
