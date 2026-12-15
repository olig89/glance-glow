"""``sensor.<alert>``: the alert's state (an enum of the five states), with what it shows."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .core.model import AlertState
from .entity import AlertEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    runtime = entry.runtime_data
    async_add_entities(AlertSensor(runtime, alert) for alert in runtime.house.alerts)


class AlertSensor(AlertEntity, SensorEntity):
    key = "state"
    _attr_name = None  # the device's name: the alert's
    _attr_translation_key = "alert"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [state.value for state in AlertState]

    @property
    def native_value(self) -> str | None:
        view = self.view
        return view.shown.state.value if view is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        view = self.view
        if view is None:
            return {}
        shown = view.shown
        looks = shown.effective_looks
        look = looks.looks[0] if looks is not None else None
        return {
            "reason": shown.reason or None,
            "since": shown.since.isoformat() if shown.since else None,
            "holds": [{"kind": hold.kind, "until": hold.until.isoformat() if hold.until else None}
                      for hold in shown.holds],
            "last_action_error": view.last_action_error,
            "look": {"color": list(look.color), "brightness": look.brightness,
                     "effect": look.effect} if look is not None else None,
            "mode": view.mode.value,
        }
