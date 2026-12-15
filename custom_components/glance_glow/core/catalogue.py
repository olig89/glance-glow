"""The catalogue of block kinds: which exist, what they offer, and building blocks from config.

``default_catalogue()`` finds every ``BlockKind`` subclass with a ``kind`` in the modules of
``core/blocks/`` (adding a block is adding a module; no list to edit). Tests build their own
catalogue with stub kinds.

A stored block whose kind isn't registered becomes an ``UnknownBlock``: kept, saved as it was,
listed as not supported, skipped by the engine. Never dropped.
"""

from __future__ import annotations

import functools
import importlib
import inspect
import pkgutil
import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from typing import Any

from .arbitration import first_live_claim_wins
from .blocks.base import STAGE_ORDER, BlockKind, Stage, UnknownBlock
from .model import (
    BRIGHTEN_LEVEL_RANGE,
    BRIGHTEN_SECONDS_RANGE,
    DEFAULT_SNOOZE_MINUTES,
    LIGHT_ATTENTIONS,
    RESTING_LEVEL_RANGE,
    Alert,
    AlertState,
    BlockConfig,
    House,
    LightSettings,
)
from .schema import FieldError, iter_actions, iter_conditions, normalise_look, to_ha_form

MIN_SNOOZE_MINUTES = 1
MAX_SNOOZE_MINUTES = 24 * 60


class Catalogue:
    def __init__(self, kinds: Iterable[type[BlockKind]] = ()) -> None:
        self._kinds: dict[str, type[BlockKind]] = {}
        for kind in kinds:
            self.register(kind)

    def register(self, kind: type[BlockKind]) -> type[BlockKind]:
        if not kind.kind:
            raise ValueError(f"{kind.__name__} has no kind id")
        if kind.kind in self._kinds and self._kinds[kind.kind] is not kind:
            raise ValueError(f"two block kinds called {kind.kind!r}")
        if not kind.stages:
            raise ValueError(f"{kind.kind}: no stages")
        if Stage.MODIFIER in kind.stages and kind.scope is None:
            raise ValueError(f"{kind.kind}: a modifier needs a scope")
        if Stage.OUTPUT in kind.stages and not kind.output_kind:
            raise ValueError(f"{kind.kind}: an output needs an output_kind")
        self._kinds[kind.kind] = kind
        return kind

    def get(self, kind: str) -> type[BlockKind] | None:
        return self._kinds.get(kind)

    def __contains__(self, kind: str) -> bool:
        return kind in self._kinds

    def kinds(self) -> list[type[BlockKind]]:
        """In the page's order: by first stage, then ``order``, then kind id."""
        return sorted(self._kinds.values(), key=lambda k: (
            min(STAGE_ORDER.index(s) for s in k.stages), k.order, k.kind))

    # --- building and validating ---------------------------------------------------------------

    def build(self, config: BlockConfig) -> BlockKind:
        """A block instance from stored config. Stored settings were validated on save; they're
        normalised again here (so defaults added later apply). If they no longer validate (an
        option this version dropped), the block keeps its stored settings and is marked invalid
        (``block.errors``): the engine skips it and reports the errors on every evaluation."""
        kind = self._kinds.get(config.kind)
        if kind is None:
            return UnknownBlock(config.id, config.settings, config.kind)
        settings, errors = kind.parse_settings(config.settings)
        block = kind(config.id, config.settings if errors else settings)
        block.errors = tuple(errors)
        return block

    def effective_blocks(self, alert: Alert, house: House) -> list[BlockKind]:
        """The alert's own blocks, then the house blocks of any kind the alert doesn't have
        (override by kind)."""
        own = [self.build(b) for b in alert.blocks]
        own_kinds = {b.kind for b in alert.blocks}
        extra = [self.build(b) for b in house.house_blocks if b.kind not in own_kinds]
        return own + extra

    def arbiter(self, output_kind: str):
        """The ``arbitrate`` of the first kind (catalogue order) with this ``output_kind``; the
        default rule if none is registered."""
        kind = next((k for k in self.kinds() if k.output_kind == output_kind), None)
        return kind.arbitrate if kind is not None else first_live_claim_wins

    def alert_gestures(self, alert: Alert, house: House) -> frozenset[str]:
        """Every gesture some effective block of ``alert`` reacts to (for its buttons and actions)."""
        return frozenset().union(*(b.provides_gestures for b in self.effective_blocks(alert, house)
                                   if not isinstance(b, UnknownBlock) and not b.errors))

    def iter_condition_paths(self, alert: Alert) -> Iterator[tuple[str, list[dict[str, Any]]]]:
        """Every condition field of the alert's own blocks as (``blocks[i].<path>``, conditions),
        so the HA layer can map its condition validation errors to the page's field paths."""
        for index, config in enumerate(alert.blocks):
            kind = self._kinds.get(config.kind)
            if kind is None:
                continue
            for path, conditions in iter_conditions(kind.schema, config.settings):
                yield f"blocks[{index}].{path}", conditions

    def iter_action_paths(self, blocks: Iterable[BlockConfig], prefix: str = "blocks") \
            -> Iterator[tuple[str, str, list[dict[str, Any]]]]:
        """Every action field of these blocks as (``blocks[i].<path>``, block id, actions), so
        the HA layer can validate them at save (errors on the page's field paths) and keep one
        script per configured action list."""
        for index, config in enumerate(blocks):
            kind = self._kinds.get(config.kind)
            if kind is None:
                continue
            for path, actions in iter_actions(kind.schema, config.settings):
                yield f"{prefix}[{index}].{path}", config.id, actions

    def parse_block(self, data: Mapping[str, Any], path: str = "") \
            -> tuple[BlockConfig, list[FieldError]]:
        """A block from the page: settings normalised, errors with paths under ``path``."""
        config = BlockConfig.from_dict(data)
        kind = self._kinds.get(config.kind)
        if kind is None:
            return config, []  # kept as it was
        settings, errors = kind.parse_settings(config.settings)
        prefix = f"{path}." if path else ""
        return (BlockConfig(config.id, config.kind, settings),
                [FieldError(prefix + e.path, e.message) for e in errors])

    def parse_alert(self, data: Mapping[str, Any]) -> tuple[Alert, list[FieldError]]:
        """An alert from the page, its blocks normalised. Paths: ``blocks[2].kinds[1].pattern``,
        ``looks.needs_you.color``, ``name``."""
        errors: list[FieldError] = []
        if not str(data.get("id") or "").strip():
            errors.append(FieldError("id", "required"))
        if not str(data.get("name") or "").strip():
            errors.append(FieldError("name", "required"))
        looks: dict[str, Any] = {}
        for state, raw_look in (data.get("looks") or {}).items():
            if state not in {s.value for s in AlertState}:
                errors.append(FieldError(f"looks.{state}", "not a state"))
                continue
            try:
                looks[state] = normalise_look(raw_look)
            except (TypeError, ValueError) as err:
                errors.append(FieldError(f"looks.{state}", str(err)))
        button = data.get("button") or None
        if button is not None and (not isinstance(button, str) or "." not in button):
            errors.append(FieldError("button", f"not an entity id: {button!r}"))
            button = None
        alert = Alert.from_dict({"id": str(data.get("id") or ""), "name": data.get("name") or "",
                                 "looks": looks, "button": button})
        blocks = []
        seen: set[str] = set()
        for index, raw in enumerate(data.get("blocks") or ()):
            path = f"blocks[{index}]"
            try:
                block, block_errors = self.parse_block(raw, path)
            except (KeyError, TypeError) as err:
                errors.append(FieldError(path, f"not a block: {err}"))
                continue
            if block.id in seen:
                errors.append(FieldError(path, f"duplicate block id {block.id!r}"))
            seen.add(block.id)
            blocks.append(block)
            errors.extend(block_errors)
        return Alert(alert.id, alert.name, alert.looks, tuple(blocks), alert.button), errors

    def parse_house(self, data: Mapping[str, Any], known_ids: Collection[str] | None = None) \
            -> tuple[House, list[FieldError]]:
        """The whole house from the page or the options. Paths: ``alerts[1].blocks[0].when``,
        ``house_blocks[0]``, ``default_snooze_minutes``, ``lights[light.x].resting_level``. Alert
        ids must be unique and, when ``known_ids`` is given (a reorder or a house save, which must
        not add alerts), known."""
        errors: list[FieldError] = []
        alerts = []
        seen: set[str] = set()
        for index, raw in enumerate(data.get("alerts") or ()):
            path = f"alerts[{index}]"
            if not isinstance(raw, Mapping):
                errors.append(FieldError(path, "not an alert"))
                continue
            alert, alert_errors = self.parse_alert(raw)
            errors += [FieldError(f"{path}.{e.path}", e.message) for e in alert_errors]
            if alert.id in seen:
                errors.append(FieldError(f"{path}.id", f"duplicate alert id {alert.id!r}"))
            elif known_ids is not None and alert.id and alert.id not in known_ids:
                errors.append(FieldError(f"{path}.id", f"unknown alert id {alert.id!r}"))
            seen.add(alert.id)
            alerts.append(alert)
        house_blocks, block_errors = self.parse_house_blocks(data.get("house_blocks") or ())
        errors += block_errors
        snooze = data.get("default_snooze_minutes", DEFAULT_SNOOZE_MINUTES)
        if isinstance(snooze, bool) or not isinstance(snooze, int) \
                or not MIN_SNOOZE_MINUTES <= snooze <= MAX_SNOOZE_MINUTES:
            errors.append(FieldError("default_snooze_minutes",
                                     f"must be {MIN_SNOOZE_MINUTES}-{MAX_SNOOZE_MINUTES} minutes"))
            snooze = DEFAULT_SNOOZE_MINUTES
        lights, light_errors = parse_lights(data.get("lights") or {})
        errors += light_errors
        return House(tuple(alerts), house_blocks, snooze, lights), errors

    def parse_house_blocks(self, data: Sequence[Mapping[str, Any]]) \
            -> tuple[tuple[BlockConfig, ...], list[FieldError]]:
        errors: list[FieldError] = []
        blocks = []
        for index, raw in enumerate(data):
            path = f"house_blocks[{index}]"
            block, block_errors = self.parse_block(raw, path)
            kind = self._kinds.get(block.kind)
            if kind is not None and not kind.house:
                errors.append(FieldError(path, f"{block.kind} can't be a house block"))
            blocks.append(block)
            errors.extend(block_errors)
        return tuple(blocks), errors

    # --- for the page ----------------------------------------------------------------------------

    def listing(self) -> list[dict[str, Any]]:
        """Every listed kind for the page: stages, scope, title, description (with translation
        keys), gestures and the ``ha-form`` schema."""
        return [{
            "kind": k.kind,
            "stages": [s.value for s in STAGE_ORDER if s in k.stages],
            "scope": k.scope.value if k.scope else None,
            "title": k.title or k.kind,
            "description": k.description,
            "title_key": f"blocks.{k.kind}.title",
            "description_key": f"blocks.{k.kind}.description",
            "provides_gestures": sorted(k.provides_gestures),
            "house": k.house,
            "output_kind": k.output_kind,
            "schema": to_ha_form(k.schema),
        } for k in self.kinds() if k.listed]

    def gestures(self) -> frozenset[str]:
        """Every gesture some kind reacts to (the HA layer builds buttons and actions from this)."""
        return frozenset().union(*(k.provides_gestures for k in self._kinds.values()))


_LIGHT_NUMBERS = (
    ("resting_level", RESTING_LEVEL_RANGE),
    ("brighten_seconds", BRIGHTEN_SECONDS_RANGE),
    ("brighten_level", BRIGHTEN_LEVEL_RANGE),
)


def parse_lights(data: Any) -> tuple[dict[str, LightSettings], list[FieldError]]:
    """``House.lights`` from the page: format and ranges only (whether a light exists is the HA
    layer's business, and never blocks a save: an entry for a removed light is kept). Missing
    values take the defaults. Paths: ``lights[light.x].resting_level``."""
    if not isinstance(data, Mapping):
        return {}, [FieldError("lights", "must be a mapping of light to its settings")]
    lights: dict[str, LightSettings] = {}
    errors: list[FieldError] = []
    default = LightSettings()
    for entity_id, raw in data.items():
        path = f"lights[{entity_id}]"
        if not isinstance(entity_id, str) or not _LIGHT_ID.match(entity_id):
            errors.append(FieldError(path, "not a light entity id"))
            continue
        if not isinstance(raw, Mapping):
            errors.append(FieldError(path, "must be the light's settings"))
            continue
        values: dict[str, Any] = default.to_dict()
        for key, (low, high) in _LIGHT_NUMBERS:
            value = raw.get(key)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or value != int(value) or not low <= value <= high:
                errors.append(FieldError(f"{path}.{key}", f"must be a whole number {low}-{high}"))
                continue
            values[key] = int(value)
        attention = raw.get("attention")
        if attention is not None:
            if attention not in LIGHT_ATTENTIONS:
                errors.append(FieldError(f"{path}.attention",
                                         f"must be one of: {', '.join(LIGHT_ATTENTIONS)}"))
            else:
                values["attention"] = attention
        lights[entity_id] = LightSettings(**values)
    return lights, errors


_LIGHT_ID = re.compile(r"^light\.[a-z0-9_]+$")


def discover_kinds(package: str = __package__ + ".blocks") -> list[type[BlockKind]]:
    """Every ``BlockKind`` subclass with a ``kind``, defined in a module of ``package``.

    Found once per package and remembered: finding them lists a folder and imports modules,
    which Home Assistant must not do on its event loop (the HA layer finds them in an executor
    at setup, so every later call is free)."""
    return list(_discover(package))


@functools.cache
def _discover(package: str) -> tuple[type[BlockKind], ...]:
    found: list[type[BlockKind]] = []
    pkg = importlib.import_module(package)
    for info in pkgutil.iter_modules(pkg.__path__):
        if info.name.startswith("_") or info.name == "base":
            continue
        module = importlib.import_module(f"{package}.{info.name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BlockKind) and obj.kind and obj.__module__ == module.__name__:
                found.append(obj)
    return tuple(found)


def default_catalogue() -> Catalogue:
    return Catalogue(discover_kinds())
