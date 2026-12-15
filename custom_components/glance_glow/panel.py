"""The sidebar page: registered while the entry is loaded, removed on unload.

Not admin-only: everyone sees the shelf; the page hides the rest from non-admins and the
websocket refuses it to them. The module URL carries the version, so a browser never runs an
old copy after an update.
"""

from __future__ import annotations

from pathlib import Path

from homeassistant.core import HomeAssistant

from .const import DOMAIN, NAME, VERSION

PANEL_URL = "glance-glow"
PANEL_COMPONENT = "glance-glow-panel"
PANEL_ICON = "mdi:alarm-light-outline"
STATIC_URL = f"/{DOMAIN}_static"
_STATIC_KEY = f"{DOMAIN}_static"
_PANEL_KEY = f"{DOMAIN}_panel"
_REMOVE_KEY = f"{DOMAIN}_panel_remove"
REMOVE_DELAY = 5  # seconds: a reload is quicker


async def async_register_panel(hass: HomeAssistant) -> None:
    """Skipped quietly where the frontend isn't loaded (tests)."""
    if (cancel := hass.data.pop(_REMOVE_KEY, None)) is not None:
        cancel()  # loaded again after an unload: the page stays
    if hass.data.get(_PANEL_KEY) or "frontend" not in hass.config.components:
        return
    from homeassistant.components import panel_custom
    from homeassistant.components.http import StaticPathConfig

    if not hass.data.get(_STATIC_KEY):
        # A static path can't be removed again: registered once per run.
        www = Path(__file__).parent / "www"
        await hass.http.async_register_static_paths(
            [StaticPathConfig(STATIC_URL, str(www), cache_headers=False)])
        hass.data[_STATIC_KEY] = True
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL,
        webcomponent_name=PANEL_COMPONENT,
        sidebar_title=NAME,
        sidebar_icon=PANEL_ICON,
        module_url=f"{STATIC_URL}/glance-glow-panel.js?v={VERSION}",
        require_admin=False,
    )
    hass.data[_PANEL_KEY] = True


def async_remove_panel(hass: HomeAssistant) -> None:
    if hass.data.pop(_PANEL_KEY, None):
        from homeassistant.components import frontend

        frontend.async_remove_panel(hass, PANEL_URL)


def async_remove_panel_later(hass: HomeAssistant) -> None:
    """On unload: remove the page unless the entry is loaded again meanwhile. Adding or removing
    an alert reloads the entry, and the page that saved it must not vanish under its user."""
    from homeassistant.config_entries import ConfigEntryState
    from homeassistant.core import CoreState, HassJob, callback
    from homeassistant.helpers.event import async_call_later

    if hass.state is not CoreState.running:  # stopping (or not started): nobody is on the page
        async_remove_panel(hass)
        return

    @callback
    def _check(_now: object) -> None:
        hass.data.pop(_REMOVE_KEY, None)
        if not any(e.state is ConfigEntryState.LOADED
                   for e in hass.config_entries.async_entries(DOMAIN)):
            async_remove_panel(hass)

    if (cancel := hass.data.pop(_REMOVE_KEY, None)) is not None:
        cancel()
    hass.data[_REMOVE_KEY] = async_call_later(
        hass, REMOVE_DELAY, HassJob(_check, cancel_on_shutdown=True))
