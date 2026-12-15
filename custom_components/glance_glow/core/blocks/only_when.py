"""Only when (modifier, per proposal): a proposal shows only while Home Assistant conditions are
true ("…and this").

Not true → the proposal is hidden. Unknown → as last known (kept in the slice); never known yet →
hidden (fail closed: never show wrongly). Optionally it applies only **below** a state, so
anything from that state up always shows (*needs you* gets through when nobody is home).
"""

from __future__ import annotations

from typing import Any

from ..model import AlertState, Proposal
from ..schema import CONDITION, SELECT, Field, condition_id
from ._common import STATE_OPTIONS, unknown_note
from .base import BlockKind, EvalContext, Modified, Scope, Stage


class OnlyWhen(BlockKind):
    kind = "only_when"
    stages = frozenset({Stage.MODIFIER})
    scope = Scope.PROPOSAL
    order = 10
    title = "Only when"
    description = "Shows the alert only while Home Assistant conditions are true."
    schema = (
        Field("when", CONDITION, "Only when", required=True,
              description="All of these must be true."),
        Field("applies_below", SELECT, "Applies below", options=STATE_OPTIONS,
              description="Optional: states from this one up always show."),
    )

    def modify(self, ctx: EvalContext, value: Proposal) -> Modified:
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
        below = self.settings.get("applies_below")
        if below and value.state.urgency >= AlertState(below).urgency:
            return Modified(value, data, notes)
        return Modified(value if data.get("last") is True else None, data, notes)
