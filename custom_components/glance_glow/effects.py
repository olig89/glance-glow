"""Running a ``RunAction`` effect: the action list the editor stored, through Home Assistant's own
script helper (the action selector can hold any script action, not only service calls).

One ``Script`` per (block, action list), reused, so repeated presses don't pile up script objects;
those no longer configured are unloaded when the house changes.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.script import Script, async_validate_actions_config

from .const import DOMAIN

_LOGGER = logging.getLogger(__package__)


def action_key(block_id: str, actions: Sequence[Mapping[str, Any]]) -> str:
    digest = hashlib.sha256(json.dumps(list(actions), sort_keys=True, default=str).encode())
    return f"{block_id}:{digest.hexdigest()[:12]}"


def describe_actions(actions: Sequence[Mapping[str, Any]]) -> str:
    """A short description for the log and logbook: the actions' names."""
    names = [str(a.get("action") or a.get("service") or next(iter(a), "?")) for a in actions]
    return ", ".join(names) or "nothing"


class ActionRunner:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._scripts: dict[str, Script] = {}

    async def async_run(self, block_id: str, actions: Sequence[Mapping[str, Any]], name: str,
                        context: Context | None = None) -> None:
        """Run the actions. Raises on a validation or run error (the caller records it)."""
        key = action_key(block_id, actions)
        script = self._scripts.get(key)
        if script is None:
            sequence = cv.SCRIPT_SCHEMA([dict(a) for a in actions])
            sequence = await async_validate_actions_config(self.hass, sequence)
            script = Script(self.hass, sequence, name, DOMAIN, script_mode="parallel",
                            max_runs=10, log_exceptions=False, logger=_LOGGER)
            self._scripts[key] = script
        await script.async_run(context=context or Context())

    async def async_prune(self, block_ids: Collection[str]) -> None:
        """Unload scripts of blocks no longer configured."""
        keep = set(block_ids)
        for key in [k for k in self._scripts if k.rsplit(":", 1)[0] not in keep]:
            await self._scripts.pop(key).async_unload()

    async def async_stop(self) -> None:
        await self.async_prune(())
