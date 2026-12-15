"""The shared vocabulary: states, looks, proposals, what an alert shows, claims, effects, and the
house's configuration (alerts made of blocks).

Every type here round-trips through plain JSON-able dicts (``to_dict`` / ``from_dict``), which is
how the entry's options and the runtime store hold them.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from enum import StrEnum
from typing import Any


class AlertState(StrEnum):
    """The five states, in order of urgency (``off`` least, ``needs_you`` most)."""

    OFF = "off"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    HEADS_UP = "heads_up"
    NEEDS_YOU = "needs_you"

    @property
    def urgency(self) -> int:
        return _URGENCY[self]

    @property
    def label(self) -> str:
        """The state's English label, as the page and the sensor's translations show it."""
        return _LABELS[self]


_URGENCY = {state: index for index, state in enumerate(AlertState)}
_LABELS = {
    AlertState.OFF: "Off",
    AlertState.SCHEDULED: "Scheduled",
    AlertState.RUNNING: "Running",
    AlertState.HEADS_UP: "Heads up",
    AlertState.NEEDS_YOU: "Needs you",
}


class Mode(StrEnum):
    """Per alert: ``off`` (nothing), ``log_only`` (computed and logged, touches nothing), ``live``."""

    OFF = "off"
    LOG_ONLY = "log_only"
    LIVE = "live"


NEW_ALERT_MODE = Mode.LOG_ONLY

# Gestures. Physical buttons (event entities) send press and long_press; the acknowledge button,
# glance_glow.acknowledge and glance_glow.snooze send the other two. A block lists the gestures it
# reacts to in its kind's ``provides_gestures``; nothing else in the engine knows these names.
GESTURE_PRESS = "press"
GESTURE_LONG_PRESS = "long_press"
GESTURE_ACKNOWLEDGE = "acknowledge"
GESTURE_SNOOZE = "snooze"


# --- looks -------------------------------------------------------------------------------------


# Attention: how a look draws the eye when its state starts. ``default`` is the light's own
# setting (``House.lights``); a light with no setting uses ``none``.
ATTENTION_NONE = "none"
ATTENTION_FLASH = "flash"
ATTENTION_BRIGHTEN = "brighten"
ATTENTION_DEFAULT = "default"
ATTENTIONS = (ATTENTION_DEFAULT, ATTENTION_NONE, ATTENTION_FLASH, ATTENTION_BRIGHTEN)
LIGHT_ATTENTIONS = (ATTENTION_NONE, ATTENTION_FLASH, ATTENTION_BRIGHTEN)  # a light's own


def attention_from(data: Mapping[str, Any]) -> str:
    """A stored look's attention: ``attention`` when it is one this version knows, else the old
    ``flash`` flag (``true`` → flash, ``false`` or missing → none)."""
    attention = data.get("attention")
    if isinstance(attention, str) and attention in ATTENTIONS:
        return attention
    return ATTENTION_FLASH if data.get("flash") is True else ATTENTION_NONE


# A light's own settings (``House.lights``): its resting level scales every look's brightness;
# its attention is what a look's ``default`` means; brighten shows ``brighten_level`` for
# ``brighten_seconds``. A light with no entry: resting 100, attention none.
RESTING_LEVEL_RANGE = (1, 100)
BRIGHTEN_SECONDS_RANGE = (1, 30)
BRIGHTEN_LEVEL_RANGE = (1, 100)


@dataclass(frozen=True)
class LightSettings:
    resting_level: int = 100
    attention: str = ATTENTION_NONE
    brighten_seconds: int = 3
    brighten_level: int = 100

    def to_dict(self) -> dict[str, Any]:
        return {"resting_level": self.resting_level, "attention": self.attention,
                "brighten_seconds": self.brighten_seconds, "brighten_level": self.brighten_level}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LightSettings:
        """As stored (validated on save). A value that is missing or out of range takes the
        default, so one odd value never stops the house from loading."""
        default = cls()

        def number(key: str, bounds: tuple[int, int], fallback: int) -> int:
            value = data.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) \
                    or value != int(value) or not bounds[0] <= value <= bounds[1]:
                return fallback
            return int(value)

        attention = data.get("attention")
        return cls(
            resting_level=number("resting_level", RESTING_LEVEL_RANGE, default.resting_level),
            attention=attention if attention in LIGHT_ATTENTIONS else default.attention,
            brighten_seconds=number("brighten_seconds", BRIGHTEN_SECONDS_RANGE,
                                    default.brighten_seconds),
            brighten_level=number("brighten_level", BRIGHTEN_LEVEL_RANGE, default.brighten_level),
        )

    def brighten_pct(self, resting: int, cap: int | None) -> int:
        """The brightness a brighten shows: the brighten level, at most twice the alert's cap
        (Night) when there is one, and never below the look's resting brightness."""
        level = self.brighten_level if cap is None else min(self.brighten_level, 2 * cap)
        return max(min(level, 100), resting)


NO_LIGHT_SETTINGS = LightSettings()


@dataclass(frozen=True)
class Look:
    """How a state shows on a light: colour, brightness (1-100 %), an effect, and the attention
    when its state starts (none, flash, brighten, or the light's default).

    Stored with ``attention`` and, for versions before 0.2, ``flash`` (true only for ``flash``),
    so a downgrade still flashes what flashed."""

    color: tuple[int, int, int]
    brightness: int = 100
    effect: str | None = None
    attention: str = ATTENTION_NONE

    def capped(self, cap: int | None) -> Look:
        if cap is None or self.brightness <= cap:
            return self
        return replace(self, brightness=max(1, cap))

    def scaled(self, factor: float) -> Look:
        return replace(self, brightness=max(1, min(100, round(self.brightness * factor))))

    def to_dict(self) -> dict[str, Any]:
        return {"color": list(self.color), "brightness": self.brightness,
                "effect": self.effect, "attention": self.attention,
                "flash": self.attention == ATTENTION_FLASH}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Look:
        r, g, b = (int(c) for c in data["color"])
        return cls(color=(r, g, b), brightness=int(data.get("brightness", 100)),
                   effect=data.get("effect") or None, attention=attention_from(data))


DEFAULT_PERIOD = 3.0  # seconds per look when a LookSet alternates


@dataclass(frozen=True)
class LookSet:
    """One or more looks, alternating every ``period`` seconds. Every cap or scale applies to every
    look in the set."""

    looks: tuple[Look, ...]
    period: float = DEFAULT_PERIOD

    def __post_init__(self) -> None:
        if not self.looks:
            raise ValueError("a LookSet needs at least one look")

    @classmethod
    def single(cls, look: Look) -> LookSet:
        return cls((look,))

    def capped(self, cap: int | None) -> LookSet:
        if cap is None:
            return self
        return replace(self, looks=tuple(look.capped(cap) for look in self.looks))

    def scaled(self, factor: float) -> LookSet:
        return replace(self, looks=tuple(look.scaled(factor) for look in self.looks))

    def to_dict(self) -> dict[str, Any]:
        return {"looks": [look.to_dict() for look in self.looks], "period": self.period}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LookSet:
        return cls(tuple(Look.from_dict(item) for item in data["looks"]),
                   float(data.get("period", DEFAULT_PERIOD)))


# A fresh alert shows something sensible before its looks are edited.
DEFAULT_LOOKS: dict[AlertState, Look] = {
    AlertState.SCHEDULED: Look((0, 90, 255), 30),
    AlertState.RUNNING: Look((0, 200, 200), 40),
    AlertState.HEADS_UP: Look((255, 140, 0), 60),
    AlertState.NEEDS_YOU: Look((255, 0, 0), 100),
}


# --- what flows through an evaluation ----------------------------------------------------------


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@dataclass(frozen=True)
class Proposal:
    """An input's suggestion. ``key`` names this occurrence (acknowledging hides it until the key
    changes); ``looks`` are the input's own looks (a calendar kind's), else the alert's apply."""

    source_block_id: str
    state: AlertState
    key: str
    since: datetime
    reason: str = ""
    looks: LookSet | None = None


@dataclass(frozen=True)
class Hold:
    """A whole-alert modifier holding the alert (a snooze until a time)."""

    block_id: str
    kind: str
    until: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"block_id": self.block_id, "kind": self.kind, "until": _iso(self.until)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Hold:
        return cls(data["block_id"], data["kind"], _dt(data.get("until")))


@dataclass(frozen=True)
class Shown:
    """What an alert shows after every modifier: the sensor shows ``state`` (holds as attributes);
    outputs use ``visible``, ``looks`` and ``brightness_cap``. ``looks`` is None when the state
    has nothing to show (``off``). ``source_block_id`` and ``key`` name the winning proposal, kept
    even while hidden, so acknowledging a snoozed alert reaches it."""

    state: AlertState
    since: datetime | None
    visible: bool = False
    looks: LookSet | None = None
    brightness_cap: int | None = None
    holds: tuple[Hold, ...] = ()
    reason: str = ""
    key: str | None = None
    source_block_id: str | None = None

    @classmethod
    def off(cls, since: datetime | None, reason: str = "") -> Shown:
        return cls(AlertState.OFF, since, reason=reason)

    @property
    def effective_looks(self) -> LookSet | None:
        """The looks an output should send: None when hidden or off; capped otherwise."""
        if not self.visible or self.looks is None:
            return None
        return self.looks.capped(self.brightness_cap)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value, "since": _iso(self.since), "visible": self.visible,
            "looks": self.looks.to_dict() if self.looks else None,
            "brightness_cap": self.brightness_cap,
            "holds": [hold.to_dict() for hold in self.holds], "reason": self.reason,
            "key": self.key, "source_block_id": self.source_block_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Shown:
        looks = data.get("looks")
        return cls(
            state=AlertState(data["state"]), since=_dt(data.get("since")),
            visible=bool(data.get("visible", False)),
            looks=LookSet.from_dict(looks) if looks else None,
            brightness_cap=data.get("brightness_cap"),
            holds=tuple(Hold.from_dict(h) for h in data.get("holds", ())),
            reason=data.get("reason", ""), key=data.get("key"),
            source_block_id=data.get("source_block_id"),
        )


@dataclass(frozen=True)
class Claim:
    """An output's claim on one target. ``looks`` None = the target should be off. ``priority`` is
    the alert's place in the house list (0 first); ``live`` is False for a log_only alert (it never
    takes a target from a live one). ``flash_token`` changes when the attention is due (a new
    occurrence); ``attention`` says what to play then (``flash`` or ``brighten``: to
    ``brighten_pct`` for ``brighten_seconds``, then the looks). ``test`` marks a Test override's
    claim (live, priority -1: it wins its targets in any mode)."""

    output_kind: str
    target: str
    alert_id: str
    priority: int
    looks: LookSet | None
    live: bool = True
    flash_token: str | None = None
    test: bool = False
    attention: str = ATTENTION_NONE
    brighten_pct: int | None = None
    brighten_seconds: float | None = None


@dataclass(frozen=True)
class TestOverride:
    """The page's **Test**: show ``state`` (with ``looks``, else the alert's look for it) on the
    alert's outputs until ``expires_at``, in any mode. A newer one replaces an older one (new
    ``token``). Never stored: it lives in the HA layer and reaches the engine through
    ``EngineInput.tests``. Outputs render it from a synthetic ``Shown`` with ``since`` None and
    ``key`` ``"test:<token>"`` (base a flash token on the key)."""

    __test__ = False  # not a pytest test class

    state: AlertState
    expires_at: datetime
    token: str
    looks: LookSet | None = None


Claims = tuple[Claim, ...]


# --- effects (executed by the Home Assistant layer; blocks never call HA) ----------------------


@dataclass(frozen=True, kw_only=True)
class Effect:
    alert_id: str = ""
    block_id: str = ""
    dry_run: bool = False  # log_only: log what would have happened, do nothing


@dataclass(frozen=True, kw_only=True)
class RunAction(Effect):
    """Run Home Assistant actions (the ``action`` field's list, as the editor stores it)."""

    actions: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True, kw_only=True)
class Flash(Effect):
    """A flash as feedback (a press), on the alert's outputs' targets."""


@dataclass(frozen=True, kw_only=True)
class Log(Effect):
    message: str
    level: str = "info"


@dataclass(frozen=True)
class ReactResult:
    """A reaction's answer to a gesture. ``handled`` False = not mine, try the next block.
    ``consume`` asks the engine to call the winning input's ``consume`` hook (Acknowledge)."""

    slice: Mapping[str, Any]
    effects: tuple[Effect, ...] = ()
    handled: bool = False
    consume: bool = False


@dataclass(frozen=True)
class Press:
    """A gesture for one alert: a button, the acknowledge entity, or an action call."""

    alert_id: str
    gesture: str
    at: datetime
    data: Mapping[str, Any] = field(default_factory=dict)


# --- inputs from Home Assistant -----------------------------------------------------------------


@dataclass(frozen=True)
class ConditionAnswer:
    """One HA condition's tri-state answer: True, False or None (unknown: never counts as a change).
    ``changed`` is when the answer last changed (a hint for new transitions); ``reeval_at`` when the
    adapter will look again on its own (time and sun conditions); ``reason`` says why unknown."""

    value: bool | None
    changed: datetime | None = None
    reeval_at: datetime | None = None
    reason: str = ""


UNKNOWN = ConditionAnswer(None, reason="not evaluated yet")


@dataclass(frozen=True)
class CalendarEvent:
    """A normalised calendar event. All-day events have dates and an exclusive end."""

    summary: str
    start: datetime | date
    end: datetime | date
    all_day: bool = False


# --- configuration: blocks, alerts, the house ---------------------------------------------------


_SLUG = re.compile(r"[^a-z0-9]+")


def slugify(text: str) -> str:
    slug = _SLUG.sub("_", text.lower()).strip("_")
    return slug[:32].rstrip("_") or "item"


def new_id(name: str, taken: Sequence[str] = ()) -> str:
    """A stable id: slug of the name at creation plus a short random suffix. Never changes on a
    rename."""
    while True:
        candidate = f"{slugify(name)}_{secrets.token_hex(3)}"
        if candidate not in taken:
            return candidate


@dataclass(frozen=True)
class BlockConfig:
    """One block on an alert (or the house): id, kind, settings as stored. Unknown kinds keep their
    settings untouched."""

    id: str
    kind: str
    settings: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "settings": _plain(self.settings)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BlockConfig:
        return cls(id=str(data["id"]), kind=str(data["kind"]),
                   settings=_plain(data.get("settings") or {}))


@dataclass(frozen=True)
class Alert:
    """An alert: a name, a look per state, its blocks in order, and the button (an event entity)
    whose gestures reach it."""

    id: str
    name: str
    looks: Mapping[AlertState, Look] = field(default_factory=dict)
    blocks: tuple[BlockConfig, ...] = ()
    button: str | None = None

    def look_for(self, state: AlertState) -> Look | None:
        if state is AlertState.OFF:
            return self.looks.get(AlertState.OFF)
        return self.looks.get(state) or DEFAULT_LOOKS.get(state)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name,
            "looks": {state.value: look.to_dict() for state, look in self.looks.items()},
            "blocks": [block.to_dict() for block in self.blocks],
            "button": self.button,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Alert:
        return cls(
            id=str(data["id"]), name=str(data.get("name", data["id"])),
            looks={AlertState(state): Look.from_dict(look)
                   for state, look in (data.get("looks") or {}).items()},
            blocks=tuple(BlockConfig.from_dict(b) for b in data.get("blocks", ())),
            button=data.get("button") or None,
        )


DEFAULT_SNOOZE_MINUTES = 60


@dataclass(frozen=True)
class House:
    """Everything configured: alerts in order (first wins a shared light), house blocks (used by
    every alert that has no block of that kind), the default snooze length, and each light's own
    settings (``lights``, by entity id; entries for lights that no longer exist are kept).

    Change a house with ``dataclasses.replace``, never by rebuilding it from its fields: a field
    added later (as ``lights`` was) must survive every save."""

    alerts: tuple[Alert, ...] = ()
    house_blocks: tuple[BlockConfig, ...] = ()
    default_snooze_minutes: int = DEFAULT_SNOOZE_MINUTES
    lights: Mapping[str, LightSettings] = field(default_factory=dict)

    def alert(self, alert_id: str) -> Alert | None:
        return next((a for a in self.alerts if a.id == alert_id), None)

    def light(self, entity_id: str) -> LightSettings:
        """A light's settings; a light with no entry: resting 100, attention none."""
        return self.lights.get(entity_id, NO_LIGHT_SETTINGS)

    def to_dict(self) -> dict[str, Any]:
        return {
            "alerts": [alert.to_dict() for alert in self.alerts],
            "house_blocks": [block.to_dict() for block in self.house_blocks],
            "default_snooze_minutes": self.default_snooze_minutes,
            "lights": {entity_id: s.to_dict() for entity_id, s in self.lights.items()},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> House:
        return cls(
            alerts=tuple(Alert.from_dict(a) for a in data.get("alerts", ())),
            house_blocks=tuple(BlockConfig.from_dict(b) for b in data.get("house_blocks", ())),
            default_snooze_minutes=int(data.get("default_snooze_minutes", DEFAULT_SNOOZE_MINUTES)),
            lights=lights_from_dict(data.get("lights")),
        )


def lights_from_dict(data: Any) -> dict[str, LightSettings]:
    """``House.lights`` as stored. Entries that aren't a mapping are skipped."""
    if not isinstance(data, Mapping):
        return {}
    return {str(entity_id): LightSettings.from_dict(raw) for entity_id, raw in data.items()
            if isinstance(raw, Mapping)}


def _plain(value: Any) -> Any:
    """A deep copy as plain dicts and lists (options must be JSON-able and never shared)."""
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value
