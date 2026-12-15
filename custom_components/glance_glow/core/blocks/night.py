"""Night (modifier, whole alert; a house block): a quiet window in which lights dim.

The window is a time range (from/until, local wall times; it may cross midnight) or, when a
condition is given, the time that condition is true (its edges come from the HA layer's
re-evaluation; unknown = as last known, never known = not night). At night every look is capped
at the night brightness; states listed under *hide* are hidden (held until the night ends),
*needs you* only if it is listed. A house Night applies to every alert without its own; an
alert's own Night overrides it, and "never dim" opts that alert out.

Runs last among the whole-alert modifiers (``runs_last``), so it caps whatever the others leave.
Edges are exact next-run times, DST included: a wall time that doesn't exist that night means the
first instant after it, an ambiguous one the first.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any, ClassVar

from ..model import Hold, Shown
from ..schema import (
    BOOLEAN,
    CONDITION,
    NUMBER,
    SELECT,
    TIME,
    Field,
    FieldError,
    condition_id,
    parse_time,
)
from ._common import STATE_OPTIONS, states_of, unknown_note
from .base import BlockKind, EvalContext, Modified, Scope, Stage

HOLD_KIND = "night"


class Night(BlockKind):
    kind = "night"
    stages = frozenset({Stage.MODIFIER})
    scope = Scope.ALERT
    house = True
    runs_last = True
    order = 50
    title = "Night"
    description = "Dims every look at night; can hide some states until morning."
    schema = (
        Field("start", TIME, "From", default="22:00:00"),
        Field("end", TIME, "Until", default="07:00:00"),
        Field("when", CONDITION, "Or while",
              description="Instead of the times: night while all of these are true."),
        Field("level", NUMBER, "Night brightness", minimum=1, maximum=100, integer=True,
              unit="%", slider=True, default=10),
        Field("hide", SELECT, "Hide at night", multiple=True, options=STATE_OPTIONS,
              description="These states don't show at night. Needs you shows unless listed."),
        Field("never_dim", BOOLEAN, "Never dim this alert", default=False,
              description="On an alert's own Night: leave this alert as it is at night."),
    )

    example: ClassVar[dict[str, Any]] = {"start": "22:00:00", "end": "07:00:00", "level": 10,
                                         "hide": ["scheduled"], "never_dim": False}

    @classmethod
    def validate(cls, settings) -> list[FieldError]:
        if not settings.get("when") and settings.get("start") == settings.get("end"):
            return [FieldError("end", "must differ from the start")]
        return []

    # --- the window --------------------------------------------------------------------------

    def _windows(self, ctx: EvalContext) -> list[tuple[datetime, datetime]]:
        """The night windows around now (yesterday's to tomorrow's), as instants."""
        start, end = parse_time(self.settings["start"]), parse_time(self.settings["end"])
        crosses = end <= start
        windows = []
        for offset in (-1, 0, 1):
            day: date = ctx.today + timedelta(days=offset)
            end_day = day + timedelta(days=1) if crosses else day
            windows.append((ctx.local(day, start), ctx.local(end_day, end)))
        return windows

    def _night(self, ctx: EvalContext) -> tuple[bool, datetime | None, dict[str, Any], tuple[str, ...]]:
        """(night now, when it ends if known, slice, notes)."""
        if self.settings.get("when"):
            cid = condition_id(self.id, "when", self.settings["when"])
            data: dict[str, Any] = dict(ctx.slice)
            if data.get("condition") != cid:
                data = {"condition": cid}
            answer = ctx.condition("when")
            notes: tuple[str, ...] = ()
            if answer.value is None:
                notes = (unknown_note("when", answer),)
            else:
                data["last"] = answer.value
            return data.get("last") is True, None, data, notes
        for start, end in self._windows(ctx):
            if start <= ctx.now < end:
                return True, end, dict(ctx.slice), ()
        return False, None, dict(ctx.slice), ()

    # --- hooks -------------------------------------------------------------------------------

    def modify(self, ctx: EvalContext, value: Shown) -> Modified:
        if self.settings.get("never_dim"):
            return Modified(value, ctx.slice)
        night, until, data, notes = self._night(ctx)
        if not night:
            return Modified(value, data, notes)
        if value.state in states_of(self.settings.get("hide")) and value.visible:
            return Modified(replace(value, visible=False,
                                    holds=(*value.holds, Hold(self.id, HOLD_KIND, until))),
                            data, notes)
        level = int(self.settings.get("level", 10))
        cap = level if value.brightness_cap is None else min(level, value.brightness_cap)
        return Modified(replace(value, brightness_cap=cap), data, notes)

    def next_run(self, ctx: EvalContext) -> datetime | None:
        if self.settings.get("never_dim") or self.settings.get("when"):
            return None
        edges = [t for window in self._windows(ctx) for t in window if t > ctx.now]
        return min(edges) if edges else None
