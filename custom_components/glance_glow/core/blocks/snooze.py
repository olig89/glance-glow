"""Snooze (whole-alert modifier + reaction): "not now, remind me later".

As a reaction: a configured gesture (``long_press`` by default), or the ``snooze`` gesture that
``glance_glow.snooze`` sends (its ``minutes`` in the press data win), in one of its states (any by
default), snoozes what the alert was showing at press time: for the block's minutes, else the
house default. It remembers the shown proposal ``(source block, key)``.

As a modifier: while snoozed, the alert keeps its state but isn't visible, with a hold until the
snooze ends. It ends at its time, or early when the alert shows another occurrence (the key
changes, e.g. after an acknowledge) or nothing at all.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from ..model import (
    GESTURE_LONG_PRESS,
    GESTURE_PRESS,
    GESTURE_SNOOZE,
    AlertState,
    Hold,
    ReactResult,
    Shown,
)
from ..schema import NUMBER, SELECT, Field
from ._common import GESTURE_OPTIONS, STATE_OPTIONS, iso, parse_dt, states_of
from .base import BlockKind, EvalContext, Modified, Scope, Stage

HOLD_KIND = "snooze"
MAX_MINUTES = 24 * 60


def press_minutes(data: Any) -> int | None:
    """``minutes`` from a ``glance_glow.snooze`` call, if it is a sensible number."""
    value = data.get("minutes") if hasattr(data, "get") else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if 1 <= value <= MAX_MINUTES else None


class Snooze(BlockKind):
    kind = "snooze"
    stages = frozenset({Stage.MODIFIER, Stage.REACTION})
    scope = Scope.ALERT
    order = 30
    provides_gestures = frozenset({GESTURE_PRESS, GESTURE_LONG_PRESS, GESTURE_SNOOZE})
    title = "Snooze"
    description = "A long press hides the alert for a while; it comes back unless it changed."
    schema = (
        Field("minutes", NUMBER, "Minutes", minimum=1, maximum=MAX_MINUTES, integer=True,
              unit="min", description="Empty: the house default."),
        Field("gestures", SELECT, "Gestures", multiple=True, options=GESTURE_OPTIONS,
              default=[GESTURE_LONG_PRESS],
              description="Physical button gestures that snooze. The snooze action always works."),
        Field("states", SELECT, "In states", multiple=True, options=STATE_OPTIONS,
              description="Empty: in any state."),
    )

    def react(self, ctx: EvalContext, gesture: str) -> ReactResult:
        shown = ctx.previous
        if gesture != GESTURE_SNOOZE and gesture not in self.settings.get("gestures", ()):
            return ReactResult(ctx.slice)
        if shown is None or shown.state is AlertState.OFF or shown.key is None:
            return ReactResult(ctx.slice)
        states = states_of(self.settings.get("states"))
        if states and shown.state not in states:
            return ReactResult(ctx.slice)
        minutes = (press_minutes(ctx.press.data) if ctx.press and gesture == GESTURE_SNOOZE
                   else None) or self.settings.get("minutes") or ctx.default_snooze_minutes
        until = ctx.now.astimezone(UTC) + timedelta(minutes=int(minutes))
        return ReactResult({"until": iso(until), "source": shown.source_block_id,
                            "key": shown.key}, handled=True)

    def _until(self, ctx: EvalContext) -> datetime | None:
        return parse_dt(ctx.slice.get("until"))

    def modify(self, ctx: EvalContext, value: Shown) -> Modified:
        until = self._until(ctx)
        if until is None:
            return Modified(value, ctx.slice)
        if ctx.now >= until or value.state is AlertState.OFF or value.key is None \
                or (value.source_block_id, value.key) != (ctx.slice.get("source"),
                                                          ctx.slice.get("key")):
            return Modified(value, {})  # ended
        return Modified(replace(value, visible=False,
                                holds=(*value.holds, Hold(self.id, HOLD_KIND, until))),
                        ctx.slice)

    def next_run(self, ctx: EvalContext) -> datetime | None:
        until = self._until(ctx)
        return until if until is not None and until > ctx.now else None
