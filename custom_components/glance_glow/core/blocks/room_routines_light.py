"""Room Routines light (output): shows the alert on room lights, with Room Routines as their only
writer.

Glance Glow never writes a light a Room Routines room controls. This block asks Room Routines
(0.18.1 or later) to hold them instead: the HA layer's driver sends each alert's lights as one
hold, which Room Routines shows like one of its own Informs (in any room mode, never overwritten
by a routine, motion or a blend) and hands back when the alert shows nothing.

Each light is claimed with **one look**: the first look of what the alert shows (a hold has one
look per light; alternation stays a Light-block feature), scaled by the light's **resting level**
(a house setting), then capped by the alert's brightness cap (Night). None while the alert shows
nothing: the light leaves the hold, and Room Routines gives it back (never "off").

**Attention** is resolved per light from that first look alone (``default`` = the light's own
setting). Other than ``none``, the claim carries the occurrence's token, so the driver plays it
once: ``flash`` as Room Routines' flash when the hold starts or changes, ``brighten`` as two
replaces of the hold (``brighten_pct``, then the resting look after ``brighten_seconds``).
Arbitration is the default (first live claim wins, per light) among Glance Glow's alerts; among
Room Routines' own Informs and other integrations it is Room Routines'.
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
from .light import Light, flash_token

KIND = "room_routines_light"
OUTPUT_KIND = "room_routines"


def first_look_attention(looks: LookSet, light: LightSettings) -> str:
    """The attention of the set's first look on this light (``default``: the light's own)."""
    attention = looks.looks[0].attention
    return light.attention if attention == ATTENTION_DEFAULT else attention


class RoomRoutinesLight(BlockKind):
    kind = KIND
    stages = frozenset({Stage.OUTPUT})
    output_kind = OUTPUT_KIND
    order = 20
    title = "Room Routines light"
    description = ("Shows the alert on room lights through Room Routines (0.18.1 or later), "
                   "which holds them like its own Informs and hands them back when there is "
                   "nothing to show.")
    schema = (
        Field("lights", ENTITY, "Lights", required=True, multiple=True, domains=("light",),
              description="Lights a Room Routines room can hold. Each shows the state's first "
                          "look; its resting level and attention are set under House, Lights."),
    )
    example: ClassVar[dict[str, Any]] = {"lights": ["light.kitchen_shelf"]}

    def light_settings(self, ctx: EvalContext, light: str) -> LightSettings:
        return ctx.lights.get(light, NO_LIGHT_SETTINGS)

    @staticmethod
    def looks_for(shown: Shown, light: LightSettings = NO_LIGHT_SETTINGS) -> LookSet | None:
        """The one look to hold for ``shown`` on a light: None when it shows nothing."""
        if not shown.visible or shown.looks is None:
            return None
        looks = LookSet.single(shown.looks.looks[0])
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
        attention = first_look_attention(shown.looks, light)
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
        """As the Light block's. Room Routines takes one effect per hold: the driver sends it only
        when every light of the hold offers it."""
        return Light.look_capabilities(settings, states)


def room_light_targets(house: House) -> list[str]:
    """Every light some alert's Room Routines light block names (house alert order, then block
    order, then the block's order), without repeats."""
    found: dict[str, None] = {}
    for alert in house.alerts:
        for block in alert.blocks:
            lights = block.settings.get("lights") if block.kind == KIND else None
            if isinstance(lights, Sequence) and not isinstance(lights, str):
                found.update(dict.fromkeys(x for x in lights if isinstance(x, str)))
    return list(found)
