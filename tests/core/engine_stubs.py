"""Stub blocks for the engine's contract tests: the hard cases the real blocks (lane A) will meet.

Each behaves like its real counterpart only as far as a contract test needs.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from custom_components.glance_glow.core.blocks.base import (
    BlockKind,
    EvalContext,
    Modified,
    Proposed,
    Scope,
    Stage,
)
from custom_components.glance_glow.core.model import (
    GESTURE_LONG_PRESS,
    GESTURE_PRESS,
    AlertState,
    Look,
    LookSet,
    Proposal,
    ReactResult,
    RunAction,
    Shown,
)
from custom_components.glance_glow.core.schema import (
    ACTION,
    BOOLEAN,
    CONDITION,
    ENTITY,
    LOOK,
    NUMBER,
    OBJECTS,
    SELECT,
    TEXT,
    Field,
    Option,
)

from .stubs import STATE_OPTIONS, StubAcknowledge, StubInput, StubLight


class StubLatch(BlockKind):
    """Set when ``set`` becomes true from a known false; cleared by ``clear`` or by consume."""

    kind = "stub_latch"
    stages = frozenset({Stage.INPUT})
    schema = (Field("set", CONDITION, required=True), Field("clear", CONDITION),
              Field("state", SELECT, options=STATE_OPTIONS, default="needs_you"))

    def propose(self, ctx: EvalContext) -> Proposed:
        latched = ctx.slice.get("latched")
        was = ctx.slice.get("last_set")
        now_set = ctx.condition("set").value
        if ctx.condition("clear").value:
            latched = None
        elif now_set is True and was is False:
            latched = {"since": ctx.now.isoformat(), "key": ctx.now.isoformat()}
        new_slice = {"latched": latched, "last_set": was if now_set is None else now_set}
        if latched is None:
            return Proposed(None, new_slice)
        return Proposed(Proposal(self.id, AlertState(self.settings["state"]), latched["key"],
                                 datetime.fromisoformat(latched["since"]), "Latched"), new_slice)

    def consume(self, ctx: EvalContext, proposal: Proposal):
        return {**ctx.slice, "latched": None}


class StubCalendarInput(BlockKind):
    """Today's events whose title starts with a kind's pattern; two kinds → a two-look LookSet."""

    kind = "stub_cal_input"
    stages = frozenset({Stage.INPUT})
    schema = (Field("calendar", ENTITY, domains=("calendar",), required=True),
              Field("kinds", OBJECTS, required=True,
                    fields=(Field("pattern", TEXT, required=True), Field("look", LOOK, required=True))))

    def propose(self, ctx: EvalContext) -> Proposed:
        kinds = [k for k in self.settings["kinds"]
                 if any(e.summary.startswith(k["pattern"]) and e.start == ctx.today for e in ctx.events())]
        if not kinds:
            return Proposed(None, ctx.slice)
        key = f"{ctx.today.isoformat()}:{'+'.join(k['pattern'] for k in kinds)}"
        if key in ctx.slice.get("acked", []):
            return Proposed(None, ctx.slice)
        looks = LookSet(tuple(Look.from_dict(k["look"]) for k in kinds), period=3)
        return Proposed(Proposal(self.id, AlertState.HEADS_UP, key, ctx.now, "Collection tomorrow", looks),
                        ctx.slice)

    def consume(self, ctx: EvalContext, proposal: Proposal):
        return {**ctx.slice, "acked": [*ctx.slice.get("acked", []), proposal.key]}


class StubNight(BlockKind):
    """Caps every look at ``level`` while ``when`` is true (always, without ``when``)."""

    kind = "stub_night_cap"
    stages = frozenset({Stage.MODIFIER})
    scope = Scope.ALERT
    house = True
    runs_last = True
    schema = (Field("level", NUMBER, minimum=1, maximum=100, integer=True, default=10),
              Field("never_dim", BOOLEAN, default=False), Field("when", CONDITION))

    def modify(self, ctx: EvalContext, value: Shown) -> Modified:
        if self.settings.get("never_dim"):
            return Modified(value, ctx.slice)
        if self.settings.get("when") and ctx.condition("when").value is not True:
            return Modified(value, ctx.slice)
        cap = min(self.settings["level"], value.brightness_cap or 100)
        return Modified(replace(value, brightness_cap=cap, reason=value.reason + "+night"), ctx.slice)


class StubTrace(BlockKind):
    """A whole-alert modifier that only marks the reason (to see the order)."""

    kind = "stub_trace"
    stages = frozenset({Stage.MODIFIER})
    scope = Scope.ALERT

    def modify(self, ctx: EvalContext, value: Shown) -> Modified:
        return Modified(replace(value, reason=value.reason + "+trace"), ctx.slice)


class StubExplode(BlockKind):
    """A per-proposal modifier that raises while ``when`` is true."""

    kind = "stub_explode"
    stages = frozenset({Stage.MODIFIER})
    scope = Scope.PROPOSAL
    schema = (Field("when", CONDITION, required=True),)

    def modify(self, ctx: EvalContext, value):
        if ctx.condition("when").value:
            raise RuntimeError("boom")
        return Modified(value, {"calls": ctx.slice.get("calls", 0) + 1})


class StubBrokenInput(BlockKind):
    kind = "stub_broken_input"
    stages = frozenset({Stage.INPUT})

    def propose(self, ctx: EvalContext) -> Proposed:
        raise ValueError("no input today")


class StubBrokenOutput(BlockKind):
    kind = "stub_broken_output"
    stages = frozenset({Stage.OUTPUT})
    output_kind = "light"

    def render(self, ctx: EvalContext, shown: Shown):
        raise ValueError("no output today")


class StubBrokenReaction(BlockKind):
    kind = "stub_broken_reaction"
    stages = frozenset({Stage.REACTION})
    provides_gestures = frozenset({GESTURE_PRESS})

    def react(self, ctx: EvalContext, gesture: str) -> ReactResult:
        raise ValueError("no reaction today")


class StubRunAction(BlockKind):
    """Runs an action on ``gesture`` in the given states."""

    kind = "stub_run_action"
    stages = frozenset({Stage.REACTION})
    provides_gestures = frozenset({GESTURE_PRESS, GESTURE_LONG_PRESS})
    schema = (Field("action", ACTION, required=True),
              Field("gesture", SELECT, default=GESTURE_PRESS,
                    options=(Option(GESTURE_PRESS, "Press"), Option(GESTURE_LONG_PRESS, "Long press"))),
              Field("states", SELECT, multiple=True, options=(Option("off", "off"), *STATE_OPTIONS)))

    def react(self, ctx: EvalContext, gesture: str) -> ReactResult:
        state = ctx.previous.state if ctx.previous else AlertState.OFF
        states = self.settings.get("states")
        if gesture != self.settings["gesture"] or (states and state.value not in states):
            return ReactResult(ctx.slice)
        return ReactResult({"runs": ctx.slice.get("runs", 0) + 1},
                           (RunAction(actions=tuple(self.settings["action"])),), handled=True)


class StubTicker(BlockKind):
    """An input with a next run (a calendar's show time)."""

    kind = "stub_ticker"
    stages = frozenset({Stage.INPUT})

    def propose(self, ctx: EvalContext) -> Proposed:
        return Proposed(None, ctx.slice)

    def next_run(self, ctx: EvalContext):
        return ctx.now + timedelta(minutes=int(self.settings.get("minutes", 10)))


class StubChatty(BlockKind):
    """An input that proposes nothing but leaves notes (incl. its calendar status) and an effect."""

    kind = "stub_chatty"
    stages = frozenset({Stage.INPUT})

    def propose(self, ctx: EvalContext) -> Proposed:
        notes = ("no kind matched: Glass",)
        if ctx.calendar_status():
            notes += (f"calendar: {ctx.calendar_status()}",)
        return Proposed(None, ctx.slice, notes=notes,
                        effects=(RunAction(actions=({"action": "script.chatty"},)),))


class StubShownTimer(BlockKind):
    """Wants a run five minutes after the shown state's since (what Timeout needs)."""

    kind = "stub_shown_timer"
    stages = frozenset({Stage.INPUT})

    def propose(self, ctx: EvalContext) -> Proposed:
        assert ctx.shown is None  # only set for render and next_run
        return Proposed(None, ctx.slice)

    def next_run(self, ctx: EvalContext):
        if ctx.shown is None or not ctx.shown.visible:
            return None
        return ctx.shown.since + timedelta(minutes=5)


ENGINE_KINDS = (StubInput, StubAcknowledge, StubLight, StubLatch, StubCalendarInput, StubNight,
                StubTrace, StubExplode, StubBrokenInput, StubBrokenOutput, StubBrokenReaction,
                StubRunAction, StubTicker, StubChatty, StubShownTimer)
