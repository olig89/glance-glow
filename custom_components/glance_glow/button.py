"""``button.<alert>_acknowledge``: acknowledge the alert, as its physical button would.

Always created, so the entity id is stable; unavailable while no block of the alert reacts to
``acknowledge`` (no Acknowledge block)."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .core.model import GESTURE_ACKNOWLEDGE
from .entity import AlertEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    runtime = entry.runtime_data
    async_add_entities(AcknowledgeButton(runtime, alert) for alert in runtime.house.alerts)


class AcknowledgeButton(AlertEntity, ButtonEntity):
    key = "acknowledge"
    _attr_translation_key = "acknowledge"

    @property
    def available(self) -> bool:
        return GESTURE_ACKNOWLEDGE in self.runtime.alert_gestures(self.alert_id)

    async def async_press(self) -> None:
        await self.runtime.async_press(self.alert_id, GESTURE_ACKNOWLEDGE,
                                       source=self.entity_id)
