"""The page's history command (GG-10), with the recorder and the logbook running."""

from __future__ import annotations

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.glance_glow.const import DOMAIN

from .test_websocket import _ok, entry  # noqa: F401 - the entry fixture


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """The recorder must start before Home Assistant does."""
    yield


async def test_history_lists_the_alerts_logbook_entries(
        hass: HomeAssistant, entry, hass_ws_client) -> None:
    from homeassistant.components import logbook
    from homeassistant.components.recorder.util import get_instance
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    hass.config.components.add("frontend")  # logbook depends on it; CI has no hass_frontend
    assert await async_setup_component(hass, "logbook", {})
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "washer_abc123")}, name="Washer")
    er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, "washer_abc123_state", config_entry=entry, device_id=device.id,
        suggested_object_id="washing_machine")
    logbook.async_log_entry(hass, "Washing machine", "needs you: finished",
                            entity_id="sensor.washing_machine")
    logbook.async_log_entry(hass, "Something else", "unrelated", entity_id="sensor.other")
    await hass.async_block_till_done()
    await get_instance(hass).async_block_till_done()

    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/history", alert_id="washer_abc123")
    messages = [e.get("message") for e in result["entries"]]
    assert "needs you: finished" in messages
    assert "unrelated" not in messages
    # An alert with no device yet (the entities come with GG-09) has no history.
    result = await _ok(client, type=f"{DOMAIN}/history", alert_id="bins_def456")
    assert result == {"entries": []}
