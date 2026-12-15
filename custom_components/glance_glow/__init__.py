"""Glance Glow: small lights around the home that show, at a glance, what needs doing.

This module imports Home Assistant only inside functions (and for type hints), so
``custom_components.glance_glow.core`` imports on a machine without Home Assistant:
importing a subpackage runs this file first.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .const import DOMAIN, STORE_KEY, STORE_VERSION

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

PLATFORMS = ["button", "select", "sensor"]  # Platform values, without importing HA here


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    from .core.catalogue import discover_kinds
    from .websocket import async_register_websocket

    # Finding the block kinds lists a folder and imports modules: done once, off the event loop.
    await hass.async_add_executor_job(discover_kinds)

    async_register_websocket(hass)
    from .services import async_register_services

    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from .panel import async_register_panel
    from .runtime import GlanceGlowRuntime

    runtime = GlanceGlowRuntime(hass, entry)
    entry.runtime_data = runtime
    # Before any await: an options change made meanwhile must not be missed.
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    try:
        await runtime.async_start()
    except Exception:
        # Nothing may keep running (timers, subscriptions, adapters) after a failed setup.
        await runtime.async_stop()
        raise
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_register_panel(hass)
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Options changed (the page saved): apply in place; reload only to add or remove an alert."""
    runtime = entry.runtime_data
    if runtime.needs_reload(entry.options):
        hass.config_entries.async_schedule_reload(entry.entry_id)
    else:
        await runtime.async_apply_options(entry.options)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from .panel import async_remove_panel_later

    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.async_stop()
    if entry.disabled_by is not None:
        # Disabled: hand every room light back (a reload leaves the holds for the next start).
        from .adapters.room_routines import async_end_all_holds, delete_stale_issues

        await async_end_all_holds(hass)
        delete_stale_issues(hass)
    async_remove_panel_later(hass)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """The integration is removed: its runtime state goes with it, its Room Routines holds end
    (if Room Routines is down, the log says to end them on its page) and its repair issues go."""
    from homeassistant.helpers.storage import Store

    from .adapters.room_routines import STORE_KEY as RR_STORE_KEY
    from .adapters.room_routines import STORE_VERSION as RR_STORE_VERSION
    from .adapters.room_routines import async_end_all_holds, delete_stale_issues

    await Store(hass, STORE_VERSION, STORE_KEY).async_remove()
    await Store(hass, RR_STORE_VERSION, RR_STORE_KEY).async_remove()
    await async_end_all_holds(hass)
    delete_stale_issues(hass)
