"""The page's websocket API (GG-10)."""

from __future__ import annotations

from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.glance_glow.const import DOMAIN, SIGNAL_UPDATE, VERSION
from custom_components.glance_glow.core.catalogue import Catalogue
from custom_components.glance_glow.core.schema import ENTITY, Field
from custom_components.glance_glow.websocket import CATALOGUE_KEY

from tests.core.stubs import STUB_KINDS, StubLight


class EffectLight(StubLight):
    """An output that reports its lights' effects, as the Light block does."""

    kind = "effect_light"
    title = "Effect light"
    schema = (Field("lights", ENTITY, multiple=True, domains=("light",), required=True),)

    @classmethod
    def look_capabilities(cls, settings, states):
        effects: list[str] = []
        for light in settings["lights"]:
            effects += [e for e in states.get(light, {}).get("effect_list") or ()
                        if e not in effects]
        return {"effects": effects}


ALERT = {
    "id": "washer_abc123",
    "name": "Washing machine",
    "looks": {"needs_you": {"color": [0, 200, 80], "brightness": 80, "effect": None,
                            "flash": False}},
    "blocks": [
        {"id": "in_1", "kind": "stub_input", "settings": {
            "when": [{"condition": "state", "entity_id": "binary_sensor.washer_done",
                      "state": "on"}], "state": "needs_you"}},
        {"id": "ack_1", "kind": "stub_acknowledge", "settings": {}},
        {"id": "out_1", "kind": "stub_light", "settings": {"lights": ["light.indicator_1"]}},
    ],
    "button": None,
}
SECOND = {"id": "bins_def456", "name": "Bins", "looks": {}, "blocks": [], "button": None}


@pytest.fixture
async def entry(hass: HomeAssistant) -> MockConfigEntry:
    hass.data[CATALOGUE_KEY] = Catalogue((*STUB_KINDS, EffectLight))
    entry = MockConfigEntry(domain=DOMAIN, options={
        "alerts": [ALERT, SECOND], "house_blocks": [], "default_snooze_minutes": 60})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _call(client, **msg: Any) -> dict[str, Any]:
    await client.send_json_auto_id(msg)
    return await client.receive_json()


async def _ok(client, **msg: Any) -> Any:
    response = await _call(client, **msg)
    assert response["success"], response
    return response["result"]


# ---- subscribe -----------------------------------------------------------------------------------


async def test_subscribe_admin_snapshot_then_changes(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe"})
    result = await client.receive_json()
    assert result["success"]
    first = (await client.receive_json())["event"]
    assert first["version"] == VERSION
    assert first["set_up"] and first["admin"]
    assert first["running"] is True
    assert first["alerts"][0]["mode"] == "log_only"  # new alerts start in log only
    assert [a["id"] for a in first["alerts"]] == ["washer_abc123", "bins_def456"]
    washer = first["alerts"][0]
    assert washer["config"]["blocks"][0]["kind"] == "stub_input"
    assert washer["blocks"]["in_1"] == {"supported": True, "errors": []}
    assert washer["gestures"] == ["acknowledge", "press"]
    assert first["house"]["default_snooze_minutes"] == 60

    # A save sends a fresh snapshot.
    await _ok(client, type=f"{DOMAIN}/remove_alert", alert_id="bins_def456")
    event = await client.receive_json()
    assert [a["id"] for a in event["event"]["alerts"]] == ["washer_abc123"]


async def test_subscribe_non_admin_gets_the_shelf_only(
        hass: HomeAssistant, entry, hass_ws_client, hass_read_only_access_token) -> None:
    client = await hass_ws_client(hass, hass_read_only_access_token)
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe"})
    assert (await client.receive_json())["success"]
    shelf = (await client.receive_json())["event"]
    assert shelf["admin"] is False
    assert "house" not in shelf
    washer = shelf["alerts"][0]
    assert set(washer) == {"id", "name", "state", "since", "visible", "looks", "period",
                           "reason", "holds", "mode"}
    text = str(shelf)
    for secret in ("binary_sensor.washer_done", "light.indicator_1", "stub_input", "in_1"):
        assert secret not in text


async def test_subscribe_without_an_entry(hass: HomeAssistant, hass_ws_client) -> None:
    assert await async_setup_component(hass, DOMAIN, {})
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe"})
    assert (await client.receive_json())["success"]
    event = (await client.receive_json())["event"]
    assert event["set_up"] is False
    assert event["alerts"] == []


async def test_snapshot_marks_unknown_and_invalid_blocks(hass: HomeAssistant, hass_ws_client) -> None:
    hass.data[CATALOGUE_KEY] = Catalogue(STUB_KINDS)
    alert = {**SECOND, "blocks": [
        {"id": "future_1", "kind": "from_a_newer_version", "settings": {"x": 1}},
        {"id": "in_2", "kind": "stub_input", "settings": {"state": "nonsense"}},
    ]}
    entry = MockConfigEntry(domain=DOMAIN, options={"alerts": [alert]})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe"})
    await client.receive_json()
    blocks = (await client.receive_json())["event"]["alerts"][0]["blocks"]
    assert blocks["future_1"] == {"supported": False, "errors": []}
    assert blocks["in_2"]["supported"] is True
    assert {e["path"] for e in blocks["in_2"]["errors"]} >= {"when"}


# ---- admin only ----------------------------------------------------------------------------------


@pytest.mark.parametrize("msg", [
    {"type": f"{DOMAIN}/catalogue"},
    {"type": f"{DOMAIN}/look_capabilities", "blocks": []},
    {"type": f"{DOMAIN}/save_alert", "alert": {"name": "X"}},
    {"type": f"{DOMAIN}/remove_alert", "alert_id": "washer_abc123"},
    {"type": f"{DOMAIN}/reorder", "order": ["bins_def456", "washer_abc123"]},
    {"type": f"{DOMAIN}/save_house", "house_blocks": [], "default_snooze_minutes": 30},
    {"type": f"{DOMAIN}/set_mode", "alert_id": "washer_abc123", "mode": "live"},
    {"type": f"{DOMAIN}/test", "alert_id": "washer_abc123", "state": "needs_you"},
    {"type": f"{DOMAIN}/history", "alert_id": "washer_abc123"},
    {"type": f"{DOMAIN}/try_light", "light": "light.indicator_1"},
])
async def test_everything_but_subscribe_is_admin_only(
        hass: HomeAssistant, entry, hass_ws_client, hass_read_only_access_token,
        msg: dict[str, Any]) -> None:
    client = await hass_ws_client(hass, hass_read_only_access_token)
    response = await _call(client, **msg)
    assert not response["success"]
    assert response["error"]["code"] == "unauthorized"
    assert [a["id"] for a in entry.options["alerts"]] == ["washer_abc123", "bins_def456"]


# ---- catalogue -----------------------------------------------------------------------------------


async def test_catalogue_lists_every_registered_kind(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/catalogue")
    kinds = {k["kind"]: k for k in result["kinds"]}
    assert set(kinds) == {k.kind for k in (*STUB_KINDS, EffectLight)}
    ack = kinds["stub_acknowledge"]
    assert ack["stages"] == ["modifier", "reaction"]
    assert ack["scope"] == "proposal"
    assert ack["provides_gestures"] == ["acknowledge", "press"]
    assert kinds["stub_input"]["schema"][0]["selector"] == {"condition": {}}
    assert result["states"] == ["off", "scheduled", "running", "heads_up", "needs_you"]
    assert result["new_alert_mode"] == "log_only"
    assert result["default_looks"]["needs_you"]["color"] == [255, 0, 0]
    from custom_components.glance_glow.core.starting_points import starting_points

    assert result["starting_points"] == starting_points()
    assert len(result["starting_points"]) == 4
    assert all("id" not in b for p in result["starting_points"] for b in p["blocks"])


async def test_catalogue_of_the_shipped_kinds(hass: HomeAssistant, hass_ws_client) -> None:
    """Without a test catalogue: every listed kind in core/blocks/ (whatever is merged)."""
    from custom_components.glance_glow.core.catalogue import discover_kinds

    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/catalogue")
    assert {k["kind"] for k in result["kinds"]} == {k.kind for k in discover_kinds() if k.listed}


async def test_look_capabilities_from_the_outputs_lights(hass: HomeAssistant, entry, hass_ws_client) -> None:
    hass.states.async_set("light.indicator_1", "on", {"effect_list": ["none", "pulse"]})
    hass.states.async_set("light.indicator_2", "on", {"effect_list": ["pulse", "rainbow"]})
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/look_capabilities", blocks=[
        {"id": "in_1", "kind": "stub_input", "settings": {}},
        {"id": "o1", "kind": "effect_light",
         "settings": {"lights": ["light.indicator_1", "light.indicator_2", "light.missing"]}},
        {"kind": "stub_light", "settings": {"lights": ["light.indicator_1"]}},
    ])
    assert result["effects"] == ["none", "pulse", "rainbow"]
    assert [o["kind"] for o in result["outputs"]] == ["effect_light", "stub_light"]
    assert result["outputs"][1]["capabilities"] == {}


# ---- save_alert ------------------------------------------------------------------------------


async def test_save_new_alert_gets_ids_and_goes_last(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert={
        "name": "Dishwasher", "looks": {},
        "blocks": [{"kind": "stub_input", "settings": {
            "when": [{"condition": "state", "entity_id": "sensor.dishwasher_operation_state",
                      "state": "finished"}]}},
            {"kind": "stub_light", "settings": {"lights": "light.indicator_2"}}],
    })
    assert result["ok"]
    alert = result["alert"]
    assert alert["id"].startswith("dishwasher_")
    first, second = (b["id"] for b in alert["blocks"])
    assert first.startswith("stub_input_") and second.startswith("stub_light_")
    # Settings normalised: defaults filled, a single entity made a list.
    assert alert["blocks"][0]["settings"]["state"] == "needs_you"
    assert alert["blocks"][1]["settings"]["lights"] == ["light.indicator_2"]
    stored = entry.options["alerts"]
    assert [a["id"] for a in stored] == ["washer_abc123", "bins_def456", alert["id"]]
    assert stored[2] == alert


async def test_save_existing_alert_replaces_it_in_place(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    changed = {**ALERT, "name": "Washer"}
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert=changed)
    assert result["ok"]
    assert [a["name"] for a in entry.options["alerts"]] == ["Washer", "Bins"]
    assert entry.options["alerts"][0]["id"] == "washer_abc123"  # stable on rename


async def test_save_alert_keeps_attention_and_writes_flash_for_a_downgrade(
        hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    changed = {**ALERT, "looks": {
        "needs_you": {"color": [0, 200, 80], "brightness": 80, "attention": "brighten"},
        "heads_up": {"color": [255, 140, 0], "brightness": 60, "attention": "flash"},
        "running": {"color": [0, 0, 255], "brightness": 40, "flash": True},  # an old page
        "scheduled": {"color": [0, 90, 255], "brightness": 30, "attention": "default"}}}
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert=changed)
    assert result["ok"]
    looks = entry.options["alerts"][0]["looks"]
    assert {state: (look["attention"], look["flash"]) for state, look in looks.items()} == {
        "needs_you": ("brighten", False), "heads_up": ("flash", True),
        "running": ("flash", True), "scheduled": ("default", False)}


async def test_bad_block_refused_with_a_field_path(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    before = dict(entry.options)
    bad = {**ALERT, "name": "", "looks": {"needs_you": {"color": [0, 0, 300]}}, "blocks": [
        {"id": "in_1", "kind": "stub_input", "settings": {"state": "sometimes"}}]}
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert=bad)
    assert result["ok"] is False
    paths = {e["path"] for e in result["errors"]}
    assert paths == {"name", "looks.needs_you", "blocks[0].when", "blocks[0].state"}
    assert entry.options == before


async def test_kind_validation_reports_the_row(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    bad = {**ALERT, "blocks": [
        *ALERT["blocks"],
        {"id": "cal_1", "kind": "stub_calendar", "settings": {
            "calendar": "calendar.waste_collection",
            "kinds": [{"pattern": "Paper"}, {"pattern": "!Glass"}]}},
    ]}
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert=bad)
    assert result == {"ok": False, "errors": [
        {"path": "blocks[3].kinds[1].pattern", "message": "must not start with !"}]}


async def test_trigger_condition_refused(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    bad = {**ALERT, "blocks": [{"id": "in_1", "kind": "stub_input", "settings": {
        "when": [{"condition": "trigger", "id": "x"}]}}]}
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert=bad)
    assert result["ok"] is False
    assert result["errors"][0]["path"] == "blocks[0].when"


async def test_unknown_kinds_survive_a_save(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    future = {"id": "future_1", "kind": "from_a_newer_version", "settings": {"x": [1, 2]}}
    result = await _ok(client, type=f"{DOMAIN}/save_alert",
                       alert={**ALERT, "blocks": [*ALERT["blocks"], future]})
    assert result["ok"]
    assert entry.options["alerts"][0]["blocks"][-1] == future


async def test_save_alert_that_was_removed(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    response = await _call(client, type=f"{DOMAIN}/save_alert",
                           alert={**ALERT, "id": "gone_000000"})
    assert response["error"]["code"] == "unknown_alert"


async def test_save_sends_the_update_signal(hass: HomeAssistant, entry, hass_ws_client) -> None:
    from homeassistant.helpers.dispatcher import async_dispatcher_connect

    seen: list[bool] = []
    async_dispatcher_connect(hass, SIGNAL_UPDATE, lambda: seen.append(True))
    client = await hass_ws_client(hass)
    await _ok(client, type=f"{DOMAIN}/save_alert", alert=ALERT)
    await hass.async_block_till_done()
    assert seen


# ---- remove, reorder, house ----------------------------------------------------------------------


async def test_remove_alert(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    await _ok(client, type=f"{DOMAIN}/remove_alert", alert_id="washer_abc123")
    assert [a["id"] for a in entry.options["alerts"]] == ["bins_def456"]
    response = await _call(client, type=f"{DOMAIN}/remove_alert", alert_id="washer_abc123")
    assert response["error"]["code"] == "unknown_alert"


async def test_reorder(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    await _ok(client, type=f"{DOMAIN}/reorder", order=["bins_def456", "washer_abc123"])
    assert [a["id"] for a in entry.options["alerts"]] == ["bins_def456", "washer_abc123"]
    for order in (["bins_def456"], ["bins_def456", "washer_abc123", "x"],
                  ["bins_def456", "bins_def456"]):
        response = await _call(client, type=f"{DOMAIN}/reorder", order=order)
        assert response["error"]["code"] == "invalid_order"


async def test_save_house(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/save_house",
                       house_blocks=[{"kind": "stub_night", "settings": {}}],
                       default_snooze_minutes=30)
    assert result["ok"]
    assert entry.options["default_snooze_minutes"] == 30
    (block,) = entry.options["house_blocks"]
    assert block["kind"] == "stub_night" and block["id"].startswith("stub_night_")
    assert len(entry.options["alerts"]) == 2


async def test_save_house_refuses_bad_blocks_and_snooze(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/save_house",
                       house_blocks=[{"kind": "stub_input", "settings": {}}],
                       default_snooze_minutes=0)
    assert result["ok"] is False
    paths = {e["path"] for e in result["errors"]}
    assert {"house_blocks[0]", "default_snooze_minutes"} <= paths
    assert entry.options.get("house_blocks") == []


# ---- the running house -------------------------------------------------------------------------


async def test_set_mode(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    assert await _ok(client, type=f"{DOMAIN}/set_mode", alert_id="washer_abc123", mode="live")
    assert entry.runtime_data.state.alert("washer_abc123").mode.value == "live"
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe"})
    await client.receive_json()
    washer = (await client.receive_json())["event"]["alerts"][0]
    assert washer["mode"] == "live"
    response = await _call(client, type=f"{DOMAIN}/set_mode", alert_id="nope", mode="live")
    assert response["error"]["code"] == "unknown_alert"


async def test_test_override(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/test", alert_id="washer_abc123",
                       state="needs_you", look={"color": [1, 2, 3], "brightness": 50})
    assert result["ok"] and result["until"]
    test = entry.runtime_data.tests["washer_abc123"]
    assert test.state.value == "needs_you"
    assert test.looks.looks[0].color == (1, 2, 3)
    result = await _ok(client, type=f"{DOMAIN}/test", alert_id="washer_abc123",
                       state="needs_you", look={"color": [1, 2]})
    assert result["ok"] is False and result["errors"][0]["path"] == "look"
    response = await _call(client, type=f"{DOMAIN}/test", alert_id="washer_abc123", state="off")
    assert response["error"]["code"] == "invalid_format"


async def test_mode_and_test_need_a_running_entry(hass: HomeAssistant, entry, hass_ws_client) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    response = await _call(client, type=f"{DOMAIN}/set_mode", alert_id="washer_abc123", mode="live")
    assert response["error"]["code"] == "not_available"
    response = await _call(client, type=f"{DOMAIN}/test", alert_id="washer_abc123",
                           state="needs_you")
    assert response["error"]["code"] == "not_available"


async def test_conditions_are_validated_by_home_assistant(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    bad = {**ALERT, "blocks": [{"id": "in_1", "kind": "stub_input", "settings": {
        "when": [{"condition": "numeric_state", "entity_id": "sensor.level", "above": "lots"}]}}]}
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert=bad)
    assert result["ok"] is False
    assert [e["path"] for e in result["errors"]] == ["blocks[0].when"]
    result = await _ok(client, type=f"{DOMAIN}/save_house", default_snooze_minutes=60,
                       house_blocks=[{"kind": "night_stub_with_when", "settings": {}}])
    assert result["ok"] is True  # unknown kinds aren't validated (kept as they are)


async def test_block_order_is_saved_as_given(hass: HomeAssistant, entry, hass_ws_client) -> None:
    """The first reaction that handles a press wins: the order the page sends is the order
    stored, whatever the stages (the page groups by stage for display only)."""
    client = await hass_ws_client(hass)
    blocks = [ALERT["blocks"][2], ALERT["blocks"][1], ALERT["blocks"][0]]  # output, ack, input
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert={**ALERT, "blocks": blocks})
    assert result["ok"]
    assert [b["id"] for b in entry.options["alerts"][0]["blocks"]] == ["out_1", "ack_1", "in_1"]


# ---- history -------------------------------------------------------------------------------------


async def test_history_without_the_logbook(hass: HomeAssistant, entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    response = await _call(client, type=f"{DOMAIN}/history", alert_id="washer_abc123")
    assert response["error"]["code"] == "not_available"


async def test_actions_are_validated_by_home_assistant_at_save(
        hass: HomeAssistant, entry, hass_ws_client) -> None:
    from custom_components.glance_glow.core.blocks.run_action import RunAnAction

    hass.data[CATALOGUE_KEY] = Catalogue((*STUB_KINDS, EffectLight, RunAnAction))
    client = await hass_ws_client(hass)
    bad = {**ALERT, "blocks": [*ALERT["blocks"], {"id": "run_1", "kind": "run_action",
                                                  "settings": {"action": [{"delay": "soon"}]}}]}
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert=bad)
    assert result["ok"] is False
    assert [e["path"] for e in result["errors"]] == ["blocks[3].action"]
    good = {**ALERT, "blocks": [*ALERT["blocks"], {"id": "run_1", "kind": "run_action",
                                                   "settings": {"action": [{"delay": 5}]}}]}
    assert (await _ok(client, type=f"{DOMAIN}/save_alert", alert=good))["ok"] is True
    # A template in a key is refused too (static values only in v0.1).
    keyed = {**ALERT, "blocks": [*ALERT["blocks"], {"id": "run_1", "kind": "run_action",
             "settings": {"action": [{"action": "notify.notify",
                                      "data": {"{{ 'message' }}": "hi"}}]}}]}
    result = await _ok(client, type=f"{DOMAIN}/save_alert", alert=keyed)
    assert result["ok"] is False and result["errors"][0]["path"] == "blocks[3].action"


async def test_not_available_says_glance_glow_is_not_running(
        hass: HomeAssistant, entry, hass_ws_client) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    response = await _call(client, type=f"{DOMAIN}/set_mode", alert_id="washer_abc123", mode="live")
    assert response["error"] == {"code": "not_available", "message": "Glance Glow isn't running"}


# ---- GG-26a2: the house's lights ---------------------------------------------------------------

LIGHTS = {"light.indicator_1": {"resting_level": 40, "attention": "brighten",
                                "brighten_seconds": 5, "brighten_level": 90},
          "light.gone": {"resting_level": 20, "attention": "none", "brighten_seconds": 3,
                         "brighten_level": 100}}


@pytest.fixture
async def lit_entry(hass: HomeAssistant) -> MockConfigEntry:
    hass.data[CATALOGUE_KEY] = Catalogue((*STUB_KINDS, EffectLight))
    entry = MockConfigEntry(domain=DOMAIN, options={
        "alerts": [ALERT, SECOND], "house_blocks": [], "default_snooze_minutes": 60,
        "lights": LIGHTS})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize("command", [
    {"type": f"{DOMAIN}/save_alert", "alert": {**ALERT, "name": "Washer"}},
    {"type": f"{DOMAIN}/save_alert", "alert": {"name": "New", "looks": {}, "blocks": []}},
    {"type": f"{DOMAIN}/remove_alert", "alert_id": "bins_def456"},
    {"type": f"{DOMAIN}/reorder", "order": ["bins_def456", "washer_abc123"]},
    {"type": f"{DOMAIN}/save_house", "house_blocks": [], "default_snooze_minutes": 30},
])
async def test_every_save_keeps_the_lights(hass: HomeAssistant, lit_entry, hass_ws_client,
                                           command) -> None:
    client = await hass_ws_client(hass)
    result = await _ok(client, **command)
    assert result["ok"]
    assert lit_entry.options["lights"] == LIGHTS


async def test_save_house_sets_the_lights(hass: HomeAssistant, lit_entry, hass_ws_client) -> None:
    hass.states.async_set("light.indicator_2", "off")
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/save_house", house_blocks=[],
                       default_snooze_minutes=60,
                       lights={"light.indicator_2": {"resting_level": 30, "attention": "flash"},
                               "light.gone": LIGHTS["light.gone"]})
    assert result["ok"]
    # A light Home Assistant doesn't know is kept, with a warning (never blocks the save).
    assert result["warnings"] == [{"path": "lights[light.gone]",
                                   "message": "Home Assistant doesn't know this light"}]
    assert lit_entry.options["lights"] == {
        "light.indicator_2": {"resting_level": 30, "attention": "flash",
                              "brighten_seconds": 3, "brighten_level": 100},
        "light.gone": LIGHTS["light.gone"]}
    assert lit_entry.runtime_data.house.light("light.indicator_2").resting_level == 30


async def test_save_house_refuses_bad_lights(hass: HomeAssistant, lit_entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/save_house", house_blocks=[],
                       default_snooze_minutes=60,
                       lights={"light.indicator_2": {"resting_level": 0, "attention": "default"},
                               "switch.kettle": {}})
    assert result["ok"] is False
    assert {e["path"] for e in result["errors"]} == {
        "lights[light.indicator_2].resting_level", "lights[light.indicator_2].attention",
        "lights[switch.kettle]"}
    assert lit_entry.options["lights"] == LIGHTS


async def test_snapshot_has_the_lights_and_the_lights_alerts_use(
        hass: HomeAssistant, lit_entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe"})
    await client.receive_json()
    house = (await client.receive_json())["event"]["house"]
    assert house["lights"] == LIGHTS
    assert house["light_targets"] == []  # the stub alerts have no Light block


async def test_look_capabilities_say_what_default_means(
        hass: HomeAssistant, lit_entry, hass_ws_client) -> None:
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/look_capabilities", blocks=[
        {"kind": "effect_light", "settings": {"lights": ["light.indicator_1",
                                                         "light.indicator_2"]}}])
    assert result["lights"] == {
        "light.indicator_1": LIGHTS["light.indicator_1"],
        "light.indicator_2": {"resting_level": 100, "attention": "none",
                              "brighten_seconds": 3, "brighten_level": 100}}


async def test_the_old_scale_becomes_resting_levels_at_the_next_save(
        hass: HomeAssistant, hass_ws_client, caplog) -> None:
    hass.data[CATALOGUE_KEY] = Catalogue((*STUB_KINDS, EffectLight))
    old = {**SECOND, "blocks": [
        {"id": "l1", "kind": "light", "settings": {"lights": ["light.a", "light.b"],
                                                    "scale": 30}},
        {"id": "l2", "kind": "light", "settings": {"lights": ["light.b"], "scale": 60}}]}
    entry = MockConfigEntry(domain=DOMAIN, options={"alerts": [old]})  # as 0.1 stored it
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert "light.b had different brightness scales" in caplog.text
    assert entry.runtime_data.house.light("light.a").resting_level == 30
    assert "lights" not in entry.options  # nothing written until a save
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/subscribe"})
    await client.receive_json()
    house = (await client.receive_json())["event"]["house"]
    assert house["light_targets"] == ["light.a", "light.b"]
    assert house["lights"]["light.b"]["resting_level"] == 30
    await _ok(client, type=f"{DOMAIN}/reorder", order=["bins_def456"])
    assert entry.options["lights"] == {
        "light.a": {"resting_level": 30, "attention": "none", "brighten_seconds": 3,
                    "brighten_level": 100},
        "light.b": {"resting_level": 30, "attention": "none", "brighten_seconds": 3,
                    "brighten_level": 100}}
    # The old scales stay in the blocks (a downgrade keeps them).
    assert [b["settings"]["scale"] for b in entry.options["alerts"][0]["blocks"]] == [30, 60]


# ---- GG-26c: Try ---------------------------------------------------------------------------------


async def test_try_light_plays_the_saved_attention(hass: HomeAssistant, lit_entry,
                                                   hass_ws_client, monkeypatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    async def record(call) -> None:
        calls.append((call.service, dict(call.data)))

    for service in ("turn_on", "turn_off"):
        hass.services.async_register("light", service, record)
    hass.states.async_set("light.indicator_1", "off", {"supported_features": 0})
    hass.states.async_set("light.indicator_2", "off", {"supported_features": 0})
    client = await hass_ws_client(hass)
    result = await _ok(client, type=f"{DOMAIN}/try_light", light="light.indicator_1")
    assert result == {"ok": True, "played": True}
    # Brighten to its saved level on the dim white look (it shows nothing now).
    assert calls[0] == ("turn_on", {"entity_id": "light.indicator_1",
                                    "rgb_color": [255, 255, 255], "brightness_pct": 90})
    # Attention none: nothing to play.
    result = await _ok(client, type=f"{DOMAIN}/try_light", light="light.indicator_2")
    assert result == {"ok": True, "played": False}
    # A Room Routines light is refused.
    runtime = lit_entry.runtime_data
    monkeypatch.setattr(runtime.room_routines, "room_lights",
                        lambda: frozenset({"light.indicator_1"}))
    response = await _call(client, type=f"{DOMAIN}/try_light", light="light.indicator_1")
    assert response["error"]["code"] == "room_routines"
    assert len(calls) == 1


async def test_try_light_needs_a_running_entry(hass: HomeAssistant, lit_entry,
                                               hass_ws_client) -> None:
    assert await hass.config_entries.async_unload(lit_entry.entry_id)
    await hass.async_block_till_done()
    client = await hass_ws_client(hass)
    response = await _call(client, type=f"{DOMAIN}/try_light", light="light.indicator_1")
    assert response["error"]["code"] == "not_available"
