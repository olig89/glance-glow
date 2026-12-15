"""Timeout (modifier, per proposal): a state shows for at most a set time, then hides until the
occurrence changes.

A duration per state, counted from the proposal's ``since`` (inputs keep ``since`` per
occurrence, so a new occurrence, a new key, starts a new count). Durations are real time: a DST
night doesn't stretch or shorten them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from ..model import AlertState, Proposal
from ..schema import DURATION, Field, FieldError, to_timedelta
from ._common import STATE_LABELS
from .base import BlockKind, EvalContext, Modified, Scope, Stage

STATES = tuple(s for s in AlertState if s is not AlertState.OFF)


class Timeout(BlockKind):
    kind = "timeout"
    stages = frozenset({Stage.MODIFIER})
    scope = Scope.PROPOSAL
    order = 40
    title = "Timeout"
    description = "Hides a state after it has shown for a while, until it happens again."
    schema = tuple(
        Field(state.value, DURATION, STATE_LABELS[state], enable_day=True,
              description="Hide after this long (empty: never).")
        for state in STATES)

    @classmethod
    def validate(cls, settings) -> list[FieldError]:
        if not any(settings.get(s.value) for s in STATES):
            return [FieldError(STATES[-1].value, "set a time for at least one state")]
        return [FieldError(s.value, "must be longer than zero") for s in STATES
                if settings.get(s.value) is not None and to_timedelta(settings[s.value])
                <= timedelta(0)]

    def ends(self, state: AlertState, since: datetime | None) -> datetime | None:
        duration = self.settings.get(state.value)
        if not duration or since is None:
            return None
        return since.astimezone(UTC) + to_timedelta(duration)

    def modify(self, ctx: EvalContext, value: Proposal) -> Modified:
        end = self.ends(value.state, value.since)
        if end is not None and ctx.now >= end:
            return Modified(None, ctx.slice, (f"{value.state.value} timed out",))
        return Modified(value, ctx.slice)

    def next_run(self, ctx: EvalContext) -> datetime | None:
        shown = ctx.shown
        if shown is None or shown.key is None:
            return None
        end = self.ends(shown.state, shown.since)
        return end if end is not None and end > ctx.now else None
