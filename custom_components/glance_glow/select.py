"""``select.<alert>_mode``: off / log only / live. Kept in runtime state: changing it never
reloads."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .core.model import Mode
from .entity import AlertEntity


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry,
                            async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    runtime = entry.runtime_data
    async_add_entities(ModeSelect(runtime, alert) for alert in runtime.house.alerts)


class ModeSelect(AlertEntity, SelectEntity):
    key = "mode"
    _attr_translation_key = "mode"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = [mode.value for mode in Mode]

    @property
    def current_option(self) -> str | None:
        return self.runtime.state.alert(self.alert_id).mode.value

    async def async_select_option(self, option: str) -> None:
        await self.runtime.async_set_mode(self.alert_id, Mode(option))
