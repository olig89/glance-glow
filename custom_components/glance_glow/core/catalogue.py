"""The catalogue of block kinds: which exist, what they offer, and building blocks from config.

``default_catalogue()`` finds every ``BlockKind`` subclass with a ``kind`` in the modules of
``core/blocks/`` (adding a block is adding a module; no list to edit). Tests build their own
catalogue with stub kinds.

A stored block whose kind isn't registered becomes an ``UnknownBlock``: kept, saved as it was,
listed as not supported, skipped by the engine. Never dropped.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .blocks.base import STAGE_ORDER, BlockKind, Stage, UnknownBlock
from .model import Alert, AlertState, BlockConfig, House
from .schema import FieldError, normalise_look, to_ha_form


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
        normalised again here (so defaults added later apply), falling back to the stored
        settings if they no longer validate (the error surfaces through ``validate_alert``)."""
        kind = self._kinds.get(config.kind)
        if kind is None:
            return UnknownBlock(config.id, config.settings, config.kind)
        settings, errors = kind.parse_settings(config.settings)
        return kind(config.id, config.settings if errors else settings)

    def effective_blocks(self, alert: Alert, house: House) -> list[BlockKind]:
        """The alert's own blocks, then the house blocks of any kind the alert doesn't have
        (override by kind)."""
        own = [self.build(b) for b in alert.blocks]
        own_kinds = {b.kind for b in alert.blocks}
        extra = [self.build(b) for b in house.house_blocks if b.kind not in own_kinds]
        return own + extra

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
        """Every kind for the page: stages, scope, title, description (with translation keys),
        gestures and the ``ha-form`` schema."""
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
        } for k in self.kinds()]

    def gestures(self) -> frozenset[str]:
        """Every gesture some kind reacts to (the HA layer builds buttons and actions from this)."""
        return frozenset().union(*(k.provides_gestures for k in self._kinds.values()))


def discover_kinds(package: str = __package__ + ".blocks") -> list[type[BlockKind]]:
    """Every ``BlockKind`` subclass with a ``kind``, defined in a module of ``package``."""
    found: list[type[BlockKind]] = []
    pkg = importlib.import_module(package)
    for info in pkgutil.iter_modules(pkg.__path__):
        if info.name.startswith("_") or info.name == "base":
            continue
        module = importlib.import_module(f"{package}.{info.name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if issubclass(obj, BlockKind) and obj.kind and obj.__module__ == module.__name__:
                found.append(obj)
    return found


def default_catalogue() -> Catalogue:
    return Catalogue(discover_kinds())
