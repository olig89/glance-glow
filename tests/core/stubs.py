"""Stub block kinds for core tests. Not shipped: the real kinds live in core/blocks/ (lane A)."""

from __future__ import annotations

from typing import Any, ClassVar

from custom_components.glance_glow.core.blocks.base import (
    BlockKind,
    EvalContext,
    Modified,
    Proposed,
    Scope,
    Stage,
)
from custom_components.glance_glow.core.model import (
    GESTURE_ACKNOWLEDGE,
    GESTURE_PRESS,
    AlertState,
    Proposal,
    ReactResult,
    Shown,
)
from custom_components.glance_glow.core.schema import (
    CONDITION,
    ENTITY,
    LOOK,
    OBJECTS,
    SELECT,
    TEXT,
    Field,
    FieldError,
    Option,
)

STATE_OPTIONS = tuple(Option(s.value, s.value) for s in AlertState if s is not AlertState.OFF)


class StubInput(BlockKind):
    """Proposes ``state`` while its condition is true."""

    kind = "stub_input"
    stages = frozenset({Stage.INPUT})
    title = "Stub input"
    schema = (Field("when", CONDITION, required=True),
              Field("state", SELECT, options=STATE_OPTIONS, default="needs_you"))

    def propose(self, ctx: EvalContext) -> Proposed:
        if ctx.condition("when").value:
            return Proposed(Proposal(self.id, AlertState(self.settings["state"]), "k", ctx.now), ctx.slice)
        return Proposed(None, ctx.slice)


class StubAcknowledge(BlockKind):
    """Dual stage: hides an acknowledged proposal; reacts to press and acknowledge."""

    kind = "stub_acknowledge"
    stages = frozenset({Stage.MODIFIER, Stage.REACTION})
    scope = Scope.PROPOSAL
    title = "Stub acknowledge"
    provides_gestures = frozenset({GESTURE_PRESS, GESTURE_ACKNOWLEDGE})

    def modify(self, ctx: EvalContext, value: Proposal | None) -> Modified:
        acked = ctx.slice.get("acked", [])
        if value is not None and [value.source_block_id, value.key] in acked:
            return Modified(None, ctx.slice)
        return Modified(value, ctx.slice)

    def react(self, ctx: EvalContext, gesture: str) -> ReactResult:
        shown = ctx.previous
        if gesture not in self.provides_gestures or shown is None or shown.key is None:
            return ReactResult(ctx.slice)
        acked = [*ctx.slice.get("acked", []), [shown.source_block_id, shown.key]]
        return ReactResult({**ctx.slice, "acked": acked}, handled=True, consume=True)


class StubNight(BlockKind):
    kind = "stub_night"
    stages = frozenset({Stage.MODIFIER})
    scope = Scope.ALERT
    house = True
    runs_last = True
    title = "Stub night"

    def modify(self, ctx: EvalContext, value: Shown) -> Modified:
        return Modified(value, ctx.slice)


class StubLight(BlockKind):
    kind = "stub_light"
    stages = frozenset({Stage.OUTPUT})
    output_kind = "light"
    title = "Stub light"
    schema = (Field("lights", ENTITY, multiple=True, domains=("light",), required=True),)

    def render(self, ctx: EvalContext, shown: Shown):
        return tuple(self.claim(ctx, light, shown.effective_looks) for light in self.settings["lights"])


class StubCalendar(BlockKind):
    """A list of objects with a nested look, and its own validation."""

    kind = "stub_calendar"
    stages = frozenset({Stage.INPUT})
    title = "Stub calendar"
    schema = (Field("calendar", ENTITY, domains=("calendar",), required=True),
              Field("kinds", OBJECTS, required=True, fields=(
                  Field("pattern", TEXT, required=True), Field("look", LOOK))))
    example: ClassVar[dict[str, Any]] = {"calendar": "calendar.waste_collection",
                                         "kinds": [{"pattern": "Paper"}]}

    @classmethod
    def validate(cls, settings):
        return [FieldError(f"kinds[{i}].pattern", "must not start with !")
                for i, k in enumerate(settings["kinds"]) if k["pattern"].startswith("!")]

    def propose(self, ctx: EvalContext) -> Proposed:
        return Proposed(None, ctx.slice)


STUB_KINDS = (StubInput, StubAcknowledge, StubNight, StubLight, StubCalendar)
