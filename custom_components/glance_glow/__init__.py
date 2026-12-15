"""Glance Glow: small lights around the home that show, at a glance, what needs doing.

This module imports Home Assistant only inside functions (and for type hints), so
``custom_components.glance_glow.core`` imports on a machine without Home Assistant:
importing a subpackage runs this file first.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.typing import ConfigType


def _config_entry_only(config: dict[str, Any]) -> dict[str, Any]:
    """Set up from the UI only; YAML under ``glance_glow:`` is ignored with a warning.

    Built on first use so that importing this module needs no Home Assistant.
    """
    from homeassistant.helpers import config_validation as cv

    return cv.config_entry_only_config_schema(DOMAIN)(config)


CONFIG_SCHEMA = _config_entry_only


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    from .websocket import async_register_websocket

    async_register_websocket(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return True
