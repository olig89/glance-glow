"""The Home Assistant runtime: one per config entry (``entry.runtime_data``).

It builds the house from the entry's options, keeps ``RuntimeState`` in a ``Store``, runs the
engine (on changes, at the engine's next-run time, and every 15 minutes as a backstop), hands the
decisions to the output drivers, carries out effects, and tells listeners (entities, the page)
what changed.

Order at start: restore the stored runtime state, build the house, start the adapters (so the
first evaluation has answers), then, **once Home Assistant has started** (other integrations'
entities, calendars above all, are loaded by then), fetch the calendars and Room Routines' rooms
(each bounded) and run the first evaluation with ``restart`` (catch-up, no flashes). Until then nothing is evaluated: a light keeps
what it showed before the restart.

Options changes don't reload: the house is rebuilt in place, keeping runtime state and the
drivers' last-sent looks. Only adding or removing an alert reloads the entry (its entities and
device come or go); the evaluation after that reload follows the restart rules.

Public API for the rest of the integration (entities, actions, websocket):

- ``house``, ``catalogue``, ``state`` (the ``RuntimeState``), ``view(alert_id)`` → ``AlertView``;
- ``async_add_listener(callback)``: ``callback(changed_alert_ids)`` after an evaluation that
  changed something (``SIGNAL_UPDATE`` is sent too, for the page);
- ``async_request_evaluation()``; ``async_press(alert_id, gesture, data)``;
  ``async_set_mode(alert_id, mode)``; ``async_test(alert_id, state, looks)``.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    CoreState,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
)
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .adapters.calendar import CalendarAdapter
from .adapters.conditions import ConditionAdapter
from .adapters.room_routines import RoomRoutines
from .const import (
    BACKSTOP_INTERVAL_MINUTES,
    DOMAIN,
    EVENT_LOGBOOK,
    SAVE_DELAY,
    SIGNAL_UPDATE,
    STORE_KEY,
    STORE_VERSION,
    TEST_SECONDS,
    alert_id_of,
    unique_id,
)
from .core.blocks.light import migrate_scales
from .core.catalogue import Catalogue, default_catalogue
from .core.engine import AlertResult, Engine, EngineInput, EngineResult
from .core.model import (
    Alert,
    AlertState,
    BlockConfig,
    CalendarEvent,
    ConditionAnswer,
    Flash,
    House,
    Log,
    LookSet,
    Mode,
    Press,
    RunAction,
    Shown,
    TestOverride,
    lights_from_dict,
)
from .core.state import RuntimeState
from .drivers import OutputDriver, driver_classes
from .effects import ActionRunner, configured_action_keys, describe_actions

_LOGGER = logging.getLogger(__package__)

Listener = Callable[[frozenset[str]], None]

BLOCK_ERROR_LINE = "A block has a problem; details on the Glance Glow page"

# Raw event types of common buttons → gestures, besides the exact gesture names. For each gesture
# the first type in its list that the event entity offers (its ``event_types``) counts, and only
# that one: a button that sends ``initial_press`` and then ``short_release`` for one press is one
# press, and a long press that also sends ``repeat`` and ``long_release`` is one long press.
# An entity without ``event_types`` counts the exact names and the release events.
GESTURE_EVENT_TYPES: dict[str, tuple[str, ...]] = {
    "press": ("press", "short_release", "initial_press"),
    "long_press": ("long_press", "long_release", "repeat"),
}
_ONCE_PER_GESTURE = frozenset({"press", "short_release", "long_press", "long_release"})


def gesture_for(event_type: Any, event_types: Any) -> str | None:
    """The gesture a button's event type means (see ``GESTURE_EVENT_TYPES``), or None."""
    if not isinstance(event_type, str):
        return None
    offered = {str(t) for t in event_types} if isinstance(event_types, (list, tuple)) else None
    for gesture, types in GESTURE_EVENT_TYPES.items():
        if event_type not in types:
            continue
        if offered is None:
            return gesture if event_type in _ONCE_PER_GESTURE else None
        chosen = next((t for t in types if t in offered), None)
        return gesture if chosen == event_type else None
    return event_type  # any other gesture a block may offer, by its exact name


def now() -> datetime:
    """The one clock of the HA layer (frozen in tests): aware, in Home Assistant's time zone."""
    return dt_util.now()


def house_from_options(options: Mapping[str, Any], log_migration: bool = False) -> House:
    """The house as stored in the entry's options. Settings stay as stored: the catalogue
    validates each block when it builds it (a block that no longer validates is reported and
    skipped, never a failed setup). An alert that doesn't parse at all is skipped and logged.
    0.1's per-block brightness scales become the lights' resting levels (``migrate_scales``;
    stored at the next save); ``log_migration`` logs the lights two blocks disagreed on."""
    alerts: list[Alert] = []
    for raw in options.get("alerts") or ():
        try:
            alerts.append(Alert.from_dict(raw))
        except Exception:  # noqa: BLE001 - one bad alert must not stop the others
            _LOGGER.error("Skipping an alert that can't be read: %s", raw, exc_info=True)
    blocks: list[BlockConfig] = []
    for raw in options.get("house_blocks") or ():
        try:
            blocks.append(BlockConfig.from_dict(raw))
        except Exception:  # noqa: BLE001
            _LOGGER.error("Skipping a house block that can't be read: %s", raw, exc_info=True)
    snooze = House().default_snooze_minutes
    try:
        snooze = int(options.get("default_snooze_minutes", snooze))
    except (TypeError, ValueError):
        _LOGGER.error("Ignoring an unreadable default snooze length")
    house = House(alerts=tuple(alerts), house_blocks=tuple(blocks), default_snooze_minutes=snooze,
                  lights=lights_from_dict(options.get("lights")))
    house, warnings = migrate_scales(house)
    if log_migration:
        for warning in warnings:
            _LOGGER.warning(warning)
    return house


@dataclass(frozen=True)
class AlertView:
    """What entities and the page show for one alert."""

    alert: Alert
    mode: Mode
    shown: Shown
    errors: tuple[str, ...] = ()  # block errors (and conditions that no longer validate)
    notes: tuple[str, ...] = ()
    last_action_error: str | None = None
    held: bool = False


@dataclass
class _AlertExtra:
    last_action_error: str | None = None
    logged_errors: set[str] = field(default_factory=set)


class GlanceGlowRuntime:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry,
                 catalogue: Catalogue | None = None,
                 drivers: Mapping[str, type[OutputDriver]] | None = None) -> None:
        self.hass = hass
        self.entry = entry
        self.catalogue = catalogue or default_catalogue()
        self.engine = Engine(self.catalogue)
        self.house = house_from_options(entry.options, log_migration=True)
        self.state = RuntimeState()
        self.results: dict[str, AlertResult] = {}
        # The one link with Room Routines (its rooms, and holds on their lights), for the drivers.
        self.room_routines = RoomRoutines(hass)
        self.drivers: dict[str, OutputDriver] = {
            kind: cls(hass) for kind, cls in (drivers if drivers is not None
                                              else driver_classes()).items()}
        for driver in self.drivers.values():
            driver.request_evaluation = self.async_request_evaluation
            driver.attach(self.room_routines)
            driver.house_lights = lambda: self.house.lights
            driver.alert_name = self._alert_name
        self.actions = ActionRunner(hass)
        # Inputs from Home Assistant, kept by the adapters (from async_start).
        self.conditions: dict[str, ConditionAnswer] = {}
        self.calendars: dict[str, tuple[CalendarEvent, ...]] = {}
        self.calendar_status: dict[str, str] = {}
        self.adapter_errors: dict[str, tuple[str, ...]] = {}  # alert id -> problems
        self.condition_adapter: ConditionAdapter | None = None
        self.calendar_adapter: CalendarAdapter | None = None
        self.tests: dict[str, TestOverride] = {}
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, STORE_KEY)
        self._can_save = True
        self._saved: RuntimeState | None = None  # the state last handed to the store
        self._restart = True  # the first evaluation after a start
        self._ready = False  # the first evaluation may run (Home Assistant has started)
        self._started_unsub: CALLBACK_TYPE | None = None
        self._lock = asyncio.Lock()
        self._requested = False
        self._stopped = False
        self._next_run_unsub: CALLBACK_TYPE | None = None
        self._buttons_unsub: CALLBACK_TYPE | None = None
        self._buttons: dict[str, list[str]] = {}  # button entity -> alert ids
        self._unsubs: list[CALLBACK_TYPE] = []
        self._listeners: list[Listener] = []
        self._extra: dict[str, _AlertExtra] = {}
        self._views: dict[str, AlertView] = {}

    # --- start and stop ------------------------------------------------------------------------

    async def async_start(self) -> None:
        await self._async_restore()
        await self.room_routines.async_load()  # the last known room lights, for the guard
        self._prune_runtime()
        await self._async_remove_stale_entities()
        await self._async_start_adapters()
        self._subscribe_buttons()
        self.room_routines.async_listen()
        self._unsubs.append(self.room_routines.async_add_listener(self.async_request_evaluation))
        self._unsubs.append(async_track_time_interval(
            self.hass, self._backstop, timedelta(minutes=BACKSTOP_INTERVAL_MINUTES),
            name=f"{DOMAIN} backstop"))
        if self.hass.state is CoreState.running:
            await self._async_first_evaluation(fetch=False)  # the adapters just fetched
        else:
            self._started_unsub = async_at_started(self.hass, self._at_started)

    @callback
    def _at_started(self, _hass: HomeAssistant) -> None:
        self._started_unsub = None
        self.entry.async_create_task(self.hass, self._async_first_evaluation(fetch=True),
                                     f"{DOMAIN} first evaluation")

    async def _async_first_evaluation(self, fetch: bool) -> None:
        """After Home Assistant has started: calendars fetched (each call bounded), then the
        restart evaluation."""
        if self._stopped:
            return
        if fetch and self.calendar_adapter is not None:
            await self.calendar_adapter.async_refresh()
        # Room Routines may have loaded after this entry: read its rooms now (each call bounded).
        await self.room_routines.async_refresh()
        if self._stopped:
            return
        self._ready = True
        await self.async_evaluate()

    async def async_stop(self) -> None:
        async with self._lock:
            self._stopped = True
            if self._started_unsub is not None:
                self._started_unsub()
                self._started_unsub = None
            for unsub in self._unsubs:
                unsub()
            self._unsubs.clear()
            self._cancel_next_run()
            if self._buttons_unsub is not None:
                self._buttons_unsub()
                self._buttons_unsub = None
            await self._async_stop_adapters()
            for driver in self.drivers.values():
                await driver.async_stop()
            self.room_routines.async_stop()
            await self.actions.async_stop()
            if self._can_save and self.state.writable:
                await self._store.async_save(self.state.to_dict())

    async def _async_restore(self) -> None:
        try:
            stored = await self._store.async_load()
        except Exception:  # noqa: BLE001 - a broken store must not fail setup
            _LOGGER.error("Stored runtime state can't be read; starting fresh", exc_info=True)
            return
        try:
            self.state = RuntimeState.from_dict(stored)
        except Exception:  # noqa: BLE001
            _LOGGER.error("Stored runtime state can't be used; running from memory and leaving "
                          "it untouched", exc_info=True)
            self._can_save = False
            return
        self._saved = self.state if stored else None
        if not self.state.writable:
            _LOGGER.warning("Runtime state was written by a newer version of Glance Glow; "
                            "running from memory and leaving it untouched")

    def _prune_runtime(self) -> None:
        """Removing an alert removes its runtime state (block slices go with their blocks: the
        engine keeps only slices of blocks that exist)."""
        known = {alert.id for alert in self.house.alerts}
        for alert_id in [a for a in self.state.alerts if a not in known]:
            self.state = self.state.without_alert(alert_id)
        self._extra = {k: v for k, v in self._extra.items() if k in known}
        self.tests = {k: v for k, v in self.tests.items() if k in known}

    async def _async_remove_stale_entities(self) -> None:
        """Devices and entities of alerts that no longer exist."""
        known = {alert.id for alert in self.house.alerts}
        dev_reg = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(dev_reg, self.entry.entry_id):
            ids = {ident for domain, ident in device.identifiers if domain == DOMAIN}
            if ids and not ids & known:
                dev_reg.async_remove_device(device.id)  # an alert's device is ours alone
        ent_reg = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(ent_reg, self.entry.entry_id):
            if alert_id_of(entity.unique_id) not in known:
                ent_reg.async_remove(entity.entity_id)

    async def _async_start_adapters(self) -> None:
        """Subscribe to what the house needs (conditions, calendars) and get first answers,
        before the first evaluation."""
        self.condition_adapter = ConditionAdapter(self.hass, self.async_request_evaluation)
        self.calendar_adapter = CalendarAdapter(self.hass, self.async_request_evaluation)
        # The adapters keep these up to date in place; every evaluation reads a copy.
        self.conditions = self.condition_adapter.answers
        self.calendars = self.calendar_adapter.events
        self.calendar_status = self.calendar_adapter.status
        await self._async_update_adapters()

    async def _async_stop_adapters(self) -> None:
        if self.condition_adapter is not None:
            self.condition_adapter.async_stop()
        if self.calendar_adapter is not None:
            self.calendar_adapter.async_stop()

    async def _async_update_adapters(self) -> None:
        """The house changed: subscribe to what it needs now (from settings alone)."""
        if self.condition_adapter is None or self.calendar_adapter is None:
            return
        needs = self.engine.needs(self.house)
        await self.condition_adapter.async_set_needs(needs.conditions)
        await self.calendar_adapter.async_set_needs(needs.calendars)
        by_block = self.condition_adapter.errors_by_block()
        self.adapter_errors = {
            alert.id: tuple(message for block in self.catalogue.effective_blocks(alert, self.house)
                            for message in by_block.get(block.id, ()))
            for alert in self.house.alerts}

    # --- options -------------------------------------------------------------------------------

    def needs_reload(self, options: Mapping[str, Any]) -> bool:
        """Adding or removing an alert reloads (its entities and device come or go)."""
        new_ids = {a.id for a in house_from_options(options).alerts}
        return new_ids != {a.id for a in self.house.alerts}

    async def async_apply_options(self, options: Mapping[str, Any]) -> None:
        """Rebuild the house in place: runtime state and the drivers' caches are kept. Under the
        runtime's lock, so no evaluation or press sees a half-built house."""
        async with self._lock:
            if self._stopped:
                return
            self.house = house_from_options(options, log_migration=True)
            self._prune_runtime()
            await self.actions.async_prune(configured_action_keys(self.catalogue, self.house))
            await self._async_update_adapters()
            self._subscribe_buttons()
            self._rename_devices()
            self._requested = False
            await self._async_evaluate_locked(None)

    def device_for(self, alert_id: str) -> dr.DeviceEntry | None:
        """The alert's device (one per alert), if it has been created."""
        return next((device for device in dr.async_entries_for_config_entry(
            dr.async_get(self.hass), self.entry.entry_id)
            if (DOMAIN, alert_id) in device.identifiers), None)

    def _rename_devices(self) -> None:
        """A renamed alert renames its device (a name the user gave it stays)."""
        dev_reg = dr.async_get(self.hass)
        for alert in self.house.alerts:
            device = self.device_for(alert.id)
            if device is not None and device.name != alert.name:
                dev_reg.async_update_device(device.id, name=alert.name)

    # --- buttons (event entities) --------------------------------------------------------------

    def _subscribe_buttons(self) -> None:
        if self._buttons_unsub is not None:
            self._buttons_unsub()
            self._buttons_unsub = None
        self._buttons = {}
        for alert in self.house.alerts:
            if alert.button:
                self._buttons.setdefault(alert.button, []).append(alert.id)
        if self._buttons:
            self._buttons_unsub = async_track_state_change_event(
                self.hass, list(self._buttons), self._button_changed)

    @callback
    def _button_changed(self, event: Event[EventStateChangedData]) -> None:
        """A press is a state change to a new timestamp from a known previous state: not a
        restore (no previous state), a reconnect (from unavailable) or an attributes-only
        change. The gesture is the new state's ``event_type``, mapped by ``gesture_for`` (common
        raw types such as ``short_release`` mean ``press``); gestures no block offers are
        ignored."""
        old, new = event.data["old_state"], event.data["new_state"]
        if new is None or new.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        if old is None or old.state == STATE_UNAVAILABLE or old.state == new.state:
            return
        raw = new.attributes.get("event_type")
        gesture = gesture_for(raw, new.attributes.get("event_types"))
        if gesture is None or gesture not in self.catalogue.gestures():
            _LOGGER.debug("%s: ignoring event type %r", event.data["entity_id"], raw)
            return
        for alert_id in self._buttons.get(event.data["entity_id"], ()):
            self.entry.async_create_task(
                self.hass, self.async_press(alert_id, gesture, source=event.data["entity_id"]),
                f"{DOMAIN} press")

    def alert_gestures(self, alert_id: str) -> frozenset[str]:
        """Every gesture some block of the alert reacts to (for its buttons and actions)."""
        alert = self.house.alert(alert_id)
        return self.catalogue.alert_gestures(alert, self.house) if alert else frozenset()

    # --- listeners -----------------------------------------------------------------------------

    @callback
    def async_add_listener(self, listener: Listener) -> CALLBACK_TYPE:
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    def _alert_name(self, alert_id: str) -> str:
        alert = self.house.alert(alert_id)
        return alert.name if alert is not None else alert_id

    def view(self, alert_id: str) -> AlertView | None:
        return self._views.get(alert_id)

    # --- evaluating ----------------------------------------------------------------------------

    @callback
    def async_request_evaluation(self) -> None:
        """Evaluate soon. Requests that arrive before it starts share one evaluation."""
        if self._requested or self._stopped or not self._ready:
            return
        self._requested = True
        # Not eager: requests made in the same pass of the event loop share the evaluation.
        self.entry.async_create_task(self.hass, self.async_evaluate(),
                                     f"{DOMAIN} evaluation", eager_start=False)

    async def async_evaluate(self, press: Press | None = None) -> EngineResult | None:
        if self._stopped:
            return None
        async with self._lock:
            self._requested = False
            return await self._async_evaluate_locked(press)

    async def async_press(self, alert_id: str, gesture: str,
                          data: Mapping[str, Any] | None = None,
                          source: str | None = None) -> EngineResult | None:
        """A gesture for one alert (a button, the acknowledge entity, an action call). Decided
        with the state at press time; the runtime change applies before any effect runs. A
        press handled in a live alert flashes its lights as feedback. Logged to the logbook."""
        result = await self.async_evaluate(Press(alert_id, gesture, now(), dict(data or {})))
        if result is None:
            return None
        self._log_press(result, alert_id, gesture, source)
        if result.press_handled and self.state.alert(alert_id).mode is Mode.LIVE:
            self._flash(Flash(alert_id=alert_id), result)
        return result

    def _log_press(self, result: EngineResult, alert_id: str, gesture: str,
                   source: str | None) -> None:
        alert_result = result.alerts.get(alert_id)
        before = alert_result.previous.state if alert_result and alert_result.previous \
            else AlertState.OFF
        prefix = f"{gesture} in {before.label}"  # as the engine's press messages begin
        message = next((e.message for e in result.effects if isinstance(e, Log)
                        and e.alert_id == alert_id and e.message.startswith(prefix)), None)
        mode = self.state.alert(alert_id).mode
        if mode is Mode.OFF:
            message = f"{gesture}: the alert is off"
        elif message is None and alert_result is not None:
            message = f"{prefix}: done, now {alert_result.shown.state.label}"
        elif message is None:
            message = f"{gesture}: no such alert"
        if mode is Mode.LOG_ONLY and "would" in message:
            message += " (log only)"
        if source:
            message += f" (from {source})"
        self._logbook(alert_id, message, "press")

    async def async_set_mode(self, alert_id: str, mode: Mode) -> None:
        """Change an alert's mode (runtime state: never reloads)."""
        if self.house.alert(alert_id) is None:
            raise KeyError(alert_id)
        async with self._lock:
            self.state = self.state.with_mode(alert_id, mode)
            await self._async_evaluate_locked(None)
            self._save()

    async def async_test(self, alert_id: str, state: AlertState,
                         looks: LookSet | None = None) -> TestOverride:
        """The page's Test: show ``state`` on the alert's outputs for ten seconds, in any mode.
        A newer Test replaces an older one."""
        if self.house.alert(alert_id) is None:
            raise KeyError(alert_id)
        test = TestOverride(state, now() + timedelta(seconds=TEST_SECONDS),
                            secrets.token_hex(4), looks)
        async with self._lock:
            self.tests[alert_id] = test
            await self._async_evaluate_locked(None)
        return test

    async def _async_evaluate_locked(self, press: Press | None) -> EngineResult | None:
        if self._stopped or not self._ready:
            return None  # stopped, or Home Assistant hasn't started yet
        at = now()
        self.tests = {k: t for k, t in self.tests.items() if t.expires_at > at}
        restart = self._restart
        inp = EngineInput(
            now=at, tz=dt_util.get_default_time_zone(), runtime=self.state,
            conditions=dict(self.conditions), calendars=dict(self.calendars),
            calendar_status=dict(self.calendar_status), press=press, tests=dict(self.tests),
            restart=restart)
        try:
            result = self.engine.evaluate(self.house, inp)
        except Exception:  # noqa: BLE001 - the engine catches block failures; this is a bug
            _LOGGER.exception("Evaluation failed")
            self._schedule_next_run(at + timedelta(minutes=1))
            return None
        self._restart = False
        self.state = result.runtime
        self.results = dict(result.alerts)
        await self._async_apply_decisions(result)
        self._save()
        self._log_result(result)
        self._run_effects(result)
        self._schedule_next_run(result.next_run)
        self._notify()
        return result

    async def _async_apply_decisions(self, result: EngineResult) -> None:
        for kind, decision in result.decisions.items():
            driver = self.drivers.get(kind)
            if driver is None:
                continue
            lit = self.state.lit_targets(kind)
            try:
                new_lit = await driver.async_apply(
                    decision, lit, result.restart,
                    claimed={c.target for c in result.claims.get(kind, ())})
            except Exception:  # noqa: BLE001 - a driver bug must not stop the runtime
                _LOGGER.exception("The %s driver failed", kind)
                continue
            if set(new_lit) != set(lit):
                self.state = self.state.with_lit(kind, tuple(new_lit))

    def _save(self) -> None:
        """Save (debounced) when the runtime state, ``lit`` included, changed since the last
        save."""
        if self._can_save and self.state.writable and self.state != self._saved:
            self._saved = self.state
            self._store.async_delay_save(self._data_to_save, SAVE_DELAY)

    def _data_to_save(self) -> dict[str, Any]:
        return self.state.to_dict()

    # --- effects, logging, the logbook ---------------------------------------------------------

    def _extra_for(self, alert_id: str) -> _AlertExtra:
        return self._extra.setdefault(alert_id, _AlertExtra())

    def _logbook(self, alert_id: str, message: str, kind: str) -> None:
        alert = self.house.alert(alert_id)
        data: dict[str, Any] = {"alert_id": alert_id, "name": alert.name if alert else alert_id,
                                "message": message, "kind": kind}
        # The alert's sensor and device, so the line shows on them (and in the page's history).
        entity_id = er.async_get(self.hass).async_get_entity_id(
            "sensor", DOMAIN, unique_id(alert_id, "state"))
        if entity_id is not None:
            data["entity_id"] = entity_id
        device = self.device_for(alert_id)
        if device is not None:
            data["device_id"] = device.id
        self.hass.bus.async_fire(EVENT_LOGBOOK, data)

    def _log_result(self, result: EngineResult) -> None:
        for alert_id, alert_result in result.alerts.items():
            previous = alert_result.previous
            shown = alert_result.shown
            if previous is None or previous.state is not shown.state:
                if previous is not None or shown.state is not AlertState.OFF:
                    message = shown.state.label + (f" ({shown.reason})" if shown.reason else "")
                    self._logbook(alert_id, message, "state")
            extra = self._extra_for(alert_id)
            current = {e.describe() for e in alert_result.errors}
            current |= set(self.adapter_errors.get(alert_id, ()))
            new = sorted(current - extra.logged_errors)
            for message in new:
                _LOGGER.error("Alert %s: %s", alert_id, message)
            if new:
                # Everyone can read the logbook: a generic line; the detail (entities, settings)
                # is on the admin page and in the log.
                self._logbook(alert_id, BLOCK_ERROR_LINE, "error")
            extra.logged_errors = current

    def _run_effects(self, result: EngineResult) -> None:
        for effect in result.effects:
            if isinstance(effect, RunAction):
                self._run_action(effect)
            elif isinstance(effect, Flash):
                self._flash(effect, result)
            elif isinstance(effect, Log):
                self._log_effect(effect)
            else:
                _LOGGER.debug("Ignoring an effect this version can't carry out: %s", effect)

    def _log_effect(self, effect: Log) -> None:
        if effect.level == "error":
            return  # block errors: logged once each by _log_result
        level = logging.getLevelName(effect.level.upper())
        if not isinstance(level, int):
            level = logging.INFO
        _LOGGER.log(level, "Alert %s: %s%s", effect.alert_id,
                    "(log only) " if effect.dry_run and level >= logging.INFO else "",
                    effect.message)

    def _run_action(self, effect: RunAction) -> None:
        what = describe_actions(effect.actions)
        if effect.dry_run:
            _LOGGER.info("Alert %s: would run %s (log only)", effect.alert_id, what)
            self._logbook(effect.alert_id, f"would run {what}", "action")
            return
        alert = self.house.alert(effect.alert_id)
        name = f"{alert.name if alert else effect.alert_id} ({effect.block_id})"
        self.entry.async_create_task(
            self.hass, self._async_run_action(effect, name, what), f"{DOMAIN} action")

    async def _async_run_action(self, effect: RunAction, name: str, what: str) -> None:
        try:
            await self.actions.async_run(effect.block_id, effect.actions, name,
                                         Context())
        except Exception as err:  # noqa: BLE001 - an action error is recorded, never raised
            message = f"{what} failed: {err or type(err).__name__}"
            _LOGGER.warning("Alert %s: %s", effect.alert_id, message)
            self._logbook(effect.alert_id, message, "action")
            self._extra_for(effect.alert_id).last_action_error = message
        else:
            self._logbook(effect.alert_id, f"ran {what}", "action")
            self._extra_for(effect.alert_id).last_action_error = None
        self._notify()

    def _flash(self, effect: Flash, result: EngineResult) -> None:
        if effect.dry_run:
            return
        alert_result = result.alerts.get(effect.alert_id)
        if alert_result is None:
            return
        by_kind: dict[str, list[str]] = {}
        for claim in alert_result.claims:
            by_kind.setdefault(claim.output_kind, []).append(claim.target)
        cap = alert_result.shown.brightness_cap
        for kind, targets in by_kind.items():
            driver = self.drivers.get(kind)
            if driver is not None:
                self.entry.async_create_task(self.hass, driver.async_flash(targets, cap),
                                             f"{DOMAIN} flash")

    # --- notifying -----------------------------------------------------------------------------

    def _notify(self) -> None:
        changed: set[str] = set()
        views: dict[str, AlertView] = {}
        for alert in self.house.alerts:
            result = self.results.get(alert.id)
            if result is None:
                continue
            extra = self._extra_for(alert.id)
            view = AlertView(
                alert=alert, mode=self.state.alert(alert.id).mode, shown=result.shown,
                errors=tuple(e.describe() for e in result.errors)
                + self.adapter_errors.get(alert.id, ()),
                notes=result.notes, last_action_error=extra.last_action_error, held=result.held)
            views[alert.id] = view
            if self._views.get(alert.id) != view:
                changed.add(alert.id)
        self._views = views
        if not changed:
            return
        frozen = frozenset(changed)
        async_dispatcher_send(self.hass, SIGNAL_UPDATE)  # the page's subscription
        for listener in list(self._listeners):
            try:
                listener(frozen)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("A Glance Glow listener failed")

    # --- timers --------------------------------------------------------------------------------

    def _cancel_next_run(self) -> None:
        if self._next_run_unsub is not None:
            self._next_run_unsub()
            self._next_run_unsub = None

    def _schedule_next_run(self, when: datetime | None) -> None:
        self._cancel_next_run()
        if when is None or self._stopped:
            return
        self._next_run_unsub = async_track_point_in_utc_time(
            self.hass, self._at_next_run, dt_util.as_utc(when))

    @callback
    def _at_next_run(self, _now: datetime) -> None:
        self._next_run_unsub = None
        self.async_request_evaluation()

    @callback
    def _backstop(self, _now: datetime) -> None:
        if not self._ready or self._stopped:
            return
        self.entry.async_create_task(self.hass, self._async_backstop(), f"{DOMAIN} backstop")

    async def _async_backstop(self) -> None:
        """Room Routines' rooms read again (a missed event), then an evaluation."""
        await self.room_routines.async_refresh()
        self.async_request_evaluation()

