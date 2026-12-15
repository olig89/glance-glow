"""The Room Routines guard (until the link with Room Routines exists).

Glance Glow never writes to a light a Room Routines room controls: no light ever has two writers.
Until Room Routines offers a public API for holds from elsewhere, this reads, **read-only**, which
lights its rooms control from its config entry's options (``options["rooms"][<id>]["lights"]``,
a private layout: a contract test pins it). This is the only place Glance Glow reads another
integration's config; it goes when the link lands.
"""

from __future__ import annotations

from collections.abc import Iterable

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from ..const import DOMAIN

ROOM_ROUTINES = "room_routines"
ISSUE_ID = "room_routines_lights"


def room_routines_lights(hass: HomeAssistant) -> frozenset[str]:
    """Every light some Room Routines room controls; empty when Room Routines isn't loaded."""
    if ROOM_ROUTINES not in hass.config.components:
        return frozenset()
    lights: set[str] = set()
    for entry in hass.config_entries.async_entries(ROOM_ROUTINES):
        if entry.state is not ConfigEntryState.LOADED:
            continue
        rooms = entry.options.get("rooms")
        if not isinstance(rooms, dict):
            continue
        for room in rooms.values():
            room_lights = room.get("lights") if isinstance(room, dict) else None
            if isinstance(room_lights, str):
                room_lights = [room_lights]
            if isinstance(room_lights, (list, tuple)):
                lights.update(str(light) for light in room_lights)
    return frozenset(lights)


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
