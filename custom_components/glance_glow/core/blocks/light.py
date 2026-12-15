"""Light (output): shows the alert's state on one or more lights.

Each light is claimed with the alert's looks for what it shows (scaled by the block's brightness
scale, then capped by the alert's brightness cap, e.g. Night's), or with None while the alert
shows nothing (off, hidden by a snooze or by Night). Arbitration (``first_live_claim_wins``) then
decides each light among every alert: a Test wins outright, only live alerts claim, the first in
the house list with something to show wins, and a light no live alert shows anything on is turned
off (on the first evaluation after a start, only lights Glance Glow had lit).

**Flash token.** A look whose attention is ``flash`` asks for a flash when its state starts. The claim carries a
token naming the occurrence (the winning input, its key, the state and its ``since``), so the
driver flashes once when it sees a new token: not again on the next evaluation, not when Night
caps it, not when a snooze ends, not after a restart (the driver primes its cache then). A Test
has its own token (``test:<token>``), so it flashes once per Test. Without a flash look the token
is None. Press feedback is not a token: the HA layer flashes for a press itself, once it knows the
press was handled in a live alert.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

from ..model import ATTENTION_FLASH, Claims, LookSet, Shown
from ..schema import ENTITY, NUMBER, Field
from .base import BlockKind, EvalContext, Stage

# Entries of a light's effect_list that mean "no effect" (the look editor has its own "none").
NO_EFFECT_NAMES = frozenset({"none", "off"})


def flash_token(shown: Shown) -> str:
    since = shown.since.isoformat() if shown.since is not None else ""
    return f"{shown.source_block_id or ''}|{shown.key or ''}|{shown.state.value}|{since}"


class Light(BlockKind):
    kind = "light"
    stages = frozenset({Stage.OUTPUT})
    output_kind = "light"
    order = 10
    title = "Light"
    description = ("Shows the alert on lights Glance Glow owns: each state's look, dimmed at "
                   "night, off when there is nothing to show.")
    schema = (
        Field("lights", ENTITY, "Lights", required=True, multiple=True, domains=("light",),
              description="In order. Don't pick lights a Room Routines room controls."),
        Field("scale", NUMBER, "Brightness scale", minimum=1, maximum=100, integer=True,
              unit="%", slider=True, default=100,
              description="Scales every look's brightness on these lights (a bright bulb next "
                          "to small LEDs)."),
    )
    example: ClassVar[dict[str, Any]] = {"lights": ["light.indicator_1"], "scale": 100}

    def looks_for(self, shown: Shown) -> LookSet | None:
        """The looks to send for ``shown``: None when it shows nothing."""
        if not shown.visible or shown.looks is None:
            return None
        looks = shown.looks
        scale = self.settings.get("scale", 100)
        if scale != 100:
            looks = looks.scaled(scale / 100)
        return looks.capped(shown.brightness_cap)

    def render(self, ctx: EvalContext, shown: Shown) -> Claims:
        looks = self.looks_for(shown)
        token = None
        if looks is not None and shown.looks is not None \
                and any(look.attention == ATTENTION_FLASH for look in shown.looks.looks):
            token = flash_token(shown)
        lights = dict.fromkeys(self.settings["lights"])  # ordered, without repeats
        return tuple(self.claim(ctx, light, looks, token) for light in lights)

    @classmethod
    def look_capabilities(cls, settings: Mapping[str, Any],
                          states: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        """``effects``: every effect some of the lights offer (first light's order first; one
        entry per name, ignoring case, in the first light's spelling), for the look editor;
        ``by_light``: each light's own list. The driver sends an effect only to a light that has
        it (matched ignoring case, in that light's spelling). Lights without a state
        (unavailable, missing) are left out."""
        effects: dict[str, str] = {}  # casefolded -> first spelling
        by_light: dict[str, list[str]] = {}
        for light in settings.get("lights") or ():
            attributes = states.get(light)
            if attributes is None:
                continue
            own = [str(e) for e in attributes.get("effect_list") or ()
                   if str(e).lower() not in NO_EFFECT_NAMES]
            by_light[light] = own
            for effect in own:
                effects.setdefault(effect.casefold(), effect)
        return {"effects": list(effects.values()), "by_light": by_light}
