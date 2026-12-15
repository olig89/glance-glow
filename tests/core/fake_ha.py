"""A tiny stand-in for the HA condition adapter (GG-07b), for core tests of real blocks.

Evaluates the condition types the block tests use (state with an optional attribute, numeric_state
above/below, and / or / not) against a dict of entity states, with the plan's tri-state rules: an
entity that is missing, ``unavailable`` or ``unknown`` makes a condition unknown (None) unless the
state condition tests for exactly that; ``and`` is unknown only if no branch decided it false,
``or`` only if no branch decided it true.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from custom_components.glance_glow.core.engine import Engine
from custom_components.glance_glow.core.model import ConditionAnswer, House

UNAVAILABLE = ("unavailable", "unknown")


@dataclass
class Entity:
    state: str
    attributes: dict[str, Any] = field(default_factory=dict)


def entities(**states: Any) -> dict[str, Entity]:
    """``entities(sensor__dishwasher_operation_state="run")``: ``__`` stands for the dot."""
    out = {}
    for key, value in states.items():
        entity_id = key.replace("__", ".", 1)
        out[entity_id] = value if isinstance(value, Entity) else Entity(str(value))
    return out


def evaluate(condition: Mapping[str, Any], states: Mapping[str, Entity]) -> bool | None:
    kind = condition["condition"]
    if kind in ("and", "or", "not"):
        values = [evaluate(c, states) for c in condition["conditions"]]
        if kind == "and":
            return False if False in values else (None if None in values else True)
        any_true = True if True in values else (None if None in values else False)
        if kind == "or":
            return any_true
        return None if any_true is None else not any_true
    ids = condition["entity_id"]
    ids = [ids] if isinstance(ids, str) else ids
    results = [_one(kind, condition, states.get(entity_id)) for entity_id in ids]
    return False if False in results else (None if None in results else True)


def _one(kind: str, condition: Mapping[str, Any], entity: Entity | None) -> bool | None:
    wanted = condition.get("state")
    wanted = [wanted] if isinstance(wanted, str) else wanted
    if entity is None:
        return None
    if kind == "state":
        if "attribute" not in condition and wanted and entity.state in wanted:
            return True
        if entity.state in UNAVAILABLE:
            return None
        if "attribute" in condition:
            if condition["attribute"] not in entity.attributes:
                return None
            return entity.attributes[condition["attribute"]] in (condition["state"] if
                                                                 isinstance(condition["state"], list)
                                                                 else [condition["state"]])
        return entity.state in wanted
    if kind == "numeric_state":
        if entity.state in UNAVAILABLE:
            return None
        value = float(entity.state)
        if "above" in condition and not value > condition["above"]:
            return False
        if "below" in condition and not value < condition["below"]:
            return False
        return True
    raise ValueError(kind)


def answers(engine: Engine, house: House, states: Mapping[str, Entity],
            changed: datetime | None = None) -> dict[str, ConditionAnswer]:
    """Every condition the house needs, answered from ``states``."""
    out = {}
    for need in engine.needs(house).conditions:
        values = [evaluate(c, states) for c in need.conditions]  # implicit and
        value = False if False in values else (None if None in values else True)
        out[need.id] = ConditionAnswer(value, changed,
                                       reason="" if value is not None else "an entity is unavailable")
    return out
