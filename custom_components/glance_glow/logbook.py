"""Logbook lines for Glance Glow: state changes with their reason, presses with their result,
action results and block errors. The runtime fires ``EVENT_LOGBOOK``; this describes it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import Event, HomeAssistant, callback

from .const import DOMAIN, EVENT_LOGBOOK, NAME


@callback
def async_describe_events(
    hass: HomeAssistant,
    async_describe_event: Callable[[str, str, Callable[[Event], dict[str, Any]]], None],
) -> None:
    @callback
    def describe(event: Event) -> dict[str, Any]:
        data = event.data
        alert_id = data.get("alert_id")
        name = data.get("name") or alert_id or NAME
        described: dict[str, Any] = {"name": name, "message": data.get("message", "")}
        if data.get("entity_id"):
            described["entity_id"] = data["entity_id"]
        return described

    async_describe_event(DOMAIN, EVENT_LOGBOOK, describe)
