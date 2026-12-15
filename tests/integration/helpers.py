"""Shared pieces for the Home Assistant layer tests: stub block kinds, a recording driver, and
setting up an entry with a given house and stored runtime state."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.glance_glow.const import DOMAIN, STORE_KEY
from custom_components.glance_glow.core.arbitration import Decision
from custom_components.glance_glow.core.blocks.base import BlockKind, EvalContext, Stage
from custom_components.glance_glow.core.model import (
    BlockConfig,
    ConditionAnswer,
    Shown,
)
from custom_components.glance_glow.core.schema import ENTITY, Field, condition_id
from custom_components.glance_glow.core.state import RuntimeState
from custom_components.glance_glow.drivers import OutputDriver
from tests.core.engine_stubs import ENGINE_KINDS


class FlashLight(BlockKind):
    """A light output whose flash token is the shown occurrence (as the real Light's)."""

    kind = "flash_light"
    stages = frozenset({Stage.OUTPUT})
    output_kind = "light"
    schema = (Field("lights", ENTITY, multiple=True, domains=("light",), required=True),)

    def render(self, ctx: EvalContext, shown: Shown):
        token = f"{shown.key}@{shown.since}" if shown.visible else None
        return tuple(self.claim(ctx, light, shown.effective_looks, token)
                     for light in self.settings["lights"])


TEST_KINDS = (*ENGINE_KINDS, FlashLight)


class RecordingDriver(OutputDriver):
    """Sends only changes, flashes a new token unless restarting, and records every send."""

    output_kind = "light"
    instances: list[RecordingDriver] = []

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(hass)
        self.sends: list[tuple[str, Any, bool, bool]] = []  # target, looks, flash, restart
        self.flashes: list[list[str]] = []
        self.caps: list[int | None] = []  # the cap given with each press feedback
        self.sent: dict[str, tuple[Any, str | None]] = {}
        self.applies: list[bool] = []  # the restart flag of every decision handed over
        self.stopped = False
        RecordingDriver.instances.append(self)

    async def async_apply(self, decision: Decision, lit: Collection[str],
                          restart: bool, claimed: Collection[str] = ()) -> Collection[str]:
        self.applies.append(restart)
        now_lit = set(lit)
        for target, claim in decision.items():
            looks = claim.looks if claim else None
            token = claim.flash_token if claim else None
            if self.sent.get(target) == (looks, token):
                continue
            old_token = self.sent.get(target, (None, None))[1]
            flash = not restart and token is not None and token != old_token
            self.sent[target] = (looks, token)
            self.sends.append((target, looks, flash, restart))
            if looks is None:
                now_lit.discard(target)
            else:
                now_lit.add(target)
        return now_lit

    async def async_flash(self, targets: Iterable[str], cap: int | None = None) -> None:
        self.flashes.append(list(targets))
        self.caps.append(cap)

    async def async_stop(self) -> None:
        self.stopped = True


def block(block_id: str, kind: str, **settings: Any) -> dict[str, Any]:
    return BlockConfig(block_id, kind, settings).to_dict()


def alert(alert_id: str, *blocks: dict[str, Any], name: str | None = None) -> dict[str, Any]:
    return {"id": alert_id, "name": name or alert_id, "looks": {}, "blocks": list(blocks),
            "button": None}


def house(*alerts: dict[str, Any]) -> dict[str, Any]:
    return {"alerts": list(alerts), "house_blocks": [], "default_snooze_minutes": 60}


def cond(entity_id: str, state: str = "on") -> list[dict[str, Any]]:
    return [{"condition": "state", "entity_id": entity_id, "state": state}]


def answer(block_id: str, path: str, conditions: list[dict[str, Any]],
           value: bool | None) -> dict[str, ConditionAnswer]:
    return {condition_id(block_id, path, conditions): ConditionAnswer(value)}


def stored(hass_storage: dict[str, Any], state: RuntimeState | dict[str, Any]) -> None:
    data = state.to_dict() if isinstance(state, RuntimeState) else state
    hass_storage[STORE_KEY] = {"version": 1, "minor_version": 1, "key": STORE_KEY, "data": data}


async def setup_entry(hass: HomeAssistant, options: dict[str, Any]) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Glance Glow", data={}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
