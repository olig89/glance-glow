"""Actions: ``glance_glow.press`` (alert, gesture), ``glance_glow.acknowledge`` (alert) and
``glance_glow.snooze`` (alert, minutes). They do what the alert's physical button does, so anyone
allowed to call them runs the action configured for that press.

``alert`` is the alert's id, or any of its entities (its sensor, as the action editor offers).
Each answers, if asked, whether the press was handled and what the alert shows now.
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, alert_id_of
from .core.model import GESTURE_ACKNOWLEDGE, GESTURE_SNOOZE

SERVICE_PRESS = "press"
SERVICE_ACKNOWLEDGE = "acknowledge"
SERVICE_SNOOZE = "snooze"

ALERT = vol.Required("alert")
PRESS_SCHEMA = vol.Schema({ALERT: cv.string, vol.Required("gesture"): cv.string})
ACKNOWLEDGE_SCHEMA = vol.Schema({ALERT: cv.string})
SNOOZE_SCHEMA = vol.Schema({ALERT: cv.string,
                            vol.Optional("minutes"): vol.All(vol.Coerce(int),
                                                             vol.Range(min=1, max=24 * 60))})


def _runtime(hass: HomeAssistant):
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data
    raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")


def _alert_id(hass: HomeAssistant, runtime: Any, value: str) -> str:
    if runtime.house.alert(value) is not None:
        return value
    entity = er.async_get(hass).async_get(value)
    if entity is not None and entity.platform == DOMAIN:
        alert_id = alert_id_of(entity.unique_id)
        if runtime.house.alert(alert_id) is not None:
            return alert_id
    raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unknown_alert",
                                 translation_placeholders={"alert": value})


async def _press(hass: HomeAssistant, call: ServiceCall, gesture: str,
                 data: dict[str, Any] | None = None) -> ServiceResponse:
    runtime = _runtime(hass)
    alert_id = _alert_id(hass, runtime, call.data["alert"])
    if gesture not in runtime.catalogue.gestures():
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unknown_gesture",
                                     translation_placeholders={"gesture": gesture})
    result = await runtime.async_press(alert_id, gesture, data,
                                       source=f"{DOMAIN}.{call.service}")
    view = runtime.view(alert_id)
    return {"alert": alert_id, "handled": bool(result and result.press_handled),
            "mode": runtime.state.alert(alert_id).mode.value,
            "state": view.shown.state.value if view else None}


@callback
def async_register_services(hass: HomeAssistant) -> None:
    async def press(call: ServiceCall) -> ServiceResponse:
        return await _press(hass, call, call.data["gesture"])

    async def acknowledge(call: ServiceCall) -> ServiceResponse:
        return await _press(hass, call, GESTURE_ACKNOWLEDGE)

    async def snooze(call: ServiceCall) -> ServiceResponse:
        data = {"minutes": call.data["minutes"]} if "minutes" in call.data else {}
        return await _press(hass, call, GESTURE_SNOOZE, data)

    for name, handler, schema in ((SERVICE_PRESS, press, PRESS_SCHEMA),
                                  (SERVICE_ACKNOWLEDGE, acknowledge, ACKNOWLEDGE_SCHEMA),
                                  (SERVICE_SNOOZE, snooze, SNOOZE_SCHEMA)):
        hass.services.async_register(DOMAIN, name, handler, schema=schema,
                                     supports_response=SupportsResponse.OPTIONAL)
