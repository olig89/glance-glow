"""GG-22a: the Room Routines light driver against the fake Room Routines: holds started, shrunk,
ended and handed between alerts, flashes, refusals, effects and holds ended elsewhere."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.glance_glow import runtime as runtime_module

from custom_components.glance_glow.adapters.room_routines import RoomRoutines, source_for
from custom_components.glance_glow.const import DOMAIN
from custom_components.glance_glow.core.catalogue import Catalogue, discover_kinds
from custom_components.glance_glow.core.model import AlertState, Claim, Look, LookSet, Mode
from custom_components.glance_glow.core.state import AlertRuntime, RuntimeState
from custom_components.glance_glow.drivers.room_routines import (
    ISSUE_NOT_HOLDABLE,
    RoomRoutinesDriver,
)

from .fake_room_routines import FakeRoomRoutines, room
from .helpers import TEST_KINDS, alert, block, cond, house, setup_entry, stored

ISLAND, SHELF, PENDANT, CIRCUIT, LOOSE = (
    "light.island", "light.shelf", "light.pendant", "switch.kitchen_circuit", "light.loose")
ROOMS = {"kitchen": room("Kitchen", [ISLAND, SHELF, CIRCUIT], power=[CIRCUIT]),
         "hall": room("Hall", [PENDANT], mode="off")}
RED = LookSet.single(Look((255, 0, 0), 80))
GREEN = LookSet.single(Look((0, 255, 0), 50))
TWO = LookSet((Look((0, 0, 255), 40), Look((255, 255, 0), 60)))


def rr_look(looks: LookSet) -> dict:
    look = looks.looks[0]
    return {"on": True, "rgb_color": look.color, "brightness_pct": float(look.brightness)}


def claim(target: str, looks: LookSet | None, alert_id: str = "a", token: str | None = None,
          priority: int = 0, test: bool = False, attention: str | None = None,
          brighten: tuple[int, float] | None = None) -> Claim:
    """A token without an attention named is a flash's."""
    if attention is None:
        attention = "brighten" if brighten else "flash" if token else "none"
    return Claim("room_routines", target, alert_id, priority, looks, live=True,
                 flash_token=token, test=test, attention=attention,
                 brighten_pct=brighten[0] if brighten else None,
                 brighten_seconds=brighten[1] if brighten else None)


@pytest.fixture
def fake(hass: HomeAssistant) -> FakeRoomRoutines:
    return FakeRoomRoutines(hass, ROOMS)


@pytest.fixture
async def driver(hass: HomeAssistant, fake):
    rr = RoomRoutines(hass)
    rr.async_listen()
    await rr.async_refresh()
    d = RoomRoutinesDriver(hass)
    d.attach(rr)
    d.alert_name = lambda alert_id: f"Alert {alert_id.upper()}"
    yield d
    await d.async_stop()
    rr.async_stop()


def held(fake: FakeRoomRoutines) -> dict[str, dict[str, dict]]:
    return {source: hold["lights"] for source, hold in fake.holds.items()}


async def test_start_shrink_end(hass, fake, driver) -> None:
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED), SHELF: claim(SHELF, TWO)},
                                   (), False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED), SHELF: rr_look(TWO)}}
    assert fake.holds["glance_glow.a"]["name"] == "Alert A"
    assert set(lit) == {ISLAND, SHELF}
    # Re-sent every apply; Room Routines does nothing for an unchanged repeat.
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED), SHELF: claim(SHELF, TWO)},
                                   lit, False)
    assert fake.commands == ["glance_glow.a"]
    # Showing nothing on a light hands it back (never on: false).
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED), SHELF: None}, lit, False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}
    assert set(lit) == {ISLAND}
    lit = await driver.async_apply({ISLAND: None}, lit, False)
    assert held(fake) == {} and set(lit) == set()
    assert fake.calls[-1] == ("inform_end", {"source": "glance_glow.a"})
    assert all("on" not in look or look["on"] for _, data in fake.calls
               for look in data.get("lights", {}).values())


async def test_a_light_moves_between_alerts_without_falling_back(hass, fake, driver) -> None:
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, "a"),
                                    SHELF: claim(SHELF, RED, "a")}, (), False)
    fake.calls.clear()
    # b now wins the island (a Test, or a's state ending while b's shows).
    lit = await driver.async_apply({SHELF: claim(SHELF, RED, "a"),
                                    ISLAND: claim(ISLAND, GREEN, "b", priority=1)}, lit, False)
    # b takes it first (a, started earlier, still shows it), then a lets go.
    assert [(s, d["source"]) for s, d in fake.calls] == [
        ("inform_start", "glance_glow.b"), ("inform_start", "glance_glow.a")]
    assert held(fake) == {"glance_glow.a": {SHELF: rr_look(RED)},
                          "glance_glow.b": {ISLAND: rr_look(GREEN)}}
    fake.calls.clear()
    # a shows nothing any more: b starts (unchanged) before a ends.
    lit = await driver.async_apply({ISLAND: claim(ISLAND, GREEN, "b"), SHELF: None}, lit, False)
    assert [(s, d["source"]) for s, d in fake.calls] == [
        ("inform_start", "glance_glow.b"), ("inform_end", "glance_glow.a")]
    assert set(lit) == {ISLAND}


async def test_flash_on_a_new_token_only(hass, fake, driver) -> None:
    s = source_for("a")
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t1")}, (), False)
    assert fake.flashes == [s]
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t1")}, lit, False)
    assert fake.flashes == [s] and fake.commands == [s]  # kept flash: no re-send at all
    lit = await driver.async_apply({ISLAND: claim(ISLAND, GREEN, token="t1")}, lit, False)
    assert fake.flashes == [s]  # a changed look, same occurrence: no flash
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t2")}, lit, False)
    assert fake.flashes == [s, s]  # a new occurrence
    # A shrink never flashes, even with a new token on the light that stays.
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t3"),
                                    SHELF: claim(SHELF, RED, token="t3")}, lit, False)
    assert fake.flashes == [s, s, s]
    await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t3")}, lit, False)
    assert fake.flashes == [s, s, s]


async def test_no_flash_after_a_restart(hass, fake, driver) -> None:
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t1")}, (ISLAND,), True)
    assert fake.flashes == [] and held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}
    await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t1")}, lit, False)
    assert fake.flashes == []


async def test_a_refused_replace_keeps_what_can_be_held(hass, fake, driver) -> None:
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED), SHELF: claim(SHELF, RED)},
                                   (), False)
    # The shelf leaves its room; the cached rooms don't know yet (no event).
    fake.rooms["kitchen"] = room("Kitchen", [ISLAND])
    lit = await driver.async_apply({ISLAND: claim(ISLAND, GREEN), SHELF: claim(SHELF, GREEN)},
                                   lit, False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(GREEN)}}
    assert set(lit) == {ISLAND}
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{ISSUE_NOT_HOLDABLE}_a")
    assert issue is not None
    assert issue.translation_placeholders == {"alert": "Alert A", "lights": SHELF}
    # Nothing holdable left: the hold ends rather than staying as it was.
    fake.rooms = {"hall": room("Hall", [PENDANT])}
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED)}, lit, False)
    assert held(fake) == {} and set(lit) == set()
    # Back in a room: the issue clears.
    fake.rooms = dict(ROOMS)
    await driver.room_routines.async_refresh()
    await driver.async_apply({ISLAND: claim(ISLAND, RED)}, lit, False)
    assert ir.async_get(hass).async_get_issue(DOMAIN, f"{ISSUE_NOT_HOLDABLE}_a") is None


async def test_lights_that_cant_be_held_are_left_out(hass, fake, driver) -> None:
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED), CIRCUIT: claim(CIRCUIT, RED),
                                    LOOSE: claim(LOOSE, RED)}, (), False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}
    assert set(lit) == {ISLAND}
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"{ISSUE_NOT_HOLDABLE}_a")
    assert issue.translation_placeholders["lights"] == f"{LOOSE}, {CIRCUIT}"


async def test_a_hold_ended_elsewhere_comes_back(hass, fake, driver) -> None:
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED)}, (), False)
    fake.end_on_page("glance_glow.a")
    await driver.async_apply({ISLAND: claim(ISLAND, RED)}, lit, False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}


async def test_the_effect_when_every_light_offers_it(hass, fake, driver, caplog) -> None:
    pulse = LookSet.single(Look((0, 255, 0), 50, effect="pulse"))
    hass.states.async_set(ISLAND, "on", {"effect_list": ["None", "Pulse"]})
    hass.states.async_set(SHELF, "on", {"effect_list": ["PULSE"]})
    hass.states.async_set(PENDANT, "on", {"effect_list": ["Rainbow"]})
    await driver.async_apply({ISLAND: claim(ISLAND, pulse), SHELF: claim(SHELF, pulse)}, (),
                             False)
    assert fake.holds["glance_glow.a"]["effect"] == "Pulse"  # the first light's spelling
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            await driver.async_apply({ISLAND: claim(ISLAND, pulse),
                                      PENDANT: claim(PENDANT, pulse)}, (), False)
    assert fake.holds["glance_glow.a"]["effect"] is None
    assert caplog.text.count("has no effect") == 1


async def test_unavailable_sends_nothing(hass: HomeAssistant) -> None:
    d = RoomRoutinesDriver(hass)
    d.attach(RoomRoutines(hass))
    lit = await d.async_apply({ISLAND: claim(ISLAND, RED)}, (SHELF,), False)
    assert set(lit) == {SHELF}  # the last known status kept
    await d.async_flash([ISLAND])  # press feedback: nothing for room lights


# --- brighten ---------------------------------------------------------------------------------


def tick(hass: HomeAssistant, freezer, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)


async def test_brighten_then_the_resting_look(hass, fake, driver, freezer) -> None:
    asked = []
    driver.request_evaluation = lambda: asked.append(1)
    bright = claim(ISLAND, RED, token="t1", brighten=(100, 3.0))
    lit = await driver.async_apply({ISLAND: bright}, (), False)
    assert held(fake)["glance_glow.a"][ISLAND]["brightness_pct"] == 100.0
    lit = await driver.async_apply({ISLAND: bright}, lit, False)  # still brightening
    assert held(fake)["glance_glow.a"][ISLAND]["brightness_pct"] == 100.0
    tick(hass, freezer, 3.1)
    await hass.async_block_till_done()
    assert asked == [1]
    await driver.async_apply({ISLAND: bright}, lit, False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}
    assert fake.flashes == []  # neither replace flashes
    assert fake.commands == ["glance_glow.a", "glance_glow.a"]


async def test_a_newer_token_ends_a_brighten(hass, fake, driver, freezer) -> None:
    asked = []
    driver.request_evaluation = lambda: asked.append(1)
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t1",
                                                  brighten=(100, 3.0))}, (), False)
    tick(hass, freezer, 1)
    await driver.async_apply({ISLAND: claim(ISLAND, GREEN, token="t2")}, lit, False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(GREEN)}}
    assert fake.flashes == ["glance_glow.a"]  # t2 flashes
    tick(hass, freezer, 5)
    await hass.async_block_till_done()
    assert asked == []  # the brighten's timer was cancelled


async def test_no_brighten_after_a_restart(hass, fake, driver) -> None:
    await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t1", brighten=(100, 3.0))},
                             (ISLAND,), True)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}


# --- in the runtime ---------------------------------------------------------------------------


@pytest.fixture
def real_catalogue(monkeypatch):
    monkeypatch.setattr(runtime_module, "default_catalogue",
                        lambda: Catalogue([*discover_kinds(), *TEST_KINDS]))


def rr_alert(alert_id: str, lights: list[str], color: list[int]) -> dict:
    options = alert(alert_id, block("in", "stub_input", when=cond(f"input_boolean.{alert_id}")),
                    block("rr", "room_routines_light", lights=lights),
                    name=f"Alert {alert_id.upper()}")
    options["looks"] = {"needs_you": {"color": color, "brightness": 80, "attention": "flash"}}
    return options


@pytest.mark.usefixtures("real_catalogue")
async def test_alerts_on_room_lights_through_the_runtime(hass: HomeAssistant, hass_storage,
                                                         fake, freezer) -> None:
    for name in ("a", "b"):
        hass.states.async_set(f"input_boolean.{name}", "off")
    stored(hass_storage, RuntimeState(alerts={"a": AlertRuntime(mode=Mode.LIVE),
                                              "b": AlertRuntime(mode=Mode.LIVE)}))
    entry = await setup_entry(hass, house(rr_alert("a", [ISLAND], [255, 0, 0]),
                                          rr_alert("b", [ISLAND, SHELF], [0, 255, 0])))
    runtime = entry.runtime_data
    red = {"on": True, "rgb_color": (255, 0, 0), "brightness_pct": 80.0}
    green = {**red, "rgb_color": (0, 255, 0)}
    assert fake.holds == {}
    hass.states.async_set("input_boolean.b", "on")
    await hass.async_block_till_done()
    assert held(fake) == {"glance_glow.b": {ISLAND: green, SHELF: green}}
    assert fake.holds["glance_glow.b"]["name"] == "Alert B" and fake.flashes == ["glance_glow.b"]
    hass.states.async_set("input_boolean.a", "on")  # a is first in the list: it takes the island
    await hass.async_block_till_done()
    assert held(fake) == {"glance_glow.a": {ISLAND: red}, "glance_glow.b": {SHELF: green}}
    assert set(runtime.state.lit_targets("room_routines")) == {ISLAND, SHELF}
    fake.calls.clear()
    hass.states.async_set("input_boolean.a", "off")  # handed back to b, never to the room
    await hass.async_block_till_done()
    assert [(c, d["source"]) for c, d in fake.calls] == [
        ("inform_start", "glance_glow.b"), ("inform_end", "glance_glow.a")]
    assert held(fake) == {"glance_glow.b": {ISLAND: green, SHELF: green}}

    # A Test of a on the island b holds: a's hold for ten seconds, then b's again.
    await runtime.async_test("a", AlertState.HEADS_UP)
    assert set(held(fake)) == {"glance_glow.a", "glance_glow.b"}
    assert set(held(fake)["glance_glow.a"]) == {ISLAND}
    assert set(held(fake)["glance_glow.b"]) == {SHELF}
    tick(hass, freezer, 11)
    await hass.async_block_till_done()
    await runtime.async_evaluate()
    assert held(fake) == {"glance_glow.b": {ISLAND: green, SHELF: green}}

    hass.states.async_set("input_boolean.b", "off")  # showing nothing hands the lights back
    await hass.async_block_till_done()
    assert held(fake) == {} and runtime.state.lit_targets("room_routines") == ()


@pytest.mark.usefixtures("real_catalogue")
async def test_log_only_sends_nothing(hass: HomeAssistant, hass_storage, fake) -> None:
    hass.states.async_set("input_boolean.a", "on")
    stored(hass_storage, RuntimeState(alerts={"a": AlertRuntime(mode=Mode.LOG_ONLY)}))
    await setup_entry(hass, house(rr_alert("a", [ISLAND], [255, 0, 0])))
    assert fake.calls == [] and fake.holds == {}


# --- GG-22b: reconcile, outages, removal ------------------------------------------------------


async def test_an_orphaned_hold_is_ended(hass, fake, driver) -> None:
    rr = driver.room_routines
    await rr.async_start("glance_glow.gone", {SHELF: {"rgb_color": [1, 2, 3]}})  # a deleted alert
    await rr.async_start("other.washer", {PENDANT: {"rgb_color": [1, 2, 3]}})
    await rr.async_refresh()
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED)}, (SHELF,), True)
    assert held(fake).keys() == {"glance_glow.a", "other.washer"}
    assert set(lit) == {ISLAND}  # the orphan's light is no longer lit
    fake.calls.clear()
    await driver.async_apply({ISLAND: claim(ISLAND, RED)}, lit, False)
    assert [c for c, _ in fake.calls] == ["inform_start"]  # reconciled once, not every time


async def test_a_restart_takes_over_kept_holds_without_a_flash(hass, fake, driver) -> None:
    rr = driver.room_routines
    # Before the restart a held the island and the shelf (and flashed).
    await rr.async_start("glance_glow.a", {ISLAND: {"rgb_color": [255, 0, 0]},
                                           SHELF: {"rgb_color": [255, 0, 0]}}, flash=True)
    await rr.async_refresh()
    fake.flashes.clear()
    # Its config changed meanwhile: only the island now.
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t1")}, (ISLAND, SHELF),
                                   True)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}
    assert fake.flashes == [] and set(lit) == {ISLAND}


async def test_room_routines_reloaded_mid_run(hass, fake, driver) -> None:
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED)}, (), False)
    fake.unload()
    await hass.async_block_till_done()
    lit = await driver.async_apply({ISLAND: claim(ISLAND, GREEN), SHELF: claim(SHELF, GREEN)},
                                   lit, False)
    assert set(lit) == {ISLAND}  # nothing went through: as it was
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}
    fake.load()
    await hass.async_block_till_done()
    lit = await driver.async_apply({ISLAND: claim(ISLAND, GREEN), SHELF: claim(SHELF, GREEN)},
                                   lit, False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(GREEN), SHELF: rr_look(GREEN)}}
    assert set(lit) == {ISLAND, SHELF}


async def test_room_routines_missing_then_loaded(hass: HomeAssistant) -> None:
    rr = RoomRoutines(hass)
    rr.async_listen()
    d = RoomRoutinesDriver(hass)
    d.attach(rr)
    d.alert_name = lambda alert_id: "Washer"
    issues = ir.async_get(hass)
    lit = await d.async_apply({ISLAND: claim(ISLAND, RED)}, (), False)
    issue = issues.async_get_issue(DOMAIN, "room_routines_needed_a")
    assert issue is not None and issue.translation_placeholders == {"alert": "Washer"}
    assert set(lit) == set()
    fake = FakeRoomRoutines(hass, ROOMS)
    await hass.async_block_till_done()
    lit = await d.async_apply({ISLAND: claim(ISLAND, RED)}, lit, False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}
    assert issues.async_get_issue(DOMAIN, "room_routines_needed_a") is None
    await d.async_stop()
    rr.async_stop()


@pytest.mark.usefixtures("stub_runtime")
async def test_a_reload_keeps_holds_disabling_ends_them(hass: HomeAssistant, fake) -> None:
    await fake_hold(fake, "glance_glow.a", "other.washer")
    entry = await setup_entry(hass, house(alert("a", block("in", "stub_input",
                                                           when=cond("input_boolean.a")))))
    await fake_hold(fake, "glance_glow.a")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert "glance_glow.a" in fake.holds
    await hass.config_entries.async_set_disabled_by(entry.entry_id,
                                                    ConfigEntryDisabler.USER)
    await hass.async_block_till_done()
    assert list(fake.holds) == ["other.washer"]


@pytest.mark.usefixtures("stub_runtime")
async def test_removal_ends_every_hold(hass: HomeAssistant, fake, caplog) -> None:
    entry = await setup_entry(hass, house())
    await fake_hold(fake, "glance_glow.a", "glance_glow.b", "other.washer")
    assert (await hass.config_entries.async_remove(entry.entry_id))["require_restart"] is False
    assert list(fake.holds) == ["other.washer"]

    entry = await setup_entry(hass, house())
    await fake_hold(fake, "glance_glow.a")
    fake.set_up = False
    with caplog.at_level(logging.WARNING):
        await hass.config_entries.async_remove(entry.entry_id)
    assert "glance_glow.a" in fake.holds
    assert "Room Routines' page" in caplog.text


async def fake_hold(fake: FakeRoomRoutines, *sources: str) -> None:
    for source in sources:
        await fake.hass.services.async_call("room_routines", "inform_start", {
            "source": source, "lights": {ISLAND: {"rgb_color": [1, 2, 3]}}}, blocking=True)


@pytest.mark.usefixtures("real_catalogue")
async def test_a_deleted_alerts_hold_ends_after_the_reload(hass: HomeAssistant, hass_storage,
                                                          fake) -> None:
    for name in ("a", "b"):
        hass.states.async_set(f"input_boolean.{name}", "on")
    stored(hass_storage, RuntimeState(alerts={"a": AlertRuntime(mode=Mode.LIVE),
                                              "b": AlertRuntime(mode=Mode.LIVE)}))
    entry = await setup_entry(hass, house(rr_alert("a", [ISLAND], [255, 0, 0]),
                                          rr_alert("b", [SHELF], [0, 255, 0])))
    assert set(fake.holds) == {"glance_glow.a", "glance_glow.b"}
    fake.flashes.clear()
    hass.config_entries.async_update_entry(
        entry, options=house(rr_alert("a", [ISLAND, PENDANT], [255, 0, 0])))
    await hass.async_block_till_done()  # an alert removed: the entry reloads
    assert set(fake.holds) == {"glance_glow.a"}
    assert set(fake.holds["glance_glow.a"]["lights"]) == {ISLAND, PENDANT}
    assert fake.flashes == []  # the first apply after a start never flashes
    assert set(entry.runtime_data.state.lit_targets("room_routines")) == {ISLAND, PENDANT}


@pytest.mark.usefixtures("real_catalogue")
async def test_room_routines_arrives_after_glance_glow(hass: HomeAssistant,
                                                       hass_storage) -> None:
    hass.states.async_set("input_boolean.a", "on")
    stored(hass_storage, RuntimeState(alerts={"a": AlertRuntime(mode=Mode.LIVE)}))
    entry = await setup_entry(hass, house(rr_alert("a", [ISLAND], [255, 0, 0])))
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, "room_routines_needed_a") is not None
    assert entry.runtime_data.view("a").shown.state is AlertState.NEEDS_YOU  # reason unchanged
    fake = FakeRoomRoutines(hass, ROOMS)
    await hass.async_block_till_done()
    assert set(fake.holds) == {"glance_glow.a"}
    assert issues.async_get_issue(DOMAIN, "room_routines_needed_a") is None


# --- GG-27: outages, the reconcile mark, refusals, attention, stale issues, effects ---------


async def test_one_failed_call_ends_the_apply(hass, fake, driver) -> None:
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, "a"),
                                    SHELF: claim(SHELF, RED, "b")}, (), False)
    fake.set_up = False  # loaded but not answering: every call fails
    fake.attempts = 0
    await driver.async_apply({ISLAND: claim(ISLAND, GREEN, "a"),
                              SHELF: claim(SHELF, GREEN, "b"), PENDANT: claim(PENDANT, RED, "c")},
                             lit, False)
    assert fake.attempts == 1  # the first failure stops the rest of the apply


async def test_the_reconcile_mark_waits_for_an_answer_and_survives_failures(
        hass: HomeAssistant, fake) -> None:
    await fake_hold(fake, "glance_glow.gone")
    rr = RoomRoutines(hass)  # no answer yet
    d = RoomRoutinesDriver(hass)
    d.attach(rr)
    await d.async_apply({ISLAND: claim(ISLAND, RED)}, (), False)
    assert "glance_glow.gone" in fake.holds  # holds not listed yet: nothing ended, still marked
    await rr.async_refresh()
    fake.set_up = False  # the end fails
    await d.async_apply({ISLAND: claim(ISLAND, RED)}, (), False)
    assert "glance_glow.gone" in fake.holds
    fake.set_up = True
    await d.async_apply({ISLAND: claim(ISLAND, RED)}, (), False)
    assert "glance_glow.gone" not in fake.holds
    await d.async_stop()


async def test_a_refusal_is_logged_once_and_not_asked_again(hass, fake, driver,
                                                            caplog) -> None:
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED), SHELF: claim(SHELF, RED)},
                                   (), False)
    fake.rooms["kitchen"] = room("Kitchen", [ISLAND])  # the shelf leaves, without an event
    decision = {ISLAND: claim(ISLAND, RED), SHELF: claim(SHELF, RED)}
    with caplog.at_level(logging.DEBUG):
        for _ in range(3):
            lit = await driver.async_apply(decision, lit, False)
    asked_shelf = [d for c, d in fake.calls if c == "inform_start" and SHELF in d["lights"]]
    assert len(asked_shelf) == 2  # the first start, and the one refused replace
    assert caplog.text.count("refused its room lights") == 1
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED)}}
    fake.load({"kitchen": room("Kitchen", [ISLAND, SHELF])})  # Room Routines changed
    await hass.async_block_till_done()
    await driver.async_apply(decision, lit, False)
    assert held(fake) == {"glance_glow.a": {ISLAND: rr_look(RED), SHELF: rr_look(RED)}}


async def test_attention_waits_for_a_successful_send(hass, fake, driver, freezer) -> None:
    fake.set_up = False
    lit = await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t1"),
                                    SHELF: claim(SHELF, RED, "b", token="t1",
                                                 brighten=(100, 3.0))}, (), False)
    assert fake.flashes == [] and fake.holds == {}
    fake.set_up = True
    await driver.async_apply({ISLAND: claim(ISLAND, RED, token="t1"),
                              SHELF: claim(SHELF, RED, "b", token="t1", brighten=(100, 3.0))},
                             lit, False)
    assert fake.flashes == ["glance_glow.a"]  # played on the first send that went through
    assert held(fake)["glance_glow.b"][SHELF]["brightness_pct"] == 100.0


async def test_stale_issues_go_on_the_first_apply(hass, fake, driver) -> None:
    issues = ir.async_get(hass)
    for issue_id in ("room_routines_needed_gone", "room_routines_not_holdable_gone",
                     "room_routines_not_holdable_a"):
        ir.async_create_issue(hass, DOMAIN, issue_id, is_fixable=False,
                              severity=ir.IssueSeverity.WARNING,
                              translation_key="room_routines_needed",
                              translation_placeholders={"alert": "x", "lights": "y"})
    await driver.async_apply({ISLAND: claim(ISLAND, RED), LOOSE: claim(LOOSE, RED)}, (), False)
    assert issues.async_get_issue(DOMAIN, "room_routines_needed_gone") is None
    assert issues.async_get_issue(DOMAIN, "room_routines_not_holdable_gone") is None
    assert issues.async_get_issue(DOMAIN, "room_routines_not_holdable_a") is not None


@pytest.mark.usefixtures("stub_runtime")
async def test_removal_deletes_every_room_routines_issue(hass: HomeAssistant, fake) -> None:
    entry = await setup_entry(hass, house())
    for issue_id in ("room_routines_lights", "room_routines_needed_a",
                     "room_routines_not_holdable_b"):
        ir.async_create_issue(hass, DOMAIN, issue_id, is_fixable=False,
                              severity=ir.IssueSeverity.WARNING,
                              translation_key="room_routines_needed",
                              translation_placeholders={"alert": "x", "lights": "y"})
    await hass.config_entries.async_remove(entry.entry_id)
    assert not [i for (d, i) in ir.async_get(hass).issues if d == DOMAIN]


async def test_the_effect_stays_while_a_light_is_away(hass, fake, driver) -> None:
    pulse = LookSet.single(Look((0, 255, 0), 50, effect="pulse"))
    hass.states.async_set(ISLAND, "on", {"effect_list": ["Pulse"]})
    hass.states.async_set(SHELF, "on", {"effect_list": ["Pulse"]})
    decision = {ISLAND: claim(ISLAND, pulse), SHELF: claim(SHELF, pulse)}
    lit = await driver.async_apply(decision, (), False)
    hass.states.async_set(SHELF, "unavailable", {})
    lit = await driver.async_apply(decision, lit, False)
    hass.states.async_set(ISLAND, "unavailable", {})
    await driver.async_apply(decision, lit, False)
    assert fake.holds["glance_glow.a"]["effect"] == "Pulse"
    assert fake.commands == ["glance_glow.a"]  # never re-sent without it
