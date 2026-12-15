"""GG-09: buttons (event entities), entities, actions and logbook lines."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import async_capture_events, async_mock_service

from custom_components.glance_glow.const import DOMAIN, EVENT_LOGBOOK
from custom_components.glance_glow.core.model import Mode
from custom_components.glance_glow.core.state import AlertRuntime, RuntimeState
from custom_components.glance_glow.logbook import async_describe_events
from custom_components.glance_glow.runtime import GlanceGlowRuntime, gesture_for

from .helpers import RecordingDriver, block, cond, house, setup_entry, stored

pytestmark = pytest.mark.usefixtures("stub_runtime")

BUTTON = "event.dishwasher_button"
DONE = cond("sensor.dishwasher_operation_state", "finished")


def dishwasher(*, acknowledge: bool = True, button: str | None = BUTTON) -> dict[str, Any]:
    blocks = [block("done", "entity_state", when=DONE, state="needs_you", reason="Finished"),
              block("run", "run_action", action=[{"action": "test.start"}],
                    states=["off"], gestures=["press"]),
              block("light", "flash_light", lights=["light.indicator_1"])]
    if acknowledge:
        blocks.insert(1, block("ack", "acknowledge"))
    return house({"id": "dish", "name": "Dishwasher", "looks": {}, "blocks": blocks,
                  "button": button},
                 {"id": "plants", "name": "Plants", "looks": {}, "button": None,
                  "blocks": [block("due", "entity_state", when=cond("binary_sensor.plants"),
                                   state="heads_up")]})


def mode(hass_storage, value: Mode) -> None:
    stored(hass_storage, RuntimeState(alerts={"dish": AlertRuntime(mode=value),
                                              "plants": AlertRuntime(mode=value)}))


@pytest.fixture
async def started(hass: HomeAssistant):
    hass.states.async_set("sensor.dishwasher_operation_state", "finished")
    hass.states.async_set("binary_sensor.plants", "off")
    hass.states.async_set(BUTTON, "unknown", {"event_type": None})
    return hass


def press_button(hass: HomeAssistant, at: str, gesture: str = "press") -> None:
    hass.states.async_set(BUTTON, at, {"event_type": gesture})


async def test_entities_per_alert(hass: HomeAssistant, hass_storage, started) -> None:
    mode(hass_storage, Mode.LIVE)
    entry = await setup_entry(hass, dishwasher())
    sensor = hass.states.get("sensor.dishwasher")
    assert sensor.state == "needs_you"
    assert sensor.attributes["options"] == ["off", "scheduled", "running", "heads_up",
                                            "needs_you"]
    assert sensor.attributes["reason"] == "Finished"
    assert sensor.attributes["since"]
    assert sensor.attributes["holds"] == []
    assert sensor.attributes["last_action_error"] is None
    assert sensor.attributes["look"]["color"] == [255, 0, 0]
    assert hass.states.get("button.dishwasher_acknowledge").state == "unknown"  # available
    assert hass.states.get("select.dishwasher_mode").state == "live"
    assert hass.states.get("sensor.plants").state == "off"
    # Plants has no Acknowledge block: its button exists but is unavailable.
    assert hass.states.get("button.plants_acknowledge").state == "unavailable"
    ent_reg = er.async_get(hass)
    assert ent_reg.async_get("sensor.dishwasher").unique_id == "dish:state"
    device = entry.runtime_data.device_for("dish")
    assert device is not None and device.name == "Dishwasher"
    assert {e.entity_id for e in er.async_entries_for_device(ent_reg, device.id)} == {
        "sensor.dishwasher", "button.dishwasher_acknowledge", "select.dishwasher_mode"}
    assert entry.state is ConfigEntryState.LOADED


async def test_the_mode_select_changes_mode_without_a_reload(hass: HomeAssistant,
                                                             started) -> None:
    entry = await setup_entry(hass, dishwasher())
    runtime = entry.runtime_data
    assert hass.states.get("select.dishwasher_mode").state == "log_only"
    await hass.services.async_call("select", "select_option",
                                   {"entity_id": "select.dishwasher_mode", "option": "live"},
                                   blocking=True)
    assert hass.states.get("select.dishwasher_mode").state == "live"
    assert runtime.state.alert("dish").mode is Mode.LIVE
    assert entry.runtime_data is runtime


async def test_the_acknowledge_button_acknowledges(hass: HomeAssistant, hass_storage,
                                                   started) -> None:
    mode(hass_storage, Mode.LIVE)
    await setup_entry(hass, dishwasher())
    await hass.services.async_call("button", "press",
                                   {"entity_id": "button.dishwasher_acknowledge"}, blocking=True)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.dishwasher").state == "off"


async def test_a_renamed_alert_renames_its_device(hass: HomeAssistant, started) -> None:
    entry = await setup_entry(hass, dishwasher())
    options = dishwasher()
    options["alerts"][0]["name"] = "Dish machine"
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    device = entry.runtime_data.device_for("dish")
    assert device.name == "Dish machine"
    assert hass.states.get("sensor.dishwasher") is not None  # entity ids stay


# --- physical buttons ---------------------------------------------------------------------------


async def test_a_press_in_each_mode(hass: HomeAssistant, hass_storage, started) -> None:
    calls = async_mock_service(hass, "test", "start")
    hass.states.async_set("sensor.dishwasher_operation_state", "ready")
    mode(hass_storage, Mode.LOG_ONLY)
    entry = await setup_entry(hass, dishwasher())
    runtime: GlanceGlowRuntime = entry.runtime_data
    events = async_capture_events(hass, EVENT_LOGBOOK)
    driver = RecordingDriver.instances[-1]

    press_button(hass, "2026-12-15T10:00:00.000+00:00")
    await hass.async_block_till_done()
    assert calls == []  # log only: nothing runs
    presses = [e.data for e in events if e.data["kind"] == "press"]
    assert presses[-1]["message"] == ("press in Off: would be handled by Run an action (log only) "
                                      f"(from {BUTTON})")
    assert presses[-1]["entity_id"] == "sensor.dishwasher"
    assert driver.flashes == []

    await runtime.async_set_mode("dish", Mode.LIVE)
    press_button(hass, "2026-12-15T10:01:00.000+00:00")
    await hass.async_block_till_done()
    assert len(calls) == 1
    presses = [e.data for e in events if e.data["kind"] == "press"]
    assert presses[-1]["message"] == f"press in Off: done, now Off (from {BUTTON})"
    assert driver.flashes == [["light.indicator_1"]]  # feedback for a live press
    assert driver.caps == [None]  # no Night: no cap

    await runtime.async_set_mode("dish", Mode.OFF)
    press_button(hass, "2026-12-15T10:02:00.000+00:00")
    await hass.async_block_till_done()
    assert len(calls) == 1
    presses = [e.data for e in events if e.data["kind"] == "press"]
    assert presses[-1]["message"] == f"press: the alert is off (from {BUTTON})"
    assert len(driver.flashes) == 1


async def test_only_real_presses_count(hass: HomeAssistant, hass_storage, started) -> None:
    mode(hass_storage, Mode.LIVE)
    hass.states.async_remove(BUTTON)
    entry = await setup_entry(hass, dishwasher())
    runtime: GlanceGlowRuntime = entry.runtime_data
    events = async_capture_events(hass, EVENT_LOGBOOK)

    def presses() -> int:
        return len([e for e in events if e.data["kind"] == "press"])

    press_button(hass, "2026-12-15T09:00:00.000+00:00")  # restored: no previous state
    await hass.async_block_till_done()
    assert presses() == 0
    hass.states.async_set(BUTTON, "unavailable")
    press_button(hass, "2026-12-15T09:00:00.000+00:00")  # a reconnect
    await hass.async_block_till_done()
    assert presses() == 0
    hass.states.async_set(BUTTON, "2026-12-15T09:00:00.000+00:00",
                          {"event_type": "press", "extra": 1})  # attributes only
    await hass.async_block_till_done()
    assert presses() == 0
    press_button(hass, "2026-12-15T09:05:00.000+00:00", "double_press")  # no block offers it
    await hass.async_block_till_done()
    assert presses() == 0
    press_button(hass, "2026-12-15T09:06:00.000+00:00")
    await hass.async_block_till_done()
    assert presses() == 1
    assert runtime.view("dish").shown.state.value == "off"  # acknowledged


async def test_a_first_press_after_unknown_counts(hass: HomeAssistant, hass_storage,
                                                  started) -> None:
    mode(hass_storage, Mode.LIVE)
    entry = await setup_entry(hass, dishwasher())
    press_button(hass, "2026-12-15T09:06:00.000+00:00")
    await hass.async_block_till_done()
    assert entry.runtime_data.view("dish").shown.state.value == "off"


# --- actions -------------------------------------------------------------------------------------


async def test_actions(hass: HomeAssistant, hass_storage, started) -> None:
    mode(hass_storage, Mode.LIVE)
    calls = async_mock_service(hass, "test", "start")
    entry = await setup_entry(hass, dishwasher())
    runtime: GlanceGlowRuntime = entry.runtime_data

    response = await hass.services.async_call(DOMAIN, "snooze", {"alert": "sensor.dishwasher",
                                                                 "minutes": 30},
                                              blocking=True, return_response=True)
    assert response == {"alert": "dish", "handled": False, "mode": "live", "state": "needs_you"}

    response = await hass.services.async_call(DOMAIN, "acknowledge", {"alert": "dish"},
                                              blocking=True, return_response=True)
    assert response["handled"] is True and response["state"] == "off"

    response = await hass.services.async_call(DOMAIN, "press",
                                              {"alert": "sensor.dishwasher", "gesture": "press"},
                                              blocking=True, return_response=True)
    assert response["handled"] is True
    await hass.async_block_till_done()
    assert len(calls) == 1

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "acknowledge", {"alert": "nope"}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "press", {"alert": "dish", "gesture": "wiggle"},
                                       blocking=True)
    assert runtime.state.alert("dish").mode is Mode.LIVE


async def test_actions_without_a_loaded_entry(hass: HomeAssistant, started) -> None:
    entry = await setup_entry(hass, dishwasher())
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "acknowledge", {"alert": "dish"}, blocking=True)


# --- the logbook ---------------------------------------------------------------------------------


async def test_logbook_lines(hass: HomeAssistant, hass_storage, started) -> None:
    mode(hass_storage, Mode.LIVE)
    hass.states.async_set("sensor.dishwasher_operation_state", "ready")
    events = async_capture_events(hass, EVENT_LOGBOOK)
    entry = await setup_entry(hass, house(
        {"id": "dish", "name": "Dishwasher", "looks": {}, "button": None,
         "blocks": [block("done", "entity_state", when=DONE, reason="Finished"),
                    block("bad", "stub_broken_input")]}))
    hass.states.async_set("sensor.dishwasher_operation_state", "finished")
    await hass.async_block_till_done()
    lines = [(e.data["kind"], e.data["message"]) for e in events]
    assert ("state", "Needs you (Finished)") in lines
    # Block errors: one generic line (everyone reads the logbook); no kind, id or detail.
    errors = [message for kind, message in lines if kind == "error"]
    assert errors == ["A block has a problem; details on the Glance Glow page"]
    assert entry.runtime_data.view("dish").errors  # the detail stays for the admin page
    state_line = next(e for e in events if e.data["kind"] == "state")
    device = entry.runtime_data.device_for("dish")
    assert state_line.data["entity_id"] == "sensor.dishwasher"
    assert state_line.data["device_id"] == device.id

    described: dict[str, Any] = {}
    async_describe_events(hass, lambda domain, event, fn: described.setdefault(event, fn))
    line = described[EVENT_LOGBOOK](Event(EVENT_LOGBOOK, state_line.data))
    assert line == {"name": "Dishwasher", "message": "Needs you (Finished)",
                    "entity_id": "sensor.dishwasher"}


def test_raw_button_event_types_map_to_one_gesture_each() -> None:
    hue = ["initial_press", "repeat", "short_release", "long_press", "long_release"]
    assert [gesture_for(t, hue) for t in hue] == [None, None, "press", "long_press", None]
    simple = ["initial_press", "repeat"]
    assert [gesture_for(t, simple) for t in simple] == ["press", "long_press"]
    releases = ["short_release", "long_release"]
    assert [gesture_for(t, releases) for t in releases] == ["press", "long_press"]
    assert gesture_for("press", ["press", "long_press"]) == "press"
    # Without event_types: the exact names and the release events only.
    assert [gesture_for(t, None) for t in (*hue, "press")] == \
        [None, None, "press", "long_press", "long_press", "press"]
    assert gesture_for("double_press", hue) == "double_press"  # passed on; no block offers it
    assert gesture_for(None, hue) is None


async def test_a_raw_short_release_is_a_press(hass: HomeAssistant, hass_storage,
                                              started) -> None:
    mode(hass_storage, Mode.LIVE)
    types = {"event_types": ["initial_press", "short_release", "long_press", "long_release"]}
    hass.states.async_set(BUTTON, "2026-12-15T08:00:00.000+00:00",
                          {"event_type": "short_release", **types})
    entry = await setup_entry(hass, dishwasher())
    events = async_capture_events(hass, EVENT_LOGBOOK)
    hass.states.async_set(BUTTON, "2026-12-15T09:00:00.000+00:00",
                          {"event_type": "initial_press", **types})
    hass.states.async_set(BUTTON, "2026-12-15T09:00:00.300+00:00",
                          {"event_type": "short_release", **types})
    await hass.async_block_till_done()
    presses = [e.data["message"] for e in events if e.data["kind"] == "press"]
    assert len(presses) == 1 and presses[0].startswith("press in Needs you")
    assert entry.runtime_data.view("dish").shown.state.value == "off"  # acknowledged
