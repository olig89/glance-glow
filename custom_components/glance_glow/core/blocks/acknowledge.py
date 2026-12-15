"""Acknowledge (modifier per proposal + reaction): "seen it, stop showing this one".

As a reaction: a configured gesture (``press`` by default), or the ``acknowledge`` gesture that
the alert's acknowledge button and ``glance_glow.acknowledge`` send, in one of its states (any by
default), acknowledges what the alert was showing at press time: it stores ``(source block, key)``
and asks the engine to tell that input (``consume``: a Latch clears, a Calendar remembers the
occurrence). A snoozed alert still has its proposal underneath, so acknowledging it acknowledges
that (and the snooze ends with it).

As a modifier: hides an acknowledged proposal while its key is the same. A lower-urgency input
that is still valid then shows. **An acknowledgement lasts as long as its occurrence**: an entry is
kept while its source still proposes that key (``ctx.proposals``, every input's proposal in this
evaluation), and pruned once it hasn't for 7 days.

Its slice survives the alert's *off* mode (only inputs forget), so an occurrence acknowledged
before turning an alert off stays acknowledged when it's turned back on.
"""

from __future__ import annotations

from ..model import (
    GESTURE_ACKNOWLEDGE,
    GESTURE_LONG_PRESS,
    GESTURE_PRESS,
    AlertState,
    Proposal,
    ReactResult,
)
from ..schema import SELECT, Field
from ._common import GESTURE_OPTIONS, STATE_OPTIONS, iso, prune_acknowledged, states_of
from .base import BlockKind, EvalContext, Modified, Scope, Stage


def pruned(ctx: EvalContext) -> list[list[str]]:
    """The acknowledged set ``[source, key, acknowledged at, last seen]``, pruned."""
    current = {(p.source_block_id, p.key) for p in ctx.proposals}
    return prune_acknowledged(ctx.slice.get("acked"), ctx.now, current, 2)


class Acknowledge(BlockKind):
    kind = "acknowledge"
    stages = frozenset({Stage.MODIFIER, Stage.REACTION})
    scope = Scope.PROPOSAL
    order = 20
    provides_gestures = frozenset({GESTURE_PRESS, GESTURE_LONG_PRESS, GESTURE_ACKNOWLEDGE})
    title = "Acknowledge"
    description = ("A press says \"seen it\": the alert stops showing this occurrence. The "
                   "acknowledge button and action always work.")
    schema = (
        Field("states", SELECT, "In states", multiple=True, options=STATE_OPTIONS,
              description="Empty: in any state."),
        Field("gestures", SELECT, "Gestures", multiple=True, options=GESTURE_OPTIONS,
              default=[GESTURE_PRESS],
              description="Physical button gestures that acknowledge."),
    )

    def modify(self, ctx: EvalContext, value: Proposal) -> Modified:
        acked = pruned(ctx)
        data = {"acked": acked}
        if any(entry[:2] == [value.source_block_id, value.key] for entry in acked):
            return Modified(None, data)
        return Modified(value, data)

    def react(self, ctx: EvalContext, gesture: str) -> ReactResult:
        shown = ctx.previous
        if gesture != GESTURE_ACKNOWLEDGE and gesture not in self.settings.get("gestures", ()):
            return ReactResult(ctx.slice)
        if shown is None or shown.state is AlertState.OFF or shown.key is None \
                or shown.source_block_id is None:
            return ReactResult(ctx.slice)
        states = states_of(self.settings.get("states"))
        if states and shown.state not in states:
            return ReactResult(ctx.slice)
        acked = [entry for entry in pruned(ctx)
                 if entry[:2] != [shown.source_block_id, shown.key]]
        acked.append([shown.source_block_id, shown.key, iso(ctx.now), iso(ctx.now)])
        return ReactResult({"acked": acked}, handled=True, consume=True)
