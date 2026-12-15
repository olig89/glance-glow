"""Block settings schemas: field types, validation with field paths, serialisation to ``ha-form``.

A block kind declares its settings as a tuple of ``Field``. The page draws them with Home
Assistant's ``ha-form`` (``to_ha_form``), so a new block needs no page code. Field types and the
value each stores follow the GG-00 spike (docs/spike-ha-form.md):

======== ================================ ===========================================
type     ha-form selector                 stored value
======== ================================ ===========================================
entity   entity                           entity id (a list with ``multiple``)
state    state (filtered by a sibling)    string
text     text                             string
number   number                           int or float
boolean  boolean                          bool
select   select                           string (a list with ``multiple``)
time     time                             ``"HH:MM:SS"`` (accepts ``"HH:MM"``)
duration duration                         ``{"hours", "minutes", "seconds"}`` (+ ``days``)
color    color_rgb                        ``[r, g, b]``
action   action                           a list of HA actions, as given
condition condition                       a list of HA conditions (implicit AND)
look     object (fields; the page's own   ``{"color", "brightness", "effect", "attention",
         look editor replaces it)         "flash"}`` (``flash`` for versions before 0.2)
objects  object (fields + multiple)       a list of dicts, each per ``fields``
======== ================================ ===========================================

Paths: ``kinds[1].pattern`` (a list item's field), ``when`` (a field). HA validates conditions
and actions further in the HA layer; here only their shape is checked.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import time, timedelta
from typing import Any

from .model import (
    ATTENTION_BRIGHTEN,
    ATTENTION_DEFAULT,
    ATTENTION_FLASH,
    ATTENTION_NONE,
    ATTENTIONS,
)

ENTITY = "entity"
STATE = "state"
TEXT = "text"
NUMBER = "number"
BOOLEAN = "boolean"
SELECT = "select"
TIME = "time"
DURATION = "duration"
COLOR = "color"
ACTION = "action"
CONDITION = "condition"
LOOK = "look"
OBJECTS = "objects"

FIELD_TYPES = frozenset({ENTITY, STATE, TEXT, NUMBER, BOOLEAN, SELECT, TIME, DURATION, COLOR,
                         ACTION, CONDITION, LOOK, OBJECTS})

# Selectors the page can draw inside a panel_custom page (GG-00). A test fails on any other.
DRAWABLE_SELECTORS = frozenset({"entity", "state", "text", "number", "boolean", "select", "time",
                                "duration", "color_rgb", "action", "condition", "object"})


@dataclass(frozen=True)
class FieldError:
    path: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "message": self.message}


class ValidationError(ValueError):
    def __init__(self, errors: Sequence[FieldError]) -> None:
        self.errors = tuple(errors)
        super().__init__("; ".join(f"{e.path}: {e.message}" if e.path else e.message
                                   for e in self.errors))


@dataclass(frozen=True)
class Option:
    value: str
    label: str


@dataclass(frozen=True)
class Field:
    """One setting. Options apply to the types that use them."""

    name: str
    type: str
    label: str = ""
    description: str = ""
    required: bool = False
    default: Any = None
    multiple: bool = False  # entity, select
    domains: tuple[str, ...] = ()  # entity
    # entity: only these may be picked (None: any; empty: none). Filled per request by the HA
    # layer on a copy of the schema (the Room Routines light block's holdable lights).
    include_entities: tuple[str, ...] | None = None
    options: tuple[Option, ...] = ()  # select
    custom_value: bool = False  # select: free text allowed
    minimum: float | None = None  # number
    maximum: float | None = None  # number
    step: float | None = None  # number
    integer: bool = False  # number
    unit: str = ""  # number
    slider: bool = False  # number
    entity_field: str | None = None  # state: the sibling entity field it lists states of
    multiline: bool = False  # text
    enable_day: bool = False  # duration
    fields: tuple[Field, ...] = ()  # objects
    label_field: str | None = None  # objects: the field naming an item in the list
    description_field: str | None = None  # objects

    def __post_init__(self) -> None:
        if self.type not in FIELD_TYPES:
            raise ValueError(f"{self.name}: unknown field type {self.type!r}")
        if self.type == OBJECTS and not self.fields:
            raise ValueError(f"{self.name}: a list of objects needs fields")


Schema = tuple[Field, ...]


def path_join(base: str, name: str) -> str:
    return f"{base}.{name}" if base else name


# --- validation ---------------------------------------------------------------------------------

_ENTITY_ID = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_MISSING = object()


def normalise(schema: Schema, data: Mapping[str, Any] | None, base: str = "") \
        -> tuple[dict[str, Any], list[FieldError]]:
    """Check ``data`` against ``schema``; return the stored form and every error with its path.

    A missing optional field takes its default (or stays out); an empty list in a list-valued
    field (multiple entity/select, condition, action, objects) is kept as ``[]``. Keys the schema
    doesn't know are
    kept as they are (a newer version's setting survives a downgrade).
    """
    data = data or {}
    out: dict[str, Any] = {k: v for k, v in data.items() if k not in {f.name for f in schema}}
    errors: list[FieldError] = []
    for fld in schema:
        path = path_join(base, fld.name)
        raw = data.get(fld.name, _MISSING)
        if raw == [] and _holds_a_list(fld) and not fld.required:
            # An empty list is a choice ("no physical gestures"), not a missing value: kept, never
            # replaced by the default. Only a missing key takes the default.
            out[fld.name] = []
            continue
        if raw is _MISSING or raw is None or raw == "" or raw == []:
            if fld.required:
                errors.append(FieldError(path, "required"))
            elif fld.default is not None:
                out[fld.name] = _copy(fld.default)
            continue
        try:
            value, sub = _normalise_value(fld, raw, path)
        except (TypeError, ValueError) as err:
            errors.append(FieldError(path, str(err) or "invalid"))
            continue
        errors.extend(sub)
        out[fld.name] = value
    return out, errors


def _holds_a_list(fld: Field) -> bool:
    """Fields whose stored value is a list (so ``[]`` is a value of its own)."""
    return fld.type in (CONDITION, ACTION, OBJECTS) or (fld.type in (ENTITY, SELECT) and fld.multiple)


def _normalise_value(fld: Field, raw: Any, path: str) -> tuple[Any, list[FieldError]]:
    match fld.type:
        case "entity":
            return _many(fld, raw, _entity_id), []
        case "state" | "text":
            if not isinstance(raw, str):
                raise TypeError("must be text")
            return raw, []
        case "number":
            return _number(fld, raw), []
        case "boolean":
            if not isinstance(raw, bool):
                raise TypeError("must be true or false")
            return raw, []
        case "select":
            return _many(fld, raw, _option), []
        case "time":
            return normalise_time(raw), []
        case "duration":
            return normalise_duration(raw), []
        case "color":
            return list(normalise_color(raw)), []
        case "action":
            return _action_list(raw), []
        case "condition":
            return normalise_conditions(raw), []
        case "look":
            return normalise_look(raw), []
        case "objects":
            if isinstance(raw, Mapping):
                raw = [raw]
            if not isinstance(raw, list):
                raise TypeError("must be a list")
            items: list[dict[str, Any]] = []
            errors: list[FieldError] = []
            for index, item in enumerate(raw):
                item_path = f"{path}[{index}]"
                if not isinstance(item, Mapping):
                    errors.append(FieldError(item_path, "must be an object"))
                    continue
                value, sub = normalise(fld.fields, item, item_path)
                items.append(value)
                errors.extend(sub)
            return items, errors
    raise ValueError(f"unknown field type {fld.type!r}")  # pragma: no cover


def _many(fld: Field, raw: Any, one) -> Any:
    if fld.multiple:
        values = raw if isinstance(raw, list) else [raw]
        return [one(fld, v) for v in values]
    if isinstance(raw, list):
        raise TypeError("must be a single value")
    return one(fld, raw)


def _entity_id(fld: Field, raw: Any) -> str:
    if not isinstance(raw, str) or not _ENTITY_ID.match(raw):
        raise ValueError(f"not an entity id: {raw!r}")
    if fld.domains and raw.split(".", 1)[0] not in fld.domains:
        raise ValueError(f"must be one of: {', '.join(fld.domains)}")
    return raw


def _option(fld: Field, raw: Any) -> str:
    if not isinstance(raw, str):
        raise TypeError("must be text")
    if not fld.custom_value and raw not in {o.value for o in fld.options}:
        raise ValueError(f"not one of the options: {raw!r}")
    return raw


def _number(fld: Field, raw: Any) -> int | float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise TypeError("must be a number")
    if fld.integer:
        if raw != int(raw):
            raise ValueError("must be a whole number")
        raw = int(raw)
    if fld.minimum is not None and raw < fld.minimum:
        raise ValueError(f"must be at least {fld.minimum:g}")
    if fld.maximum is not None and raw > fld.maximum:
        raise ValueError(f"must be at most {fld.maximum:g}")
    return raw


def normalise_time(raw: Any) -> str:
    """``"HH:MM"`` or ``"HH:MM:SS"`` (what the time selector sends) to ``"HH:MM:SS"``."""
    match = _TIME.match(raw) if isinstance(raw, str) else None
    if not match:
        raise ValueError("must be a time like 19:00")
    hours, minutes, seconds = int(match[1]), int(match[2]), int(match[3] or 0)
    if hours > 23 or minutes > 59 or seconds > 59:
        raise ValueError("must be a time like 19:00")
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def parse_time(value: str) -> time:
    """A stored time (``"HH:MM:SS"``, or anything ``normalise_time`` accepts) as a ``time``."""
    hours, minutes, seconds = (int(p) for p in normalise_time(value).split(":"))
    return time(hours, minutes, seconds)


_DURATION_KEYS = ("days", "hours", "minutes", "seconds", "milliseconds")


def duration_seconds(value: Mapping[str, Any]) -> float:
    return (value.get("days", 0) * 86400 + value.get("hours", 0) * 3600
            + value.get("minutes", 0) * 60 + value.get("seconds", 0)
            + value.get("milliseconds", 0) / 1000)


def to_timedelta(value: Any) -> timedelta:
    """A stored duration (or anything ``normalise_duration`` accepts) as a ``timedelta``."""
    if isinstance(value, Mapping):
        return timedelta(seconds=duration_seconds(value))
    return timedelta(seconds=duration_seconds(normalise_duration(value)))


def normalise_duration(raw: Any) -> dict[str, int]:
    """A dict (what the duration selector sends), a number of seconds or ``"HH:MM[:SS]"`` to
    ``{"hours", "minutes", "seconds"}`` (plus ``"days"`` when there are any). Never negative."""
    if isinstance(raw, bool):
        raise TypeError("must be a duration")
    if isinstance(raw, (int, float)):
        total = float(raw)
    elif isinstance(raw, str):
        parts = raw.strip().split(":")
        if not 1 <= len(parts) <= 3 or not all(p.strip().lstrip("-").isdigit() for p in parts):
            raise ValueError("must be a duration like 01:30:00")
        numbers = [int(p) for p in parts]
        while len(numbers) < 3:
            numbers.append(0)
        total = float(numbers[0] * 3600 + numbers[1] * 60 + numbers[2])
    elif isinstance(raw, Mapping):
        unknown = set(raw) - set(_DURATION_KEYS)
        if unknown:
            raise ValueError(f"unknown duration parts: {', '.join(sorted(unknown))}")
        for key in _DURATION_KEYS:
            if isinstance(raw.get(key, 0), bool) or not isinstance(raw.get(key, 0), (int, float)):
                raise TypeError("must be a duration")
        total = duration_seconds(raw)
    else:
        raise TypeError("must be a duration")
    if total < 0:
        raise ValueError("must not be negative")
    whole = round(total)
    days, rest = divmod(whole, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, seconds = divmod(rest, 60)
    out = {"hours": hours, "minutes": minutes, "seconds": seconds}
    if days:
        out = {"days": days, **out}
    return out


def normalise_color(raw: Any) -> tuple[int, int, int]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 3:
        raise ValueError("must be a colour [r, g, b]")
    out = []
    for channel in raw:
        if isinstance(channel, bool) or not isinstance(channel, (int, float)) \
                or not 0 <= channel <= 255 or channel != int(channel):
            raise ValueError("must be a colour [r, g, b], each 0-255")
        out.append(int(channel))
    return out[0], out[1], out[2]


def normalise_look(raw: Any) -> dict[str, Any]:
    """A look as stored: colour required; brightness 1-100 (default 100); effect or None; the
    attention when its state starts (``ATTENTIONS``; without one, the old ``flash`` flag says
    flash or none). ``flash`` is written too (true only for ``flash``), so versions before 0.2
    still read it."""
    if not isinstance(raw, Mapping):
        raise TypeError("must be a look")
    color = normalise_color(raw.get("color"))
    brightness = raw.get("brightness", 100)
    if brightness is None:
        brightness = 100
    if isinstance(brightness, bool) or not isinstance(brightness, (int, float)) \
            or not 1 <= brightness <= 100:
        raise ValueError("brightness must be 1-100")
    effect = raw.get("effect") or None
    if effect is not None and not isinstance(effect, str):
        raise TypeError("effect must be text")
    attention = raw.get("attention")
    if attention is None:
        flash = raw.get("flash", False)
        if not isinstance(flash, bool):
            raise TypeError("flash must be true or false")
        attention = ATTENTION_FLASH if flash else ATTENTION_NONE
    elif attention not in ATTENTIONS:
        raise ValueError(f"attention must be one of: {', '.join(ATTENTIONS)}")
    return {"color": list(color), "brightness": round(brightness), "effect": effect,
            "attention": attention, "flash": attention == ATTENTION_FLASH}


def _action_list(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(a, Mapping) for a in raw):
        raise TypeError("must be a list of actions")
    return [_copy(a) for a in raw]


def normalise_conditions(raw: Any) -> list[dict[str, Any]]:
    """A list of HA conditions (implicit AND), as the condition selector edits it. A single
    condition becomes a list; a string becomes a template condition (as HA's editor does).
    ``trigger`` conditions are refused: nothing here has a trigger."""
    if isinstance(raw, (Mapping, str)):
        raw = [raw]
    if not isinstance(raw, list):
        raise TypeError("must be a list of conditions")
    out: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, str):
            item = {"condition": "template", "value_template": item}
        if not isinstance(item, Mapping) or not isinstance(item.get("condition"), str):
            raise ValueError("each condition needs a 'condition' type")
        if _has_trigger(item):
            raise ValueError("'trigger' conditions can't be used here")
        out.append(_copy(item))
    return out


def _has_trigger(condition: Any) -> bool:
    if isinstance(condition, Mapping):
        if condition.get("condition") == "trigger":
            return True
        return any(_has_trigger(c) for c in condition.get("conditions") or ())
    if isinstance(condition, list):
        return any(_has_trigger(c) for c in condition)
    return False


def _copy(value: Any) -> Any:
    return json.loads(json.dumps(value))


# --- conditions inside settings -----------------------------------------------------------------


def iter_fields(schema: Schema, settings: Mapping[str, Any], field_type: str, base: str = "") \
        -> Iterator[tuple[str, Any]]:
    """Every set field of ``field_type`` in ``settings`` as (path, value), walking into lists of
    objects (``kinds[1].look``)."""
    for fld in schema:
        value = settings.get(fld.name)
        path = path_join(base, fld.name)
        if fld.type == field_type and value:
            yield path, value
        elif fld.type == OBJECTS and isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, Mapping):
                    yield from iter_fields(fld.fields, item, field_type, f"{path}[{index}]")


def iter_conditions(schema: Schema, settings: Mapping[str, Any], base: str = "") \
        -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Every condition field in ``settings`` as (path, condition list), walking into lists of
    objects, so ``core`` can say what it needs without seeing Home Assistant."""
    yield from iter_fields(schema, settings, CONDITION, base)


def iter_actions(schema: Schema, settings: Mapping[str, Any], base: str = "") \
        -> Iterator[tuple[str, list[dict[str, Any]]]]:
    """Every action field in ``settings`` as (path, action list), for the HA layer's own
    validation at save and its script cache."""
    yield from iter_fields(schema, settings, ACTION, base)


def condition_id(block_id: str, path: str, conditions: Any) -> str:
    """Block id + field path + a hash of the condition config: editing a condition starts it
    fresh (new id, no remembered answers)."""
    digest = hashlib.sha256(json.dumps(conditions, sort_keys=True, default=str).encode())
    return f"{block_id}:{path}:{digest.hexdigest()[:10]}"


def value_at(settings: Mapping[str, Any], path: str) -> Any:
    """The value at a field path like ``kinds[1].pattern`` (None if missing)."""
    value: Any = settings
    for part in re.findall(r"[^.\[\]]+|\[\d+\]", path):
        if part.startswith("["):
            index = int(part[1:-1])
            if not isinstance(value, list) or index >= len(value):
                return None
            value = value[index]
        else:
            if not isinstance(value, Mapping):
                return None
            value = value.get(part)
    return value


# --- ha-form ------------------------------------------------------------------------------------

ATTENTION_OPTIONS = (
    Option(ATTENTION_DEFAULT, "Default"),
    Option(ATTENTION_NONE, "None"),
    Option(ATTENTION_FLASH, "Flash"),
    Option(ATTENTION_BRIGHTEN, "Brighten"),
)

LOOK_FIELDS: Schema = (
    Field("color", COLOR, "Colour", required=True),
    Field("brightness", NUMBER, "Brightness", minimum=1, maximum=100, integer=True, unit="%",
          slider=True, default=100),
    Field("effect", SELECT, "Effect", custom_value=True,
          options=(Option("none", "None"),)),
    Field("attention", SELECT, "Attention when it starts", default=ATTENTION_NONE,
          options=ATTENTION_OPTIONS,
          description="Default: the light's own setting (House, Lights)."),
)


def selector_for(fld: Field) -> dict[str, Any]:
    """The HA selector that draws ``fld``."""
    match fld.type:
        case "entity":
            config: dict[str, Any] = {"multiple": fld.multiple}
            if fld.domains:
                config["domain"] = list(fld.domains)
            if fld.include_entities is not None:
                config["include_entities"] = list(fld.include_entities)
            return {"entity": config}
        case "state":
            return {"state": {}}
        case "text":
            return {"text": {"multiline": fld.multiline} if fld.multiline else {}}
        case "number":
            config = {"mode": "slider" if fld.slider else "box"}
            if fld.minimum is not None:
                config["min"] = fld.minimum
            if fld.maximum is not None:
                config["max"] = fld.maximum
            config["step"] = fld.step if fld.step is not None else (1 if fld.integer else "any")
            if fld.unit:
                config["unit_of_measurement"] = fld.unit
            return {"number": config}
        case "boolean":
            return {"boolean": {}}
        case "select":
            return {"select": {"options": [{"value": o.value, "label": o.label or o.value}
                                           for o in fld.options],
                               "multiple": fld.multiple, "custom_value": fld.custom_value,
                               "mode": "dropdown"}}
        case "time":
            return {"time": {}}
        case "duration":
            return {"duration": {"enable_day": fld.enable_day}}
        case "color":
            return {"color_rgb": {}}
        case "action":
            return {"action": {}}
        case "condition":
            return {"condition": {}}
        case "look":
            return {"object": {"fields": _object_fields(LOOK_FIELDS)}}
        case "objects":
            config = {"multiple": True, "fields": _object_fields(fld.fields)}
            if fld.label_field:
                config["label_field"] = fld.label_field
            if fld.description_field:
                config["description_field"] = fld.description_field
            return {"object": config}
    raise ValueError(f"unknown field type {fld.type!r}")  # pragma: no cover


def _object_fields(fields: Schema) -> dict[str, Any]:
    return {f.name: {"selector": selector_for(f), "label": f.label or f.name,
                     "description": f.description, "required": f.required}
            for f in fields}


def to_ha_form(schema: Schema) -> list[dict[str, Any]]:
    """``ha-form`` schema items. ``field_type`` (ignored by ha-form) tells the page our own type,
    so it can swap in its look editor."""
    items = []
    for fld in schema:
        item: dict[str, Any] = {"name": fld.name, "required": fld.required,
                                "selector": selector_for(fld), "field_type": fld.type,
                                "label": fld.label or fld.name}
        if fld.description:
            item["description"] = fld.description
        if fld.default is not None:
            item["default"] = _copy(fld.default)
        if fld.type == STATE and fld.entity_field:
            item["context"] = {"filter_entity": fld.entity_field}
        items.append(item)
    return items


def selectors_used(form: list[dict[str, Any]]) -> set[str]:
    """Every selector type in an ``ha-form`` schema, nested object fields included."""
    used: set[str] = set()

    def walk(selector: Mapping[str, Any]) -> None:
        for kind, config in selector.items():
            used.add(kind)
            if kind == "object" and isinstance(config, Mapping):
                for sub in (config.get("fields") or {}).values():
                    walk(sub["selector"])

    for item in form:
        walk(item["selector"])
    return used


def check_schema(schema: Schema) -> list[str]:
    """Problems with a schema itself (for the catalogue-wide test)."""
    problems: list[str] = []
    names = [f.name for f in schema]
    if len(names) != len(set(names)):
        problems.append(f"duplicate field names: {names}")
    for fld in schema:
        if fld.type == STATE and fld.entity_field and fld.entity_field not in names:
            problems.append(f"{fld.name}: entity_field {fld.entity_field!r} is not a field")
        if fld.type == SELECT and not fld.options and not fld.custom_value:
            problems.append(f"{fld.name}: a select needs options")
        if fld.type == OBJECTS:
            problems += [f"{fld.name}.{p}" for p in check_schema(fld.fields)]
            for ref in (fld.label_field, fld.description_field):
                if ref and ref not in {f.name for f in fld.fields}:
                    problems.append(f"{fld.name}: {ref!r} is not one of its fields")
        if fld.default is not None:
            _, errors = normalise((fld,), {fld.name: fld.default})
            problems += [f"{fld.name}: default is invalid: {e.message}" for e in errors]
    unsupported = selectors_used(to_ha_form(schema)) - DRAWABLE_SELECTORS
    if unsupported:
        problems.append(f"selectors the page can't draw: {sorted(unsupported)}")
    return problems


def example_settings(schema: Schema) -> dict[str, Any]:
    """A valid value for every field (required or not), for catalogue-wide tests. A kind whose
    ``validate`` needs more overrides ``BlockKind.example``."""
    out: dict[str, Any] = {}
    for fld in schema:
        match fld.type:
            case "entity":
                one: Any = f"{fld.domains[0] if fld.domains else 'sensor'}.example"
            case "state":
                one = "on"
            case "text":
                one = "example"
            case "number":
                one = fld.minimum if fld.minimum is not None else 1
                one = int(one) if fld.integer else one
            case "boolean":
                one = True
            case "select":
                one = fld.options[0].value if fld.options else "example"
            case "time":
                one = "07:30:00"
            case "duration":
                one = {"hours": 0, "minutes": 5, "seconds": 0}
            case "color":
                one = [255, 128, 0]
            case "action":
                one = [{"action": "script.turn_on", "target": {"entity_id": "script.example"}}]
            case "condition":
                one = [{"condition": "state", "entity_id": "binary_sensor.example", "state": "on"}]
            case "look":
                one = {"color": [255, 128, 0], "brightness": 50, "effect": None,
                       "attention": ATTENTION_NONE, "flash": False}
            case "objects":
                one = [example_settings(fld.fields)]
            case _:  # pragma: no cover
                raise ValueError(fld.type)
        out[fld.name] = [one] if fld.multiple and fld.type in (ENTITY, SELECT) else one
    return out
