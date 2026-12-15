"""GG-23: saving checks room lights both ways, and the Room Routines light block's picker offers
only lights Room Routines can hold (with the real catalogue and the fake Room Routines)."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.glance_glow.const import DOMAIN
from custom_components.glance_glow.core.catalogue import default_catalogue
from custom_components.glance_glow.core.starting_points import get as starting_point
from custom_components.glance_glow.websocket import CATALOGUE_KEY

from .fake_room_routines import FakeRoomRoutines, room

ISLAND, SHELF, CIRCUIT, INDICATOR = (
    "light.island", "light.shelf", "light.kitchen_circuit", "light.indicator_1")
ROOMS = {"kitchen": room("Kitchen", [ISLAND, SHELF, CIRCUIT], power=[CIRCUIT])}
WHEN = [{"condition": "state", "entity_id": "binary_sensor.washer_done", "state": "on"}]


def washer(*outputs: dict[str, Any]) -> dict[str, Any]:
    return {"name": "Washer", "looks": {}, "button": None, "blocks": [
        {"kind": "entity_state", "settings": {"when": WHEN, "state": "needs_you"}},
        *outputs]}


def rr_block(*lights: str) -> dict[str, Any]:
    return {"kind": "room_routines_light", "settings": {"lights": list(lights)}}


def light_block(*lights: str) -> dict[str, Any]:
    return {"kind": "light", "settings": {"lights": list(lights)}}


@pytest.fixture
async def entry(hass: HomeAssistant) -> MockConfigEntry:
    hass.data[CATALOGUE_KEY] = default_catalogue()
    entry = MockConfigEntry(domain=DOMAIN, options={
        "alerts": [], "house_blocks": [], "default_snooze_minutes": 60})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _call(client, **msg: Any) -> dict[str, Any]:
    await client.send_json_auto_id(msg)
    response = await client.receive_json()
    assert response["success"], response
    return response["result"]


async def save(client, alert: dict[str, Any]) -> dict[str, Any]:
    return await _call(client, type=f"{DOMAIN}/save_alert", alert=alert)


def errors(result: dict[str, Any]) -> dict[str, str]:
    return {e["path"]: e["message"] for e in result.get("errors", ())}


async def test_saving_checks_room_lights_both_ways(hass: HomeAssistant, entry,
                                                   hass_ws_client) -> None:
    FakeRoomRoutines(hass, ROOMS)
    client = await hass_ws_client(hass)
    result = await save(client, washer(light_block(INDICATOR, ISLAND)))
    assert not result["ok"]
    assert errors(result)["blocks[1].lights"].startswith(
        f"A Room Routines room controls {ISLAND}: use a Room Routines light block")
    result = await save(client, washer(light_block(INDICATOR, CIRCUIT)))
    assert "blocks[1].lights" in errors(result)  # a power circuit is a room's light too
    result = await save(client, washer(rr_block(ISLAND, CIRCUIT, INDICATOR)))
    assert errors(result)["blocks[1].lights"].startswith(
        f"Room Routines can't hold {CIRCUIT}, {INDICATOR}")
    result = await save(client, washer(light_block(INDICATOR), rr_block(ISLAND, SHELF)))
    assert result["ok"], result


async def test_saving_without_room_routines(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    result = await save(client, washer(rr_block(ISLAND)))
    assert errors(result) == {"blocks[1]": "Needs Room Routines 0.18.1 or later: none is loaded"}
    assert (await save(client, washer(light_block(ISLAND))))["ok"]  # no rooms to guard


async def test_saving_with_an_older_room_routines(hass: HomeAssistant, entry,
                                                  hass_ws_client) -> None:
    old = MockConfigEntry(domain="room_routines", state=ConfigEntryState.LOADED,
                          options={"rooms": {"a1": {"name": "Kitchen", "lights": [ISLAND]}}})
    old.add_to_hass(hass)
    hass.config.components.add("room_routines")
    client = await hass_ws_client(hass)
    assert "blocks[1].lights" in errors(await save(client, washer(light_block(ISLAND))))
    assert errors(await save(client, washer(rr_block(ISLAND)))) == {
        "blocks[1]": "Needs Room Routines 0.18.1 or later: none is loaded"}


def rr_lights_field(result: dict[str, Any]) -> dict[str, Any]:
    kind = next(k for k in result["kinds"] if k["kind"] == "room_routines_light")
    return next(f for f in kind["schema"] if f["name"] == "lights")


async def test_the_picker_offers_holdable_lights_only(hass: HomeAssistant, entry,
                                                      hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    field = rr_lights_field(await _call(client, type=f"{DOMAIN}/catalogue"))
    assert field["selector"]["entity"]["include_entities"] == []  # offers nothing...
    assert field["description"].startswith("Needs Room Routines 0.18.1 or later")  # ...why
    FakeRoomRoutines(hass, ROOMS)
    await hass.async_block_till_done()
    field = rr_lights_field(await _call(client, type=f"{DOMAIN}/catalogue"))
    assert field["selector"]["entity"]["include_entities"] == [ISLAND, SHELF]
    assert field["selector"]["entity"]["domain"] == ["light"]
    assert not field["description"].startswith("Needs")
    # The shared catalogue is never changed.
    shared = default_catalogue().get("room_routines_light").schema
    assert all(f.include_entities is None for f in shared)
    light = next(k for k in (await _call(client, type=f"{DOMAIN}/catalogue"))["kinds"]
                 if k["kind"] == "light")
    assert "include_entities" not in light["schema"][0]["selector"]["entity"]


async def test_the_lights_list_includes_room_lights(hass: HomeAssistant, entry,
                                                    hass_ws_client) -> None:
    FakeRoomRoutines(hass, ROOMS)
    client = await hass_ws_client(hass)
    assert (await save(client, washer(light_block(INDICATOR), rr_block(SHELF, ISLAND))))["ok"]
    await hass.async_block_till_done()
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe"})
    assert (await client.receive_json())["success"]
    snapshot = (await client.receive_json())["event"]
    assert snapshot["house"]["light_targets"] == [INDICATOR, SHELF, ISLAND]


async def test_the_room_light_starting_point_saves_once_its_light_is_picked(
        hass: HomeAssistant, entry, hass_ws_client) -> None:
    FakeRoomRoutines(hass, ROOMS)
    client = await hass_ws_client(hass)
    alert = starting_point("appliance_finished_room_light").alert()
    del alert["id"]
    assert errors(await save(client, alert)) == {
        "blocks[2].lights": "Room Routines can't hold light.example_shelf: pick lights in a Room "
                            "Routines room (not one that only powers a room's lights)"}
    alert["blocks"][2]["settings"]["lights"] = [SHELF]
    assert (await save(client, alert))["ok"]


# --- GG-27: only what a save adds or changes is refused -------------------------------------


async def test_lights_an_alert_already_had_are_warnings(hass: HomeAssistant, entry,
                                                        hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    # Saved before Room Routines (or the light) was in a room.
    saved = await save(client, washer(light_block(INDICATOR, ISLAND), rr_block(SHELF)))
    assert saved["ok"] is False  # no Room Routines yet: a new RR block is refused
    saved = await save(client, washer(light_block(INDICATOR, ISLAND)))
    assert saved["ok"] and saved["warnings"] == []
    alert = saved["alert"]
    fake = FakeRoomRoutines(hass, ROOMS)
    await hass.async_block_till_done()
    alert["name"] = "Washer (renamed)"
    result = await save(client, alert)  # the island was already there: saved, with a warning
    assert result["ok"]
    assert [w["path"] for w in result["warnings"]] == ["blocks[1].lights"]
    assert "A Room Routines room controls light.island" in result["warnings"][0]["message"]
    alert["blocks"][1]["settings"]["lights"] = [INDICATOR, ISLAND, SHELF]  # adds a room light
    result = await save(client, alert)
    assert errors(result) == {"blocks[1].lights": "A Room Routines room controls light.shelf: "
                                                  "use a Room Routines light block for it"}
    # An RR block whose light later left its room: a warning; a new such light: refused.
    alert["blocks"][1]["settings"]["lights"] = [INDICATOR]
    alert["blocks"].append(rr_block(SHELF))
    saved = await save(client, alert)
    assert saved["ok"]
    fake.load({"kitchen": room("Kitchen", [ISLAND])})
    await hass.async_block_till_done()
    alert = saved["alert"]
    result = await save(client, alert)
    assert result["ok"] and "Room Routines can't hold light.shelf" in \
        result["warnings"][0]["message"]


async def test_a_room_routines_block_saves_while_room_routines_is_down(
        hass: HomeAssistant, entry, hass_ws_client) -> None:
    fake = FakeRoomRoutines(hass, ROOMS)
    fake.unload()  # reloading: get_rooms answers nothing, its actions are still there
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    result = await save(client, washer(rr_block(ISLAND)))
    assert result["ok"]
    assert result["warnings"][0]["path"] == "blocks[1]"
    assert "saved without checking its lights" in result["warnings"][0]["message"]


async def test_the_picker_is_disabled_without_room_routines(hass: HomeAssistant, entry,
                                                            hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    field = rr_lights_field(await _call(client, type=f"{DOMAIN}/catalogue"))
    assert field["disabled"] is True and field["why"].startswith("Needs Room Routines 0.18.1")
    FakeRoomRoutines(hass, ROOMS)
    await hass.async_block_till_done()
    field = rr_lights_field(await _call(client, type=f"{DOMAIN}/catalogue"))
    assert "disabled" not in field and "why" not in field
