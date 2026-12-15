"""Home Assistant conditions as tri-state answers for the core.

A condition field holds a list of HA conditions (implicit AND). Each is validated with HA's own
validation (``cv.CONDITIONS_SCHEMA`` + ``async_validate_conditions_config``) when the page saves it
and again whenever it is loaded here; one that no longer validates (a removed device) answers
unknown and is reported as a block error, never a failed setup.

**Tri-state.** ``and`` / ``or`` / ``not`` are walked here (so an unknown branch stays unknown
instead of becoming HA's False); every other condition is a leaf, checked by HA's own checker:

- unknown if checking raised (HA raises ``ConditionError`` for a missing entity, a value that
  isn't a number, a template error);
- unknown if an entity the leaf names is ``unavailable`` or missing, unless the leaf is a state
  condition that itself tests for ``unavailable`` or ``unknown``;
- otherwise HA's answer.
- ``and``: False if any branch is False, else unknown if any is unknown, else True. ``or``: True
  if any branch is True (an unknown branch doesn't matter then), else unknown if any is unknown,
  else False. ``not``: False if any branch is True, else unknown if any is unknown, else True.
  A disabled condition (``enabled: false``) takes no part, as in HA.

**Looking again.** State changes of every entity a condition names (HA's extraction, plus the
entities a ``state`` value or a ``numeric_state`` bound refers to); templates through
``async_track_template_result`` (it finds their entities and re-renders for ``now()``); a state
condition with ``for:`` at ``last_changed + for``; ``time`` at its next edge (``after``, ``before``,
midnight for weekdays) when those are fixed times, and ``sun`` (or a time taken from an entity)
every minute while such a condition exists. Each answer carries its ``reeval_at``.

``changed`` is a hint for when the answer changed: the triggering state's ``last_updated``, the
time of a timed re-check, or on the first answer the latest ``last_changed`` of the entities it
names.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    callback,
    valid_entity_id,
)
from homeassistant.exceptions import ConditionError, HomeAssistantError, TemplateError
from homeassistant.helpers import condition as ha_condition
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import (
    TrackTemplate,
    TrackTemplateResultInfo,
    async_track_point_in_utc_time,
    async_track_state_change_event,
    async_track_template_result,
)
from homeassistant.helpers.template import Template
from homeassistant.util import dt as dt_util

from ..core.blocks.base import ConditionNeed
from ..core.catalogue import Catalogue
from ..core.clock import local_datetime
from ..core.model import Alert, ConditionAnswer, House
from ..core.schema import FieldError, iter_conditions

_LOGGER = logging.getLogger(__package__)

TICK = timedelta(minutes=1)
COMPOUND = ("and", "or", "not")
_NEUTRAL = "neutral"  # a disabled condition: takes no part
Value = bool | None | str


# --- validation (also used by the page's save) -------------------------------------------------


async def async_validate(hass: HomeAssistant, conditions: Any) -> list[Any]:
    """HA's own validation of a condition list. Raises ``vol.Invalid`` or
    ``HomeAssistantError``."""
    config = cv.CONDITIONS_SCHEMA(copy.deepcopy(conditions))
    return await ha_condition.async_validate_conditions_config(hass, config)


async def async_validation_error(hass: HomeAssistant, conditions: Any) -> str | None:
    """None if the list validates, else HA's message."""
    try:
        await async_validate(hass, conditions)
    except (vol.Invalid, HomeAssistantError) as err:
        return str(err) or type(err).__name__
    return None


async def async_alert_condition_errors(hass: HomeAssistant, catalogue: Catalogue,
                                       alert: Alert, prefix: str = "") -> list[FieldError]:
    """Every condition field of an alert's blocks that HA doesn't accept, with the page's field
    path (``blocks[2].when``)."""
    errors: list[FieldError] = []
    for path, conditions in catalogue.iter_condition_paths(alert):
        if (message := await async_validation_error(hass, conditions)) is not None:
            errors.append(FieldError(prefix + path, message))
    return errors


async def async_house_condition_errors(hass: HomeAssistant, catalogue: Catalogue,
                                       house: House) -> list[FieldError]:
    """As above for the whole house: ``alerts[1].blocks[0].when``, ``house_blocks[0].when``."""
    errors: list[FieldError] = []
    for index, alert in enumerate(house.alerts):
        errors += await async_alert_condition_errors(hass, catalogue, alert,
                                                     f"alerts[{index}].")
    for index, block in enumerate(house.house_blocks):
        kind = catalogue.get(block.kind)
        if kind is None:
            continue
        for path, conditions in iter_conditions(kind.schema, block.settings):
            if (message := await async_validation_error(hass, conditions)) is not None:
                errors.append(FieldError(f"house_blocks[{index}].{path}", message))
    return errors


# --- compiled conditions -----------------------------------------------------------------------


@dataclass
class _Leaf:
    kind: str
    config: Mapping[str, Any]
    checker: Any
    entities: frozenset[str]
    unavailable_ok: bool


@dataclass
class _Node:
    op: str  # and / or / not / leaf / off
    children: list[_Node] = field(default_factory=list)
    leaf: _Leaf | None = None

    def leaves(self) -> Iterable[_Leaf]:
        if self.leaf is not None:
            yield self.leaf
        for child in self.children:
            yield from child.leaves()


@dataclass
class _Compiled:
    need: ConditionNeed
    root: _Node | None = None
    error: str | None = None
    entities: frozenset[str] = frozenset()
    tracker: TrackTemplateResultInfo | None = None

    def unload(self) -> None:
        if self.tracker is not None:
            self.tracker.async_remove()
            self.tracker = None
        if self.root is not None:
            for leaf in self.root.leaves():
                unload = getattr(leaf.checker, "async_unload", None)
                if unload is not None:
                    try:
                        unload()
                    except Exception:  # noqa: BLE001
                        _LOGGER.debug("Unloading a condition checker failed", exc_info=True)


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple, set)) else [value]


async def _compile(hass: HomeAssistant, config: Any) -> _Node:
    if isinstance(config, Mapping) and config.get("enabled", True) is False:
        return _Node("off")
    kind = str(config["condition"])
    if kind in COMPOUND:
        return _Node(kind, [await _compile(hass, c) for c in config.get("conditions") or ()])
    checker = await ha_condition.async_from_config(hass, config)
    entities = set(ha_condition.async_extract_entities(config))
    unavailable_ok = False
    if kind == "state":
        states = _as_list(config.get("state"))
        entities |= {s for s in states if isinstance(s, str) and valid_entity_id(s)}
        unavailable_ok = any(s in (STATE_UNAVAILABLE, STATE_UNKNOWN) for s in states)
    elif kind == "numeric_state":
        entities |= {config[k] for k in ("below", "above")
                     if isinstance(config.get(k), str) and valid_entity_id(config[k])}
    return _Node("leaf", leaf=_Leaf(kind, config, checker, frozenset(entities), unavailable_ok))


def _templates(node: _Node) -> list[Template]:
    return [leaf.config["value_template"] for leaf in node.leaves()
            if leaf.kind == "template" and isinstance(leaf.config.get("value_template"), Template)]


# --- evaluation --------------------------------------------------------------------------------


def _check_leaf(hass: HomeAssistant, leaf: _Leaf) -> tuple[Value, str]:
    if not leaf.unavailable_ok:
        for entity_id in sorted(leaf.entities):
            state = hass.states.get(entity_id)
            if state is None:
                return None, f"{entity_id} doesn't exist"
            if state.state == STATE_UNAVAILABLE:
                return None, f"{entity_id} is unavailable"
    try:
        result = leaf.checker(hass, None)
    except (ConditionError, TemplateError) as err:
        return None, str(err) or type(err).__name__
    except HomeAssistantError as err:
        return None, str(err) or type(err).__name__
    if result is None:
        return _NEUTRAL, ""
    return bool(result), ""


def _check(hass: HomeAssistant, node: _Node) -> tuple[Value, str]:
    if node.op == "off":
        return _NEUTRAL, ""
    if node.op == "leaf":
        assert node.leaf is not None
        return _check_leaf(hass, node.leaf)
    results = [r for r in (_check(hass, child) for child in node.children) if r[0] != _NEUTRAL]
    unknown = next((r for r in results if r[0] is None), None)
    if node.op == "and":
        if any(r[0] is False for r in results):
            return False, ""
        return (None, unknown[1]) if unknown else (True, "")
    if node.op == "or":
        if any(r[0] is True for r in results):
            return True, ""
        return (None, unknown[1]) if unknown else (False, "")
    # not: true when no branch is true
    if any(r[0] is True for r in results):
        return False, ""
    return (None, unknown[1]) if unknown else (True, "")


def _next_local(now: datetime, at: time) -> datetime:
    tz = now.tzinfo
    assert tz is not None
    local = now.astimezone(tz)
    candidate = local_datetime(local.date(), at, tz)
    if candidate <= now:
        candidate = local_datetime(local.date() + timedelta(days=1), at, tz)
    return candidate


def _leaf_reeval(hass: HomeAssistant, leaf: _Leaf, now: datetime) -> datetime | None:
    kind = leaf.kind
    if kind == "sun" or kind.startswith("sun."):
        return now + TICK
    if kind == "time":
        times: list[datetime] = []
        for key in ("after", "before"):
            value = leaf.config.get(key)
            if isinstance(value, time):
                times.append(_next_local(now, value))
            elif value is not None:
                return now + TICK  # a time taken from an entity
        if leaf.config.get("weekday") is not None or not times:
            times.append(_next_local(now, time(0, 0)))
        return min(times)
    if kind == "state" and leaf.config.get("for") is not None:
        period = leaf.config["for"]
        if not isinstance(period, timedelta):
            return now + TICK  # a template or a dict of templates
        times = []
        for entity_id in _as_list(leaf.config.get("entity_id")):
            state = hass.states.get(entity_id)
            if state is None:
                continue
            at = state.last_changed + period + timedelta(seconds=1)  # HA compares strictly
            if at > now:
                times.append(dt_util.as_local(at))
        return min(times) if times else None
    return None


def _reeval(hass: HomeAssistant, node: _Node, now: datetime) -> datetime | None:
    times = [t for leaf in node.leaves() if (t := _leaf_reeval(hass, leaf, now)) is not None]
    return min(times) if times else None


def evaluate(hass: HomeAssistant, root: _Node, now: datetime) -> tuple[bool | None, str,
                                                                        datetime | None]:
    """A compiled condition list (the root ``and``): value, reason when unknown, reeval_at."""
    value, reason = _check(hass, root)
    if value == _NEUTRAL:
        value = True  # every condition disabled: nothing stands in the way, as in HA
    return value, reason, _reeval(hass, root, now)  # type: ignore[return-value]


# --- the adapter -------------------------------------------------------------------------------


class ConditionAdapter:
    """Keeps an answer for every condition the house needs, and calls ``on_change`` when one
    changes."""

    def __init__(self, hass: HomeAssistant, on_change: Callable[[], None]) -> None:
        self.hass = hass
        self.on_change = on_change
        self.answers: dict[str, ConditionAnswer] = {}
        self.errors: dict[str, str] = {}  # need id -> why it doesn't validate
        self._compiled: dict[str, _Compiled] = {}
        self._by_entity: dict[str, set[str]] = {}
        self._state_unsub: CALLBACK_TYPE | None = None
        self._timer_unsub: CALLBACK_TYPE | None = None

    def errors_by_block(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for need_id, message in self.errors.items():
            compiled = self._compiled.get(need_id)
            if compiled is not None:
                out.setdefault(compiled.need.block_id, []).append(
                    f"condition {compiled.need.path} doesn't validate: {message}")
        return out

    async def async_set_needs(self, needs: Iterable[ConditionNeed]) -> None:
        """Subscribe to what is needed now. Conditions already known keep their answers (an
        edited condition has a new id and starts fresh)."""
        wanted = {need.id: need for need in needs}
        for need_id in [i for i in self._compiled if i not in wanted]:
            self._compiled.pop(need_id).unload()
            self.answers.pop(need_id, None)
            self.errors.pop(need_id, None)
        new = [i for i in wanted if i not in self._compiled]
        for need_id in new:
            self._compiled[need_id] = await self._async_compile(wanted[need_id])
        self._subscribe()
        for need_id in new:
            self._evaluate(need_id, initial=True)
        self._schedule()

    async def _async_compile(self, need: ConditionNeed) -> _Compiled:
        try:
            validated = await async_validate(self.hass, need.conditions)
            root = _Node("and", [await _compile(self.hass, c) for c in validated])
        except (vol.Invalid, HomeAssistantError) as err:
            message = str(err) or type(err).__name__
            _LOGGER.warning("A condition of block %s (%s) doesn't validate: %s",
                            need.block_id, need.path, message)
            self.errors[need.id] = message
            return _Compiled(need, error=message)
        compiled = _Compiled(need, root, entities=frozenset().union(
            *(leaf.entities for leaf in root.leaves())))
        if templates := _templates(root):
            need_id = need.id

            @callback
            def template_changed(_event: Event | None, _updates: Any) -> None:
                if self._evaluate(need_id):
                    self.on_change()
                self._schedule()

            compiled.tracker = async_track_template_result(
                self.hass, [TrackTemplate(t, None) for t in templates], template_changed)
        return compiled

    def _subscribe(self) -> None:
        if self._state_unsub is not None:
            self._state_unsub()
            self._state_unsub = None
        self._by_entity = {}
        for need_id, compiled in self._compiled.items():
            for entity_id in compiled.entities:
                self._by_entity.setdefault(entity_id, set()).add(need_id)
        if self._by_entity:
            self._state_unsub = async_track_state_change_event(
                self.hass, list(self._by_entity), self._state_changed)

    def _evaluate(self, need_id: str, trigger: datetime | None = None,
                  initial: bool = False) -> bool:
        """Answer one condition again. True when its value or reason changed."""
        compiled = self._compiled[need_id]
        now = dt_util.now()
        previous = self.answers.get(need_id)
        if compiled.root is None:
            value, reason, reeval = None, f"doesn't validate: {compiled.error}", None
        else:
            value, reason, reeval = evaluate(self.hass, compiled.root, now)
        if previous is not None and previous.value == value:
            changed = previous.changed
        elif trigger is not None:
            changed = trigger
        elif initial and value is not None:
            states = [s for e in compiled.entities if (s := self.hass.states.get(e)) is not None]
            changed = max((dt_util.as_local(s.last_changed) for s in states), default=now)
        else:
            changed = now
        self.answers[need_id] = ConditionAnswer(value, changed, reeval, reason)
        return previous is None or previous.value != value or previous.reason != reason

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        new_state = event.data["new_state"]
        trigger = dt_util.as_local(new_state.last_updated) if new_state else dt_util.now()
        changed = [self._evaluate(need_id, trigger)
                   for need_id in sorted(self._by_entity.get(event.data["entity_id"], ()))]
        self._schedule()
        if any(changed):
            self.on_change()

    def _schedule(self) -> None:
        if self._timer_unsub is not None:
            self._timer_unsub()
            self._timer_unsub = None
        times = [a.reeval_at for a in self.answers.values() if a.reeval_at is not None]
        if times:
            self._timer_unsub = async_track_point_in_utc_time(
                self.hass, self._at_reeval, dt_util.as_utc(min(times)))

    @callback
    def _at_reeval(self, at: datetime) -> None:
        self._timer_unsub = None
        trigger = dt_util.as_local(at)
        changed = [self._evaluate(need_id, trigger) for need_id in list(self._compiled)]
        self._schedule()
        if any(changed):
            self.on_change()

    @callback
    def async_stop(self) -> None:
        if self._state_unsub is not None:
            self._state_unsub()
            self._state_unsub = None
        if self._timer_unsub is not None:
            self._timer_unsub()
            self._timer_unsub = None
        for compiled in self._compiled.values():
            compiled.unload()
        self._compiled.clear()
        self.answers.clear()
        self.errors.clear()
