"""Pieces several block kinds share (not a kind: modules starting with ``_`` are not scanned)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from ..model import GESTURE_LONG_PRESS, GESTURE_PRESS, AlertState, ConditionAnswer
from ..schema import Option

STATE_LABELS = {
    AlertState.OFF: "Off",
    AlertState.SCHEDULED: "Scheduled",
    AlertState.RUNNING: "Running",
    AlertState.HEADS_UP: "Heads up",
    AlertState.NEEDS_YOU: "Needs you",
}

# The states an input can propose (off is "nothing to say", never proposed).
STATE_OPTIONS = tuple(Option(s.value, STATE_LABELS[s]) for s in AlertState
                      if s is not AlertState.OFF)
# The states a press can happen in (off included: "when idle, start the programme").
PRESS_STATE_OPTIONS = tuple(Option(s.value, STATE_LABELS[s]) for s in AlertState)

GESTURE_OPTIONS = (Option(GESTURE_PRESS, "Press"), Option(GESTURE_LONG_PRESS, "Long press"))


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def change_time(answer: ConditionAnswer, now: datetime) -> datetime:
    """When a condition became what it is: the adapter's hint if it is plausible, else now."""
    if answer.changed is not None and answer.changed <= now:
        return answer.changed
    return now


def unknown_note(path: str, answer: ConditionAnswer) -> str:
    """A diagnostics note for an unknown answer (may name entities: notes never reach the
    shelf)."""
    return f"{path} is unknown: {answer.reason}" if answer.reason else f"{path} is unknown"


def states_of(values: Iterable[str] | None) -> frozenset[AlertState]:
    return frozenset(AlertState(v) for v in values or ())
