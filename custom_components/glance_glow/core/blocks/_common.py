"""Pieces several block kinds share (not a kind: modules starting with ``_`` are not scanned)."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import datetime, timedelta

from typing import Any

from ..model import GESTURE_LONG_PRESS, GESTURE_PRESS, AlertState, ConditionAnswer
from ..schema import Option

STATE_LABELS = {state: state.label for state in AlertState}

# The states an input can propose (off is "nothing to say", never proposed).
STATE_OPTIONS = tuple(Option(s.value, STATE_LABELS[s]) for s in AlertState
                      if s is not AlertState.OFF)
# The states a press can happen in (off included: "when idle, start the programme").
PRESS_STATE_OPTIONS = tuple(Option(s.value, STATE_LABELS[s]) for s in AlertState)

GESTURE_OPTIONS = (Option(GESTURE_PRESS, "Press"), Option(GESTURE_LONG_PRESS, "Long press"))


ACK_KEEP = timedelta(days=7)  # an acknowledgement outlives its occurrence by this
SEEN_EVERY = timedelta(hours=1)  # "last seen" is refreshed at most this often (fewer saves)


def prune_acknowledged(entries: Any, now: datetime, current: Collection[tuple[str, ...]],
                       width: int) -> list[list[str]]:
    """An acknowledged set whose entries are ``[*id, acknowledged at, last seen]`` (``id`` is the
    first ``width`` items; older slices have no ``last seen``).

    **An acknowledgement lasts as long as its occurrence**: an entry whose id is in ``current``
    (its occurrence is still proposed) is kept and marked seen now (at most every
    ``SEEN_EVERY``); any other is dropped once it hasn't been seen for ``ACK_KEEP``.
    Unreadable entries are dropped."""
    out: list[list[str]] = []
    for entry in entries or ():
        try:
            ident = tuple(str(part) for part in entry[:width])
            rest = list(entry[width:])
            at = rest[0]
            seen_text = rest[1] if len(rest) > 1 else at
            seen = parse_dt(seen_text)
            parse_dt(at)
        except (TypeError, ValueError, IndexError):
            continue
        if len(ident) != width or seen is None:
            continue
        if ident in current:
            out.append([*ident, at, iso(now) if now - seen >= SEEN_EVERY else seen_text])
        elif now - seen < ACK_KEEP:
            out.append([*ident, at, seen_text])
    return out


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
