"""The sidebar page is registered while the entry is loaded (for everyone), removed on unload."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.glance_glow.const import DOMAIN, VERSION
from custom_components.glance_glow.panel import PANEL_URL, REMOVE_DELAY


async def test_panel_registered_for_everyone_and_removed_on_unload(hass: HomeAssistant) -> None:
    hass.config.components.add("frontend")  # CI has no frontend package; registration is mocked
    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    with patch("homeassistant.components.panel_custom.async_register_panel",
               new=AsyncMock()) as register, \
            patch("homeassistant.components.frontend.async_remove_panel") as remove:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        register.assert_awaited_once()
        kwargs = register.await_args.kwargs
        assert kwargs["frontend_url_path"] == PANEL_URL
        assert kwargs["require_admin"] is False
        assert kwargs["module_url"].endswith(f"glance-glow-panel.js?v={VERSION}")

        # A reload (adding an alert) keeps the page: it is removed only if the entry stays
        # unloaded.
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=REMOVE_DELAY + 1))
        await hass.async_block_till_done()
        remove.assert_not_called()

        assert await hass.config_entries.async_unload(entry.entry_id)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=REMOVE_DELAY + 1))
        await hass.async_block_till_done()
        remove.assert_called_once_with(hass, PANEL_URL)

        # Loaded again: the panel comes back (registering the static path twice would raise).
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert register.await_count == 2


async def test_no_panel_without_the_frontend(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    with patch("homeassistant.components.panel_custom.async_register_panel",
               new=AsyncMock()) as register:
        assert await hass.config_entries.async_setup(entry.entry_id)
        register.assert_not_awaited()
