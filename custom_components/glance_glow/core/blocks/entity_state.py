"""Entity state (input): one rule, a condition → a state.

While the condition is true the block proposes its state; false proposes nothing; unknown (an
entity unavailable or missing) holds the last proposal, or nothing if there was none. Several
rules (scheduled / running / finished) are several blocks: the most urgent true one wins.

Each stretch of "true" is one occurrence: its ``since`` and ``key`` are set when the condition
becomes true and kept in the slice, so a restart while it is still true keeps them (an
acknowledged occurrence stays acknowledged). Editing the condition starts it fresh.
"""

from __future__ import annotations

from typing import Any

from ..model import AlertState, Proposal
from ..schema import CONDITION, SELECT, TEXT, Field, condition_id
from ._common import STATE_OPTIONS, change_time, iso, parse_dt, unknown_note
from .base import BlockKind, EvalContext, Proposed, Stage

DEFAULT_REASON = "Condition met"
HELD = " (held: condition unknown)"


class EntityState(BlockKind):
    kind = "entity_state"
    stages = frozenset({Stage.INPUT})
    order = 10
    title = "Entity state"
    description = "Shows a state while Home Assistant conditions are true."
    schema = (
        Field("when", CONDITION, "When", required=True,
              description="All of these must be true."),
        Field("state", SELECT, "State", default="needs_you",
              options=STATE_OPTIONS),
        Field("reason", TEXT, "Reason", description="Shown with the state, e.g. Finished."),
    )

    def propose(self, ctx: EvalContext) -> Proposed:
        answer = ctx.condition("when")
        cid = condition_id(self.id, "when", self.settings["when"])
        data: dict[str, Any] = dict(ctx.slice)
        if data.get("condition") != cid:
            data = {"condition": cid}  # new or edited condition: start fresh
        if answer.value is True:
            if not data.get("active"):
                since = change_time(answer, ctx.now)
                data = {"condition": cid, "active": True, "since": iso(since),
                        "key": since.isoformat()}
            return Proposed(self._proposal(data), data)
        if answer.value is False:
            return Proposed(None, {"condition": cid})
        notes = (unknown_note("when", answer),)
        if data.get("active"):
            return Proposed(self._proposal(data, held=True), data, notes)
        return Proposed(None, data, notes)

    def _proposal(self, data: dict[str, Any], held: bool = False) -> Proposal:
        reason = self.settings.get("reason") or DEFAULT_REASON
        since = parse_dt(data["since"])
        assert since is not None
        return Proposal(self.id, AlertState(self.settings["state"]), data["key"], since,
                        reason + (HELD if held else ""))
