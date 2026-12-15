"""Running a ``RunAction`` effect: the action list the editor stored, through Home Assistant's own
script helper (the action selector can hold any script action, not only service calls).

One ``Script`` per (block, action list), reused, so repeated presses don't pile up script objects;
those no longer configured (by action key: an edited action list is a new key) are unloaded when
the house changes.

Action fields are validated with Home Assistant's own ``cv.SCRIPT_SCHEMA`` and
``async_validate_actions_config`` when the page saves (``async_action_errors``), so a broken action
is refused with its field path instead of failing at the first press.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

import voluptuous as vol

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.script import Script, async_validate_actions_config

from .const import DOMAIN
from .core.catalogue import Catalogue
from .core.model import BlockConfig, House
from .core.schema import FieldError

_LOGGER = logging.getLogger(__package__)


def action_key(block_id: str, actions: Sequence[Mapping[str, Any]]) -> str:
    digest = hashlib.sha256(json.dumps(list(actions), sort_keys=True, default=str).encode())
    return f"{block_id}:{digest.hexdigest()[:12]}"


def configured_action_keys(catalogue: Catalogue, house: House) -> set[str]:
    """The ``action_key`` of every action list the house has configured (alerts' and house
    blocks')."""
    blocks = [*(b for a in house.alerts for b in a.blocks), *house.house_blocks]
    return {action_key(block_id, actions)
            for _, block_id, actions in catalogue.iter_action_paths(blocks)}


async def async_action_validation_error(hass: HomeAssistant,
                                        actions: Sequence[Mapping[str, Any]]) -> str | None:
    """None if Home Assistant accepts the action list, else its message."""
    try:
        sequence = cv.SCRIPT_SCHEMA(copy.deepcopy([dict(a) for a in actions]))
        await async_validate_actions_config(hass, sequence)
    except (vol.Invalid, HomeAssistantError) as err:
        return str(err) or type(err).__name__
    return None


async def async_action_errors(hass: HomeAssistant, catalogue: Catalogue,
                              blocks: Iterable[BlockConfig],
                              prefix: str = "blocks") -> list[FieldError]:
    """Every action field of ``blocks`` Home Assistant doesn't accept, at the page's field path
    (``blocks[3].action``)."""
    errors: list[FieldError] = []
    for path, _, actions in catalogue.iter_action_paths(blocks, prefix):
        if (message := await async_action_validation_error(hass, actions)) is not None:
            errors.append(FieldError(path, message))
    return errors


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

    async def async_prune(self, keys: Collection[str]) -> None:
        """Unload the scripts whose action key (``action_key``) is no longer configured: a
        removed block, and an edited action list too."""
        keep = set(keys)
        for key in [k for k in self._scripts if k not in keep]:
            await self._scripts.pop(key).async_unload()

    async def async_stop(self) -> None:
        await self.async_prune(())
