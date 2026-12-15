"""The page's history command (GG-10), with the recorder and the logbook running."""

from __future__ import annotations

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.glance_glow.const import DOMAIN, EVENT_LOGBOOK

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
    # The runtime's own lines (keyed by alert id).
    hass.bus.async_fire(EVENT_LOGBOOK, {"alert_id": "washer_abc123", "name": "Washing machine",
                                        "message": "press: acknowledged", "kind": "press"})
    hass.bus.async_fire(EVENT_LOGBOOK, {"alert_id": "bins_def456", "name": "Bins",
                                        "message": "heads up: Paper", "kind": "state"})
    await hass.async_block_till_done()
    await get_instance(hass).async_block_till_done()

    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/history", alert_id="washer_abc123")
    messages = [e.get("message") for e in result["entries"]]
    assert "needs you: finished" in messages
    assert "press: acknowledged" in messages
    assert "unrelated" not in messages and "heads up: Paper" not in messages
    # An alert without a device still has the runtime's lines.
    result = await _ok(client, type=f"{DOMAIN}/history", alert_id="bins_def456")
    assert [e["message"] for e in result["entries"]] == ["heads up: Paper"]


async def test_history_starts_at_the_alerts_oldest_entity_caps_rows_and_fails_softly(
        hass: HomeAssistant, entry, hass_ws_client, monkeypatch) -> None:
    from homeassistant.components.recorder.util import get_instance
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    from custom_components.glance_glow import websocket as ws

    hass.config.components.add("frontend")
    assert await async_setup_component(hass, "logbook", {})
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "washer_abc123")}, name="Washer")
    er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, "washer_abc123_state", config_entry=entry, device_id=device.id)
    # A line from an hour before the alert's device and entities existed (an id reused).
    hass.bus.async_fire(EVENT_LOGBOOK, {"alert_id": "washer_abc123", "name": "Old washer",
                                        "message": "from before", "kind": "state"},
                        time_fired=device.created_at.timestamp() - 3600)
    for index in range(5):
        hass.bus.async_fire(EVENT_LOGBOOK, {"alert_id": "washer_abc123", "name": "Washer",
                                            "message": f"line {index}", "kind": "state"})
    await hass.async_block_till_done()
    await get_instance(hass).async_block_till_done()

    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/history", alert_id="washer_abc123")
    messages = [e["message"] for e in result["entries"]]
    assert "from before" not in messages
    assert len(messages) == 5
    monkeypatch.setattr(ws, "HISTORY_MAX_ROWS", 3)
    result = await _ok(client, type=f"{DOMAIN}/history", alert_id="washer_abc123")
    assert len(result["entries"]) == 3

    async def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(ws, "_async_history", broken)
    await client.send_json_auto_id({"type": f"{DOMAIN}/history", "alert_id": "washer_abc123"})
    response = await client.receive_json()
    assert response["error"]["code"] == "not_available"
    assert "database is locked" in response["error"]["message"]
