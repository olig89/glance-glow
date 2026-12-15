"""The sidebar page's API (websocket commands).

Everyone who can open the page may ``subscribe``: non-admins get the **shelf** only (each alert's
name, state, colours, reason, holds and mode; no entity ids, blocks, lights or actions). Every
other command is for admins (``require_admin``).

The entry's options hold the house as ``House.to_dict()`` (alerts in order, house blocks, the
default snooze). Saving writes the options and sends ``SIGNAL_UPDATE``; the runtime applies them
(without a reload, except to add or remove an alert). Validation is ``core``'s (the catalogue's
``parse_alert`` / ``parse_house_blocks``, errors with field paths such as
``blocks[2].kinds[1].pattern``) plus Home Assistant's own condition and action validation
(``blocks[3].action``). A save that
doesn't validate answers ``{"ok": false, "errors": [{"path", "message"}]}`` and writes nothing.

What only the running house knows (each alert's state and mode, Test, the runtime's block
errors) comes from the runtime (``entry.runtime_data``). While the entry isn't loaded, the
snapshot says ``"running": false`` and ``set_mode`` / ``test`` answer ``not_available``
("Glance Glow isn't running").
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect, async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .adapters.conditions import async_alert_condition_errors, async_validation_error
from .adapters.room_routines import ROOM_ROUTINES, SERVICE_GET_ROOMS, RoomRoutines
from .const import DOMAIN, EVENT_LOGBOOK, SIGNAL_UPDATE, VERSION
from .core.blocks.base import Stage, UnknownBlock
from .core.blocks.light import KIND as LIGHT_KIND
from .core.blocks.light import light_targets, migrate_scales
from .core.blocks.room_routines_light import KIND as ROOM_LIGHT_KIND
from .core.blocks.room_routines_light import room_light_targets
from .core.catalogue import (
    MAX_SNOOZE_MINUTES,
    MIN_SNOOZE_MINUTES,
    Catalogue,
    default_catalogue,
    parse_lights,
)
from .core.model import (
    DEFAULT_LOOKS,
    DEFAULT_SNOOZE_MINUTES,
    NEW_ALERT_MODE,
    Alert,
    AlertState,
    BlockConfig,
    House,
    Look,
    LookSet,
    Mode,
    Shown,
    new_id,
)
from .core.schema import (
    ENTITY,
    OBJECTS,
    FieldError,
    Schema,
    iter_conditions,
    normalise_look,
    to_ha_form,
)
from .core.starting_points import starting_points
from .effects import async_action_errors
from .runtime import GlanceGlowRuntime

_LOGGER = logging.getLogger(__package__)

CATALOGUE_KEY = f"{DOMAIN}_catalogue"
UPDATE_DELAY = 0.5  # seconds: changes within this are sent as one snapshot
HISTORY_DEFAULT_HOURS = 24
HISTORY_MAX_HOURS = 24 * 7
HISTORY_MAX_ROWS = 2000
# The runtime may log an alert's first line just before its device and entities are created.
HISTORY_CREATED_MARGIN = timedelta(minutes=1)
NOT_RUNNING = "Glance Glow isn't running"


def async_register_websocket(hass: HomeAssistant) -> None:
    for command in (
        ws_subscribe,
        ws_catalogue,
        ws_look_capabilities,
        ws_save_alert,
        ws_remove_alert,
        ws_reorder,
        ws_save_house,
        ws_set_mode,
        ws_test,
        ws_try_light,
        ws_history,
    ):
        websocket_api.async_register_command(hass, command)


# ---- what the commands read ------------------------------------------------------------------


def catalogue(hass: HomeAssistant) -> Catalogue:
    """The block catalogue (every kind in ``core/blocks/``). Tests put their own in
    ``hass.data[CATALOGUE_KEY]``."""
    found = hass.data.get(CATALOGUE_KEY)
    if found is None:
        found = hass.data[CATALOGUE_KEY] = default_catalogue()
    return found


def _entry(hass: HomeAssistant) -> ConfigEntry | None:
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False,
                                                include_disabled=False)
    return entries[0] if entries else None


def _house(entry: ConfigEntry) -> House:
    """The stored house, with 0.1's per-block scales as the lights' resting levels (so the page
    shows them, and the next save stores them)."""
    return migrate_scales(House.from_dict(entry.options))[0]


def _runtime(entry: ConfigEntry) -> GlanceGlowRuntime | None:
    """The running house, while the entry is loaded."""
    if entry.state is not ConfigEntryState.LOADED:
        return None
    runtime = getattr(entry, "runtime_data", None)
    return runtime if isinstance(runtime, GlanceGlowRuntime) else None


class _Refused(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _need_entry(hass: HomeAssistant) -> ConfigEntry:
    entry = _entry(hass)
    if entry is None:
        raise _Refused("not_set_up", "Glance Glow isn't set up")
    return entry


def _need_house(entry: ConfigEntry) -> House:
    try:
        return _house(entry)
    except (KeyError, TypeError, ValueError) as err:
        # Never write over settings we can't read: that would lose them.
        raise _Refused("unreadable", f"The stored settings can't be read: {err}") from err


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


# ---- the snapshot ----------------------------------------------------------------------------


def _looks(shown: Shown | None) -> list[dict[str, Any]]:
    """The colours an alert shows now (capped as its outputs send them), even while hidden, so
    the shelf can draw a snoozed alert greyed out in its colour."""
    if shown is None or shown.looks is None:
        return []
    looks = shown.looks.capped(shown.brightness_cap)
    return [{"color": list(look.color), "brightness": look.brightness, "effect": look.effect}
            for look in looks.looks]


def _block_status(cat: Catalogue, blocks: Iterable[BlockConfig]) -> dict[str, Any]:
    """Per block: whether this version knows its kind, and its stored settings' errors."""
    out: dict[str, Any] = {}
    for config in blocks:
        block = cat.build(config)
        out[config.id] = {
            "supported": not isinstance(block, UnknownBlock),
            "errors": [e.to_dict() for e in block.errors],
        }
    return out


def _alert_snapshot(cat: Catalogue, house: House, alert: Alert,
                    runtime: GlanceGlowRuntime | None, admin: bool) -> dict[str, Any]:
    view = runtime.view(alert.id) if runtime is not None else None
    shown = view.shown if view is not None else None
    mode = view.mode if view is not None else (
        runtime.state.alert(alert.id).mode if runtime is not None else None)
    out: dict[str, Any] = {
        "id": alert.id,
        "name": alert.name,
        "state": shown.state.value if shown else None,
        "since": _iso(shown.since) if shown else None,
        "visible": bool(shown and shown.visible),
        "looks": _looks(shown),
        "period": shown.looks.period if shown and shown.looks else None,
        "reason": shown.reason if shown else "",
        "holds": [{"kind": h.kind, "until": _iso(h.until)} for h in shown.holds] if shown else [],
        "mode": mode.value if mode is not None else None,
    }
    if admin:
        out["config"] = alert.to_dict()
        out["blocks"] = _block_status(cat, alert.blocks)
        out["gestures"] = sorted(cat.alert_gestures(alert, house))
        out["errors"] = list(view.errors) if view else []
        out["notes"] = list(view.notes) if view else []
        out["last_action_error"] = view.last_action_error if view else None
        out["held"] = bool(view and view.held)
    return out


def snapshot(hass: HomeAssistant, admin: bool) -> dict[str, Any]:
    """The page's view of the house. ``admin`` False: the shelf only."""
    base: dict[str, Any] = {"version": VERSION, "admin": admin}
    entry = _entry(hass)
    if entry is None:
        return {**base, "set_up": False, "alerts": []}
    try:
        house = _house(entry)
    except (KeyError, TypeError, ValueError) as err:
        return {**base, "set_up": True, "alerts": [],
                "error": f"The stored settings can't be read: {err}" if admin else "unreadable"}
    cat = catalogue(hass)
    runtime = _runtime(entry)
    out = {
        **base,
        "set_up": True,
        "running": runtime is not None,
        "alerts": [_alert_snapshot(cat, house, alert, runtime, admin) for alert in house.alerts],
    }
    if admin:
        out["house"] = {
            "house_blocks": [b.to_dict() for b in house.house_blocks],
            "blocks": _block_status(cat, house.house_blocks),
            "default_snooze_minutes": house.default_snooze_minutes,
            "lights": {light: s.to_dict() for light, s in house.lights.items()},
            # Every light an alert's Light or Room Routines light block uses, in house order
            # (the Lights list).
            "light_targets": list(dict.fromkeys([*light_targets(house),
                                                 *room_light_targets(house)])),
        }
    return out


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/subscribe"})
@callback
def ws_subscribe(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                 msg: dict[str, Any]) -> None:
    """The snapshot now, then again after every change (at most every ``UPDATE_DELAY``).

    The result comes first (empty) and the snapshot as the first event straight after it, as
    Home Assistant's own subscriptions do (the frontend's ``subscribeMessage`` passes events
    only)."""
    admin = bool(connection.user and connection.user.is_admin)
    pending: dict[str, Any] = {"cancel": None}

    @callback
    def _send(_now: Any = None) -> None:
        pending["cancel"] = None
        connection.send_message(websocket_api.event_message(msg["id"], snapshot(hass, admin)))

    @callback
    def _changed() -> None:
        if pending["cancel"] is None:
            pending["cancel"] = async_call_later(hass, UPDATE_DELAY, _send)

    unsub = async_dispatcher_connect(hass, SIGNAL_UPDATE, _changed)

    @callback
    def _unsubscribe() -> None:
        unsub()
        if pending["cancel"]:
            pending["cancel"]()

    connection.subscriptions[msg["id"]] = _unsubscribe
    connection.send_result(msg["id"])
    _send()


# ---- the catalogue ---------------------------------------------------------------------------


PAGE_TIMEOUT = 10  # seconds a page's request waits for Room Routines' rooms


async def _async_room_routines(hass: HomeAssistant, entry: ConfigEntry | None) -> RoomRoutines:
    """Room Routines' rooms, read now (bounded: a page waits at most ``PAGE_TIMEOUT``): the
    runtime's link (its cache refreshed), or a one-off one while the entry isn't loaded. A
    failed read keeps the last known rooms."""
    runtime = _runtime(entry) if entry is not None else None
    rr = runtime.room_routines if runtime is not None else RoomRoutines(hass)
    await rr.async_refresh(timeout=PAGE_TIMEOUT)
    return rr


NEEDS_ROOM_ROUTINES = "Needs Room Routines 0.18.1 or later"


def _room_routines_ready(rr: RoomRoutines) -> str | None:
    """Why no room light can be picked or saved now, or None."""
    if not rr.available:
        return f"{NEEDS_ROOM_ROUTINES}: none is loaded"
    if not rr.answered:
        return "Room Routines hasn't listed its rooms (is it set up?)"
    return None


def _room_routines_down(rr: RoomRoutines) -> bool:
    """Room Routines 0.18 or later is set up but not answering now (reloading, starting):
    not the same as missing or too old."""
    if not rr.present:
        return False
    hass = rr.hass
    return ROOM_ROUTINES not in hass.config.components \
        or hass.services.has_service(ROOM_ROUTINES, SERVICE_GET_ROOMS)


def _with_room_lights(listing: list[dict[str, Any]], cat: Catalogue,
                      rr: RoomRoutines) -> list[dict[str, Any]]:
    """The Room Routines light block's light picker offers only lights Room Routines can hold
    (none, saying why, without it). Filled on a copy of its schema: the catalogue is shared."""
    kind = cat.get(ROOM_LIGHT_KIND)
    if kind is None:
        return listing
    why = _room_routines_ready(rr)
    holdable = tuple(sorted(rr.holdable())) if why is None else ()
    schema = tuple(
        replace(fld, include_entities=holdable,
                description=f"{why}: no light can be picked." if why else fld.description)
        if fld.type == ENTITY and fld.name == "lights" else fld
        for fld in kind.schema)
    form = to_ha_form(schema)
    if why:  # nothing to pick: the field says why and can't be opened
        for field_item in form:
            if field_item["name"] == "lights":
                field_item["disabled"] = True
                field_item["why"] = why
    for item in listing:
        if item["kind"] == ROOM_LIGHT_KIND:
            item["schema"] = form
    return listing


def _room_light_problems(alert: Alert, rr: RoomRoutines,
                         stored: Alert | None) -> tuple[list[FieldError], list[FieldError]]:
    """(errors, warnings). A Room Routines light block's lights must each be holdable; a Light
    block's must be in no Room Routines room (power circuits included). Only what this save
    adds or changes is refused: a light or block already stored that way is a warning (it
    still runs as before, skipped or left out with a repair issue). A Room Routines light block
    saves with a warning while Room Routines is set up but not answering."""
    errors: list[FieldError] = []
    warnings: list[FieldError] = []
    old_blocks = {b.id: b for b in stored.blocks} if stored is not None else {}
    room_lights = rr.room_lights()

    def report(path: str, lights: list[str], old: set[str], message: Callable[[list[str]], str]
               ) -> None:
        if new := [x for x in lights if x not in old]:
            errors.append(FieldError(path, message(new)))
        if kept := [x for x in lights if x in old]:
            warnings.append(FieldError(path, message(kept)))

    for index, block in enumerate(alert.blocks):
        old = old_blocks.get(block.id)
        same_kind = old is not None and old.kind == block.kind
        old_lights = {x for x in (old.settings.get("lights") or ()) if isinstance(x, str)} \
            if same_kind else set()
        lights = [x for x in block.settings.get("lights") or () if isinstance(x, str)]
        path = f"blocks[{index}]"
        if block.kind == ROOM_LIGHT_KIND:
            if (why := _room_routines_ready(rr)) is not None:
                if _room_routines_down(rr) or (same_kind and old.settings == block.settings):
                    warnings.append(FieldError(path, f"{why}: saved without checking its "
                                                     "lights; it shows once Room Routines "
                                                     "answers"))
                else:
                    errors.append(FieldError(path, why))
                continue
            holdable = rr.holdable()
            report(f"{path}.lights", [x for x in lights if x not in holdable], old_lights,
                   lambda xs: f"Room Routines can't hold {', '.join(xs)}: pick lights in a "
                              "Room Routines room (not one that only powers a room's lights)")
        elif block.kind == LIGHT_KIND:
            report(f"{path}.lights", [x for x in lights if x in room_lights], old_lights,
                   lambda xs: f"A Room Routines room controls {', '.join(xs)}: use a Room "
                              "Routines light block for it")
    return errors, warnings


@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/catalogue"})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_catalogue(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                       msg: dict[str, Any]) -> None:
    """Every block kind (stages, scope, title, description, gestures, its ``ha-form`` schema;
    the Room Routines light block's picker limited to the lights Room Routines can hold), the
    states, the default looks and the starting points."""
    cat = catalogue(hass)
    rr = await _async_room_routines(hass, _entry(hass))
    connection.send_result(msg["id"], {
        "kinds": _with_room_lights(cat.listing(), cat, rr),
        "states": [state.value for state in AlertState],
        "modes": [mode.value for mode in Mode],
        "new_alert_mode": NEW_ALERT_MODE.value,
        "default_looks": {state.value: look.to_dict() for state, look in DEFAULT_LOOKS.items()},
        "default_snooze_minutes": DEFAULT_SNOOZE_MINUTES,
        "snooze_minutes": [MIN_SNOOZE_MINUTES, MAX_SNOOZE_MINUTES],
        # Ready-made stacks for a new alert (blocks without ids: save_alert gives them ids).
        "starting_points": starting_points(),
    })


def _entity_ids(schema: Schema, settings: Mapping[str, Any]) -> list[str]:
    """Every entity named in a block's entity fields (lists of objects included)."""
    found: list[str] = []
    for fld in schema:
        value = settings.get(fld.name)
        if fld.type == ENTITY:
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, str) and item not in found:
                    found.append(item)
        elif fld.type == OBJECTS and isinstance(value, list):
            for item in value:
                if isinstance(item, Mapping):
                    found += [e for e in _entity_ids(fld.fields, item) if e not in found]
    return found


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/look_capabilities",
    vol.Required("blocks"): [dict],
})
@websocket_api.require_admin
@callback
def ws_look_capabilities(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                         msg: dict[str, Any]) -> None:
    """What the outputs among ``blocks`` (an alert's, as being edited) offer the look editor:
    per output its kind's ``look_capabilities``, every effect any of them offers, and the house
    settings of every light they name (``lights``: what a look's *Default* attention does
    there; a light with no entry shows the defaults)."""
    cat = catalogue(hass)
    entry = _entry(hass)
    try:
        house = _house(entry) if entry is not None else House()
    except (KeyError, TypeError, ValueError):
        house = House()
    outputs: list[dict[str, Any]] = []
    effects: list[str] = []
    lights: dict[str, Any] = {}
    for raw in msg["blocks"]:
        kind = cat.get(str(raw.get("kind") or ""))
        if kind is None or Stage.OUTPUT not in kind.stages:
            continue
        settings, _ = kind.parse_settings(raw.get("settings") or {})
        states = {}
        for entity_id in _entity_ids(kind.schema, settings):
            if (state := hass.states.get(entity_id)) is not None:
                states[entity_id] = {**state.attributes, "state": state.state}
            if entity_id.startswith("light."):
                lights[entity_id] = house.light(entity_id).to_dict()
        try:
            capabilities = kind.look_capabilities(settings, states)
        except Exception:  # noqa: BLE001 - one block's failure leaves the editor usable
            capabilities = {}
        outputs.append({"block_id": raw.get("id"), "kind": kind.kind,
                        "capabilities": capabilities})
        effects += [e for e in capabilities.get("effects") or () if e not in effects]
    connection.send_result(msg["id"], {"effects": effects, "outputs": outputs, "lights": lights})


# ---- saving ----------------------------------------------------------------------------------


def _with_block_ids(raw_blocks: Any, taken: set[str]) -> Any:
    """New blocks come from the page without an id: give each a stable one."""
    if not isinstance(raw_blocks, list):
        return raw_blocks
    out = []
    for raw in raw_blocks:
        if isinstance(raw, Mapping) and not raw.get("id"):
            block_id = new_id(str(raw.get("kind") or "block"), sorted(taken))
            taken.add(block_id)
            raw = {**raw, "id": block_id}
        out.append(raw)
    return out


def _block_ids(house: House) -> set[str]:
    return {b.id for alert in house.alerts for b in alert.blocks} | \
        {b.id for b in house.house_blocks}


async def _house_block_condition_errors(hass: HomeAssistant, cat: Catalogue,
                                        blocks: Iterable[BlockConfig]) -> list[FieldError]:
    """Home Assistant's own validation of the house blocks' condition fields."""
    errors: list[FieldError] = []
    for index, block in enumerate(blocks):
        kind = cat.get(block.kind)
        if kind is None:
            continue
        for path, conditions in iter_conditions(kind.schema, block.settings):
            if (message := await async_validation_error(hass, conditions)) is not None:
                errors.append(FieldError(f"house_blocks[{index}].{path}", message))
    return errors


def _save(hass: HomeAssistant, entry: ConfigEntry, house: House) -> None:
    hass.config_entries.async_update_entry(entry, options=house.to_dict())
    async_dispatcher_send(hass, SIGNAL_UPDATE)


def _invalid(connection: websocket_api.ActiveConnection, msg: dict[str, Any],
             errors: Iterable[FieldError]) -> None:
    connection.send_result(msg["id"], {"ok": False, "errors": [e.to_dict() for e in errors]})


def _refused(connection: websocket_api.ActiveConnection, msg: dict[str, Any],
             err: _Refused) -> None:
    connection.send_error(msg["id"], err.code, err.message)


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/save_alert",
    vol.Required("alert"): dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_save_alert(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                        msg: dict[str, Any]) -> None:
    """Add an alert (no ``id``: one is made from its name; added last, in log only) or replace
    one. Answers ``{"ok": true, "alert": ..., "warnings": [...]}`` with the alert as stored
    (warnings: room lights the alert already had that can't be shown that way)."""
    try:
        entry = _need_entry(hass)
        house = _need_house(entry)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    cat = catalogue(hass)
    raw = dict(msg["alert"])
    ids = [a.id for a in house.alerts]
    alert_id = str(raw.get("id") or "")
    if not alert_id:
        raw["id"] = new_id(str(raw.get("name") or "alert"), ids)
    elif alert_id not in ids:
        _refused(connection, msg, _Refused("unknown_alert", "That alert no longer exists"))
        return
    raw["blocks"] = _with_block_ids(raw.get("blocks") or [], _block_ids(house))
    stored = house.alert(alert_id) if alert_id else None
    alert, errors = cat.parse_alert(raw)
    warnings: list[FieldError] = []
    if not errors:
        # Home Assistant's own validation (core only checks the shape).
        errors = await async_alert_condition_errors(hass, cat, alert)
        errors += await async_action_errors(hass, cat, alert.blocks)
        # Room lights go through Room Routines, never through a Light block.
        room_errors, warnings = _room_light_problems(
            alert, await _async_room_routines(hass, entry), stored)
        errors += room_errors
    if errors:
        _invalid(connection, msg, errors)
        return
    # Read the options again: another save may have landed while conditions were validated.
    try:
        house = _need_house(entry)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    if alert_id and house.alert(alert_id) is None:
        _refused(connection, msg, _Refused("unknown_alert", "That alert no longer exists"))
        return
    if alert_id:
        alerts = tuple(alert if a.id == alert_id else a for a in house.alerts)
    else:
        alerts = (*house.alerts, alert)
    _save(hass, entry, replace(house, alerts=alerts))
    connection.send_result(msg["id"], {"ok": True, "alert": alert.to_dict(),
                                       "warnings": [w.to_dict() for w in warnings]})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/remove_alert",
    vol.Required("alert_id"): str,
})
@websocket_api.require_admin
@callback
def ws_remove_alert(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                    msg: dict[str, Any]) -> None:
    try:
        entry = _need_entry(hass)
        house = _need_house(entry)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    if house.alert(msg["alert_id"]) is None:
        _refused(connection, msg, _Refused("unknown_alert", "That alert no longer exists"))
        return
    alerts = tuple(a for a in house.alerts if a.id != msg["alert_id"])
    _save(hass, entry, replace(house, alerts=alerts))
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/reorder",
    vol.Required("order"): [str],
})
@websocket_api.require_admin
@callback
def ws_reorder(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
               msg: dict[str, Any]) -> None:
    """The alerts in a new order (the first wins a shared light). ``order`` must name every alert
    once: a list that changed meanwhile is refused (``invalid_order``)."""
    try:
        entry = _need_entry(hass)
        house = _need_house(entry)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    order = msg["order"]
    if sorted(order) != sorted(a.id for a in house.alerts):
        _refused(connection, msg, _Refused(
            "invalid_order", "The list of alerts changed meanwhile; try again"))
        return
    by_id = {a.id: a for a in house.alerts}
    _save(hass, entry, replace(house, alerts=tuple(by_id[i] for i in order)))
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/save_house",
    vol.Required("house_blocks"): [dict],
    vol.Required("default_snooze_minutes"): vol.Any(int, float),
    vol.Optional("lights"): dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_save_house(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                        msg: dict[str, Any]) -> None:
    """The house blocks (used by every alert without a block of their kind), the default
    snooze and, when given, every light's own settings (``lights``: the whole list, orphans
    included; without it the stored list is kept). Error paths: ``house_blocks[0].when``,
    ``default_snooze_minutes``, ``lights[light.x].resting_level``. A light Home Assistant doesn't
    know never blocks the save: it comes back in ``warnings``."""
    try:
        entry = _need_entry(hass)
        house = _need_house(entry)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    cat = catalogue(hass)
    raw_blocks = _with_block_ids(msg["house_blocks"], _block_ids(house))
    try:
        blocks, errors = cat.parse_house_blocks(raw_blocks)
    except (KeyError, TypeError) as err:
        _invalid(connection, msg, [FieldError("house_blocks", f"not a block: {err}")])
        return
    seen: set[str] = set()
    for index, block in enumerate(blocks):
        if block.id in seen:
            errors.append(FieldError(f"house_blocks[{index}]", f"duplicate block id {block.id!r}"))
        seen.add(block.id)
    snooze = msg["default_snooze_minutes"]
    if snooze != int(snooze) or not MIN_SNOOZE_MINUTES <= snooze <= MAX_SNOOZE_MINUTES:
        errors.append(FieldError("default_snooze_minutes",
                                 f"must be {MIN_SNOOZE_MINUTES}-{MAX_SNOOZE_MINUTES} minutes"))
    lights = None
    if "lights" in msg:
        lights, light_errors = parse_lights(msg["lights"])
        errors += light_errors
    if not errors:
        errors = await _house_block_condition_errors(hass, cat, blocks)
        errors += await async_action_errors(hass, cat, blocks, "house_blocks")
    if errors:
        _invalid(connection, msg, errors)
        return
    try:
        house = _need_house(entry)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    changed = replace(house, house_blocks=blocks, default_snooze_minutes=int(snooze))
    if lights is not None:
        changed = replace(changed, lights=lights)
    _save(hass, entry, changed)
    warnings = [FieldError(f"lights[{light}]", "Home Assistant doesn't know this light")
                for light in changed.lights if hass.states.get(light) is None]
    connection.send_result(msg["id"], {"ok": True,
                                       "warnings": [w.to_dict() for w in warnings]})


# ---- the running house -------------------------------------------------------------------------


def _not_available(connection: websocket_api.ActiveConnection, msg: dict[str, Any],
                   message: str = NOT_RUNNING) -> None:
    connection.send_error(msg["id"], "not_available", message)


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/set_mode",
    vol.Required("alert_id"): str,
    vol.Required("mode"): vol.In([mode.value for mode in Mode]),
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_mode(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                      msg: dict[str, Any]) -> None:
    """An alert's mode (off / log only / live). Kept in runtime state: never reloads."""
    try:
        entry = _need_entry(hass)
        house = _need_house(entry)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    if house.alert(msg["alert_id"]) is None:
        _refused(connection, msg, _Refused("unknown_alert", "That alert no longer exists"))
        return
    runtime = _runtime(entry)
    if runtime is None:
        _not_available(connection, msg)
        return
    try:
        await runtime.async_set_mode(msg["alert_id"], Mode(msg["mode"]))
    except KeyError:
        _refused(connection, msg, _Refused("unknown_alert", "That alert no longer exists"))
        return
    connection.send_result(msg["id"], {"ok": True})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/test",
    vol.Required("alert_id"): str,
    vol.Required("state"): vol.In([s.value for s in AlertState if s is not AlertState.OFF]),
    vol.Optional("look"): dict,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_test(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                  msg: dict[str, Any]) -> None:
    """**Test**: show a state's look (``look`` as being edited, else the alert's) on the alert's
    lights for ten seconds, in any mode. A newer test replaces an older one."""
    try:
        entry = _need_entry(hass)
        house = _need_house(entry)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    if house.alert(msg["alert_id"]) is None:
        _refused(connection, msg, _Refused("unknown_alert", "That alert no longer exists"))
        return
    looks = None
    if "look" in msg:
        try:
            looks = LookSet.single(Look.from_dict(normalise_look(msg["look"])))
        except (TypeError, ValueError) as err:
            _invalid(connection, msg, [FieldError("look", str(err))])
            return
    runtime = _runtime(entry)
    if runtime is None:
        _not_available(connection, msg)
        return
    try:
        test = await runtime.async_test(msg["alert_id"], AlertState(msg["state"]), looks)
    except KeyError:
        _refused(connection, msg, _Refused("unknown_alert", "That alert no longer exists"))
        return
    connection.send_result(msg["id"], {"ok": True, "until": test.expires_at.isoformat()})


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/try_light",
    vol.Required("light"): str,
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_try_light(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                       msg: dict[str, Any]) -> None:
    """**Try** on the Lights list: play a light's attention once with its saved settings, then
    back to what it shows. Answers ``{"ok": true, "played": bool}`` (False: its attention is
    none, or it is unavailable). A light a Room Routines room controls is refused
    (``room_routines``): Glance Glow never writes to it."""
    try:
        entry = _need_entry(hass)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    runtime = _runtime(entry)
    driver = runtime.drivers.get("light") if runtime is not None else None
    if runtime is None or driver is None:
        _not_available(connection, msg)
        return
    light = msg["light"]
    if light in runtime.room_routines.room_lights():
        _refused(connection, msg, _Refused(
            "room_routines",
            "A Room Routines room controls this light: Glance Glow never writes to it"))
        return
    played = await driver.async_try(light)
    connection.send_result(msg["id"], {"ok": True, "played": played})


# ---- history -----------------------------------------------------------------------------------


def _alert_entities(hass: HomeAssistant, entry: ConfigEntry,
                    alert_id: str) -> tuple[str | None, list[str], datetime | None]:
    """The alert's device (one per alert), its entities, and when the oldest of them was
    created (None if unknown)."""
    runtime = _runtime(entry)
    device = runtime.device_for(alert_id) if runtime is not None else next(
        (d for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
         if (DOMAIN, alert_id) in d.identifiers), None)
    if device is None:
        return None, [], None
    entities = er.async_entries_for_device(er.async_get(hass), device.id)
    created = [c for c in (getattr(item, "created_at", None) for item in (device, *entities))
               if isinstance(c, datetime)]
    return device.id, [e.entity_id for e in entities], min(created) if created else None


def _alert_log_events(hass: HomeAssistant, alert_id: str, start: datetime,
                      end: datetime) -> list[dict[str, Any]]:
    """The runtime's own logbook lines for one alert (``EVENT_LOGBOOK``, keyed by alert id),
    read from the recorder. Runs in the recorder's executor."""
    from sqlalchemy import select

    from homeassistant.components.recorder.db_schema import EventData, Events, EventTypes
    from homeassistant.components.recorder.util import session_scope

    stmt = (
        select(Events.time_fired_ts, EventData.shared_data)
        .join(EventTypes, Events.event_type_id == EventTypes.event_type_id)
        .outerjoin(EventData, Events.data_id == EventData.data_id)
        .where(EventTypes.event_type == EVENT_LOGBOOK)
        .where(Events.time_fired_ts >= start.timestamp())
        .where(Events.time_fired_ts < end.timestamp())
        .order_by(Events.time_fired_ts.desc())
    )
    out = []
    with session_scope(hass=hass, read_only=True) as session:
        for fired, shared in session.execute(stmt):
            if len(out) >= HISTORY_MAX_ROWS:
                break
            try:
                data = json.loads(shared or "{}")
            except ValueError:
                continue
            if data.get("alert_id") == alert_id:
                out.append({"when": fired, "name": data.get("name"),
                            "message": data.get("message", ""), "kind": data.get("kind")})
    return out


@websocket_api.websocket_command({
    vol.Required("type"): f"{DOMAIN}/history",
    vol.Required("alert_id"): str,
    vol.Optional("hours", default=HISTORY_DEFAULT_HOURS): vol.All(
        vol.Coerce(int), vol.Range(min=1, max=HISTORY_MAX_HOURS)),
})
@websocket_api.require_admin
@websocket_api.async_response
async def ws_history(hass: HomeAssistant, connection: websocket_api.ActiveConnection,
                     msg: dict[str, Any]) -> None:
    """Recent logbook entries of one alert, newest first: the runtime's lines (state changes
    with their reason, presses, actions, block errors) and its entities' own entries; at most
    ``HISTORY_MAX_ROWS``. Never older than the alert's oldest current entity or device, so a
    removed alert's entity id taken over by a new one doesn't bring the old one's lines. A
    failure to read answers ``not_available``."""
    try:
        entry = _need_entry(hass)
        house = _need_house(entry)
    except _Refused as err:
        _refused(connection, msg, err)
        return
    if house.alert(msg["alert_id"]) is None:
        _refused(connection, msg, _Refused("unknown_alert", "That alert no longer exists"))
        return
    if "logbook" not in hass.config.components or "recorder" not in hass.config.components:
        _not_available(connection, msg, "History needs the logbook")
        return
    try:
        entries = await _async_history(hass, entry, msg["alert_id"], msg["hours"])
    except Exception as err:  # noqa: BLE001 - the page says so; the rest of it keeps working
        _LOGGER.warning("Reading the history of %s failed: %s", msg["alert_id"], err)
        _not_available(connection, msg, f"History can't be read right now ({err})")
        return
    connection.send_result(msg["id"], {"entries": entries})


async def _async_history(hass: HomeAssistant, entry: ConfigEntry, alert_id: str,
                         hours: int) -> list[dict[str, Any]]:
    from homeassistant.components.logbook.helpers import async_determine_event_types
    from homeassistant.components.logbook.processor import EventProcessor
    from homeassistant.components.recorder import get_instance

    end = dt_util.utcnow()
    start = end - timedelta(hours=hours)
    device_id, entity_ids, created = _alert_entities(hass, entry, alert_id)
    if created is not None and created - HISTORY_CREATED_MARGIN > start:
        start = created - HISTORY_CREATED_MARGIN
    recorder = get_instance(hass)
    entries = await recorder.async_add_executor_job(_alert_log_events, hass, alert_id, start, end)
    if device_id is not None:
        processor = EventProcessor(
            hass, async_determine_event_types(hass, entity_ids, [device_id]),
            entity_ids, [device_id], timestamp=True, include_entity_name=True)
        seen = {(round(e["when"], 3), e["message"]) for e in entries}
        for row in await recorder.async_add_executor_job(processor.get_events, start, end):
            if (round(row.get("when", 0), 3), row.get("message")) not in seen:
                entries.append(row)
    entries.sort(key=lambda e: e.get("when") or 0, reverse=True)
    return entries[:HISTORY_MAX_ROWS]
