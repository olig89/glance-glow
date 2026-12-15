"""Latch (input): set by one thing, cleared by another, remembered across restarts.

The latch sets when its *set* condition **becomes** true from a known false, and clears when its
*clear* condition becomes true from a known false (both at once: clear wins). Acknowledging it
clears it too (``consume``). Unknown answers never count as a change: the last known answer per
condition is kept (``last_seen``), so a condition that comes back known and true, after HA was
restarting or an entity was unavailable, counts as becoming true when it was last seen false
(catch-up: the washing finished while HA restarted). With nothing seen yet, nothing fires. A door
opened and shut entirely while HA was down is missed.

A new *set* while latched starts a new occurrence (a new key: a second programme finished).
"""

from __future__ import annotations

from typing import Any

from ..model import AlertState, ConditionAnswer, Proposal
from ..schema import CONDITION, SELECT, TEXT, Field, condition_id
from ._common import STATE_OPTIONS, change_time, iso, parse_dt, unknown_note
from .base import BlockKind, EvalContext, Proposed, Slice, Stage

DEFAULT_REASON = "Latched"


class Latch(BlockKind):
    kind = "latch"
    stages = frozenset({Stage.INPUT})
    order = 20
    title = "Latch"
    description = ("Set when one thing becomes true, cleared when another does (or by "
                   "acknowledging); remembered across restarts.")
    schema = (
        Field("set", CONDITION, "Set when", required=True,
              description="The latch sets when these become true."),
        Field("clear", CONDITION, "Clear when",
              description="The latch clears when these become true."),
        Field("state", SELECT, "State", default="needs_you",
              options=STATE_OPTIONS),
        Field("reason", TEXT, "Reason", description="Shown with the state, e.g. Washing done."),
    )

    def propose(self, ctx: EvalContext) -> Proposed:
        ids = {"set": condition_id(self.id, "set", self.settings["set"])}
        if self.settings.get("clear"):
            ids["clear"] = condition_id(self.id, "clear", self.settings["clear"])
        stored = ctx.slice.get("last_seen") or {}
        last_seen = {cid: stored[cid] for cid in ids.values() if cid in stored}
        latched = ctx.slice.get("latched")
        notes: list[str] = []
        fired: dict[str, ConditionAnswer | None] = {}
        for path, cid in ids.items():
            answer = ctx.condition(path)
            if answer.value is None:
                notes.append(unknown_note(path, answer))
                continue
            if answer.value is True and last_seen.get(cid) is False:
                fired[path] = answer
            last_seen[cid] = answer.value
        if "clear" in fired:
            latched = None
        elif "set" in fired:
            since = change_time(fired["set"], ctx.now)  # type: ignore[arg-type]
            latched = {"since": iso(since), "key": since.isoformat()}
        data = {"latched": latched, "last_seen": last_seen}
        if latched is None:
            return Proposed(None, data, tuple(notes))
        since = parse_dt(latched["since"])
        assert since is not None
        proposal = Proposal(self.id, AlertState(self.settings["state"]), latched["key"], since,
                            self.settings.get("reason") or DEFAULT_REASON)
        return Proposed(proposal, data, tuple(notes))

    def consume(self, ctx: EvalContext, proposal: Proposal) -> Slice:
        data: dict[str, Any] = dict(ctx.slice)
        latched = data.get("latched")
        if latched is not None and latched.get("key") == proposal.key:
            data["latched"] = None
        return data
