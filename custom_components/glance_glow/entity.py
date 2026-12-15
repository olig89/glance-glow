"""The base of every Glance Glow entity: one device per alert, updated by the runtime."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, NAME, unique_id
from .core.model import Alert
from .runtime import AlertView, GlanceGlowRuntime


def device_info(alert: Alert) -> DeviceInfo:
    return DeviceInfo(identifiers={(DOMAIN, alert.id)}, name=alert.name, manufacturer=NAME,
                      model="Alert", entry_type=DeviceEntryType.SERVICE)


class AlertEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    key: str = ""

    def __init__(self, runtime: GlanceGlowRuntime, alert: Alert) -> None:
        self.runtime = runtime
        self.alert_id = alert.id
        self._attr_unique_id = unique_id(alert.id, self.key)
        self._attr_device_info = device_info(alert)

    @property
    def view(self) -> AlertView | None:
        return self.runtime.view(self.alert_id)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.runtime.async_add_listener(self._changed))

    def _changed(self, changed: frozenset[str]) -> None:
        if self.alert_id in changed and self.hass is not None:
            self.async_write_ha_state()
