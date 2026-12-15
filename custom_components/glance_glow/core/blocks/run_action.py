"""Run an action (reaction): a gesture in a state runs Home Assistant actions.

"When idle, start the programme in the cheapest window; when finished, acknowledge" is a Run an
action for *off* plus an Acknowledge. The action is a list of HA actions as the action editor
stores it, with static values only (templates come later). Returns a ``RunAction`` effect, which
the HA layer runs (a dry run in log only). The state is the one at press time.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ..model import GESTURE_LONG_PRESS, GESTURE_PRESS, AlertState, ReactResult
from ..model import RunAction as RunActionEffect
from ..schema import ACTION, SELECT, Field, FieldError
from ._common import GESTURE_OPTIONS, PRESS_STATE_OPTIONS, states_of
from .base import BlockKind, EvalContext, Stage

TEMPLATE_MARKERS = ("{{", "{%", "{#")


def _strings(value: Any) -> Iterator[str]:
    """Every string in an action list, dict keys included, at any depth."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


class RunAnAction(BlockKind):
    kind = "run_action"
    stages = frozenset({Stage.REACTION})
    order = 10
    provides_gestures = frozenset({GESTURE_PRESS, GESTURE_LONG_PRESS})
    title = "Run an action"
    description = "A press in a state runs Home Assistant actions (a script, a button press)."
    schema = (
        Field("action", ACTION, "Action", required=True),
        Field("states", SELECT, "In states", multiple=True, options=PRESS_STATE_OPTIONS,
              description="Empty: in any state, off included."),
        Field("gestures", SELECT, "Gestures", multiple=True, options=GESTURE_OPTIONS,
              default=[GESTURE_PRESS]),
    )

    @classmethod
    def validate(cls, settings) -> list[FieldError]:
        if any(marker in text for text in _strings(settings.get("action"))
               for marker in TEMPLATE_MARKERS):
            return [FieldError("action", "templates aren't supported yet: use fixed values")]
        return []

    def react(self, ctx: EvalContext, gesture: str) -> ReactResult:
        if gesture not in self.settings.get("gestures", ()):
            return ReactResult(ctx.slice)
        state = ctx.previous.state if ctx.previous is not None else AlertState.OFF
        states = states_of(self.settings.get("states"))
        if states and state not in states:
            return ReactResult(ctx.slice)
        return ReactResult(ctx.slice, (RunActionEffect(actions=tuple(self.settings["action"])),),
                           handled=True)
