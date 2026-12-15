"""Light (output): shows the alert's state on one or more lights.

Each light is claimed with the alert's looks for what it shows (scaled by the light's **resting
level**, a house setting, then capped by the alert's brightness cap, e.g. Night's), or with None
while the alert shows nothing (off, hidden by a snooze or by Night). Arbitration
(``first_live_claim_wins``) then decides each light among every alert: a Test wins outright, only
live alerts claim, the first in the house list with something to show wins, and a light no live
alert shows anything on is turned off (on the first evaluation after a start, only lights Glance
Glow had lit).

**Attention.** A look's attention (``flash``, ``brighten``, ``none``, or ``default``: the light's
own setting) says how its state draws the eye when it starts. It is resolved per light (one claim
per light, so lights with different defaults are fine), from the first look of the set whose
attention isn't ``none`` (a set's other looks only alternate). A ``brighten`` claim carries
``brighten_pct`` (the light's brighten level, at most twice the alert's cap, never below the
resting brightness) and ``brighten_seconds``.

**Flash token.** A claim whose attention isn't ``none`` carries a token naming the occurrence
(the winning input, its key, the state and its ``since``), so the driver plays the attention once
when it sees a new token: not again on the next evaluation, not when Night caps it, not when a
snooze ends, not after a restart (the driver primes its cache then). A Test has its own token
(``test:<token>``), so it plays once per Test. Without an attention the token is None. Press
feedback is not a token: the HA layer gives it itself, once it knows the press was handled in a
live alert.

**The old per-block scale** (0.1's *Brightness scale*) is no longer edited, but saving keeps it in
the stored settings: ``migrate_scales`` turns it into the lights' resting levels when the house
is loaded, and a light with a ``House.lights`` entry ignores it. Going back to 0.1 shows that old
scale again, not a resting level set since.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, ClassVar

from ..model import (
    ATTENTION_BRIGHTEN,
    ATTENTION_DEFAULT,
    ATTENTION_NONE,
    NO_LIGHT_SETTINGS,
    Claim,
    Claims,
    House,
    LightSettings,
    LookSet,
    Shown,
)
from ..schema import ENTITY, Field
from .base import BlockKind, EvalContext, Stage

KIND = "light"

# Entries of a light's effect_list that mean "no effect" (the look editor has its own "none").
NO_EFFECT_NAMES = frozenset({"none", "off"})


def flash_token(shown: Shown) -> str:
    since = shown.since.isoformat() if shown.since is not None else ""
    return f"{shown.source_block_id or ''}|{shown.key or ''}|{shown.state.value}|{since}"


def resolve_attention(looks: LookSet, light: LightSettings) -> str:
    """The attention a light plays for ``looks``: the first look whose attention (``default``
    meaning the light's own) isn't ``none``; else ``none``."""
    for look in looks.looks:
        attention = light.attention if look.attention == ATTENTION_DEFAULT else look.attention
        if attention != ATTENTION_NONE:
            return attention
    return ATTENTION_NONE


def _old_scale(settings: Mapping[str, Any]) -> int:
    """A Light block's stored 0.1 scale (1-100), or 100 when there is none (or it's unusable)."""
    scale = settings.get("scale", 100)
    if isinstance(scale, bool) or not isinstance(scale, (int, float)) \
            or scale != int(scale) or not 1 <= scale <= 100:
        return 100
    return int(scale)


class Light(BlockKind):
    kind = KIND
    stages = frozenset({Stage.OUTPUT})
    output_kind = "light"
    order = 10
    title = "Light"
    description = ("Shows the alert on lights Glance Glow owns: each state's look, dimmed at "
                   "night, off when there is nothing to show. For lights a Room Routines room "
                   "controls, use the Room Routines light block.")
    schema = (
        Field("lights", ENTITY, "Lights", required=True, multiple=True, domains=("light",),
              description="In order. Not lights a Room Routines room controls: those go in a "
                          "Room Routines light block. Each light's resting level and attention "
                          "are set under House, Lights."),
    )
    example: ClassVar[dict[str, Any]] = {"lights": ["light.indicator_1"]}

    def light_settings(self, ctx: EvalContext, light: str) -> LightSettings:
        """The light's house settings; with no entry, the block's old scale as its resting
        level (only before ``migrate_scales`` has run, e.g. in a bare engine)."""
        settings = ctx.lights.get(light)
        if settings is not None:
            return settings
        scale = _old_scale(self.settings)
        return NO_LIGHT_SETTINGS if scale == 100 else replace(NO_LIGHT_SETTINGS,
                                                              resting_level=scale)

    @staticmethod
    def looks_for(shown: Shown, light: LightSettings = NO_LIGHT_SETTINGS) -> LookSet | None:
        """The looks to send for ``shown`` on a light: None when it shows nothing."""
        if not shown.visible or shown.looks is None:
            return None
        looks = shown.looks
        if light.resting_level != 100:
            looks = looks.scaled(light.resting_level / 100)
        return looks.capped(shown.brightness_cap)

    def render(self, ctx: EvalContext, shown: Shown) -> Claims:
        lights = dict.fromkeys(self.settings["lights"])  # ordered, without repeats
        return tuple(self._claim(ctx, shown, light) for light in lights)

    def _claim(self, ctx: EvalContext, shown: Shown, target: str) -> Claim:
        light = self.light_settings(ctx, target)
        looks = self.looks_for(shown, light)
        if looks is None or shown.looks is None:
            return self.claim(ctx, target, looks)
        attention = resolve_attention(shown.looks, light)
        if attention == ATTENTION_NONE:
            return self.claim(ctx, target, looks)
        claim = replace(self.claim(ctx, target, looks, flash_token(shown)), attention=attention)
        if attention == ATTENTION_BRIGHTEN:
            claim = replace(claim, brighten_pct=light.brighten_pct(looks.looks[0].brightness,
                                                                    shown.brightness_cap),
                            brighten_seconds=float(light.brighten_seconds))
        return claim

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


def light_targets(house: House) -> list[str]:
    """Every light some alert's Light block names (house alert order, then block order, then
    the block's light order), without repeats."""
    found: dict[str, None] = {}
    for alert in house.alerts:
        for block in alert.blocks:
            if block.kind != KIND:
                continue
            lights = block.settings.get("lights")
            if isinstance(lights, Sequence) and not isinstance(lights, str):
                found.update(dict.fromkeys(x for x in lights if isinstance(x, str)))
    return list(found)


def migrate_scales(house: House) -> tuple[House, list[str]]:
    """0.1's per-block *Brightness scale* → the lights' resting levels.

    Each light without a ``House.lights`` entry takes the scale of the first Light block that
    names it with a scale other than 100 (house alert order, then block order, then the block's
    light order). Lights whose blocks all say 100 (or nothing) get no entry: they resolve to
    resting 100 anyway. The stored scales are left in place (a downgrade keeps them). Returns the
    house and a warning per light that two blocks gave different scales (one of them now shows
    differently than in 0.1). Persisted at the next save."""
    taken: dict[str, int] = {}
    seen: dict[str, list[tuple[str, int]]] = {}
    for alert in house.alerts:
        for block in alert.blocks:
            if block.kind != KIND:
                continue
            lights = block.settings.get("lights")
            if not isinstance(lights, Sequence) or isinstance(lights, str):
                continue
            scale = _old_scale(block.settings)
            for light in dict.fromkeys(lights):
                if not isinstance(light, str) or light in house.lights:
                    continue
                seen.setdefault(light, []).append((alert.name, scale))
                if scale != 100:
                    taken.setdefault(light, scale)
    if not taken:
        return house, []
    warnings = [
        f"{light} had different brightness scales on different Light blocks "
        f"({', '.join(f'{name}: {scale} %' for name, scale in scales)}); its resting level is "
        f"now {taken[light]} % on all of them (House, Lights)"
        for light, scales in seen.items()
        if light in taken and len({scale for _, scale in scales}) > 1]
    lights = {**house.lights,
              **{light: replace(NO_LIGHT_SETTINGS, resting_level=scale)
                 for light, scale in taken.items()}}
    return replace(house, lights=lights), warnings
