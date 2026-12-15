"""GG-08: the Light driver (sends, effects, flash, failures, returning lights, alternation), the
Room Routines guard, and the driver inside the runtime (flash once, not after a restart)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.components.light import LightEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.glance_glow import runtime as runtime_module
from custom_components.glance_glow.adapters.room_routines import (
    ISSUE_ID,
    RoomRoutines,
    room_routines_lights,
)
from custom_components.glance_glow.const import DOMAIN
from custom_components.glance_glow.core.catalogue import Catalogue, discover_kinds
from custom_components.glance_glow.core.model import Claim, LightSettings, Look, LookSet, Mode
from custom_components.glance_glow.core.state import AlertRuntime, RuntimeState
from custom_components.glance_glow.drivers.light import LightDriver

from .fake_room_routines import FakeRoomRoutines, room
from .helpers import TEST_KINDS, alert, block, cond, house, setup_entry, stored

L1, L2 = "light.indicator_1", "light.indicator_2"
RED = LookSet.single(Look((255, 0, 0), 80))
GREEN = LookSet.single(Look((0, 255, 0), 50))
PULSE = LookSet.single(Look((0, 255, 0), 50, effect="Pulse"))


class Lights:
    """Mocked light services that record calls (and can fail)."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = False
        for service in ("turn_on", "turn_off"):
            hass.services.async_register("light", service, self._handler(service))

    def _handler(self, service: str):
        async def handle(call: ServiceCall) -> None:
            if self.fail:
                raise HomeAssistantError("light is not answering")
            self.calls.append((service, dict(call.data)))
        return handle

    def add(self, entity_id: str, *, flash: bool = False, effects: list[str] | None = None,
            effect: str | None = None, state: str = "off") -> None:
        features = (LightEntityFeature.FLASH if flash else 0) | \
            (LightEntityFeature.EFFECT if effects else 0)
        attributes: dict[str, Any] = {"supported_features": int(features)}
        if effects is not None:
            attributes["effect_list"] = effects
            attributes["effect"] = effect
        self.hass.states.async_set(entity_id, state, attributes)

    def take(self) -> list[tuple[str, dict[str, Any]]]:
        calls, self.calls = self.calls, []
        return calls


@pytest.fixture
def lights(hass: HomeAssistant) -> Lights:
    return Lights(hass)


@pytest.fixture
async def driver(hass: HomeAssistant):
    """As the runtime makes it: with the entry's ``RoomRoutines`` (the guard reads its rooms)."""
    rr = RoomRoutines(hass)
    rr.async_listen()
    d = LightDriver(hass)
    d.attach(rr)
    yield d
    await d.async_stop()
    rr.async_stop()


def claim(target: str, looks: LookSet | None, token: str | None = None,
          attention: str | None = None, **brighten: Any) -> Claim:
    """A claim; a token plays a flash unless ``attention`` says otherwise."""
    return Claim("light", target, "a", 0, looks, live=True, flash_token=token,
                 attention=attention or ("flash" if token else "none"), **brighten)


def on(target: str, look: Look, **extra: Any) -> tuple[str, dict[str, Any]]:
    return ("turn_on", {"entity_id": target, "rgb_color": list(look.color),
                        "brightness_pct": look.brightness, **extra})


async def test_only_changes_are_sent_and_lit_follows(hass, lights, driver) -> None:
    lights.add(L1)
    lights.add(L2)
    lit = await driver.async_apply({L1: claim(L1, RED), L2: None}, (), False)
    assert lights.take() == [on(L1, RED.looks[0]), ("turn_off", {"entity_id": L2})]
    assert set(lit) == {L1}
    lit = await driver.async_apply({L1: claim(L1, RED), L2: None}, lit, False)
    assert lights.take() == []
    lit = await driver.async_apply({L1: claim(L1, GREEN)}, lit, False)
    assert lights.take() == [on(L1, GREEN.looks[0])]
    lit = await driver.async_apply({L1: None}, lit, False)
    assert lights.take() == [("turn_off", {"entity_id": L1})]
    assert set(lit) == set()


async def test_an_effect_is_sent_only_if_the_light_has_it(hass, lights, driver) -> None:
    lights.add(L1, effects=["None", "Pulse"])
    lights.add(L2, effects=["Rainbow"])
    await driver.async_apply({L1: claim(L1, PULSE), L2: claim(L2, PULSE)}, (), False)
    assert lights.take() == [on(L1, PULSE.looks[0], effect="Pulse"), on(L2, PULSE.looks[0])]


async def test_leaving_an_effect(hass, lights, driver) -> None:
    lights.add(L1, effects=["off", "Pulse"])
    lights.add(L2, effects=["Pulse"])
    await driver.async_apply({L1: claim(L1, PULSE), L2: claim(L2, PULSE)}, (), False)
    lights.take()
    await driver.async_apply({L1: claim(L1, GREEN), L2: claim(L2, GREEN)}, (), False)
    calls = lights.take()
    assert on(L1, GREEN.looks[0], effect="off") in calls  # the light's own "no effect"
    l2 = [c for c in calls if c[1]["entity_id"] == L2]
    assert l2 == [("turn_off", {"entity_id": L2}), on(L2, GREEN.looks[0])]  # off and on


async def test_an_effect_shown_by_the_light_itself_is_left_too(hass, lights, driver) -> None:
    lights.add(L1, effects=["None", "Pulse"], effect="Pulse", state="on")
    await driver.async_apply({L1: claim(L1, GREEN)}, (), False)
    assert lights.take() == [on(L1, GREEN.looks[0], effect="None")]


async def test_flash_once_with_flash_support_then_the_look(hass, lights, driver, freezer) -> None:
    lights.add(L1, flash=True)
    await driver.async_apply({L1: claim(L1, RED, "t1")}, (), False)
    assert lights.take() == [on(L1, RED.looks[0], flash="short")]
    freezer.tick(timedelta(seconds=3))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0])]  # the look again once the flash is over
    await driver.async_apply({L1: claim(L1, RED, "t1")}, (L1,), False)
    assert lights.take() == []  # same token: no second flash


async def test_flash_without_flash_support_is_off_then_on(hass, lights, driver) -> None:
    lights.add(L1)
    await driver.async_apply({L1: claim(L1, RED, "t1")}, (), False)
    assert lights.take() == [("turn_off", {"entity_id": L1}), on(L1, RED.looks[0])]
    await driver.async_apply({L1: claim(L1, GREEN, "t1")}, (L1,), False)
    assert lights.take() == [on(L1, GREEN.looks[0])]  # Night capping it: no flash
    await driver.async_apply({L1: claim(L1, RED, "t2")}, (L1,), False)
    assert lights.take() == [("turn_off", {"entity_id": L1}), on(L1, RED.looks[0])]


async def test_after_a_restart_the_first_decisions_prime_without_flashing(hass, lights,
                                                                          driver) -> None:
    lights.add(L1, flash=True)
    await driver.async_apply({L1: claim(L1, RED, "t1")}, (L1,), True)
    assert lights.take() == [on(L1, RED.looks[0])]
    await driver.async_apply({L1: claim(L1, RED, "t1")}, (L1,), False)
    assert lights.take() == []


async def test_a_failed_call_is_retried_and_logged_once(hass, lights, driver, caplog) -> None:
    lights.add(L1)
    lights.fail = True
    lit = await driver.async_apply({L1: claim(L1, RED, "t1")}, (), False)
    assert set(lit) == set()
    lit = await driver.async_apply({L1: claim(L1, RED, "t1")}, lit, False)
    assert len([r for r in caplog.records if r.levelname == "WARNING"
                and "Sending to light.indicator_1 failed" in r.getMessage()]) == 1
    lights.fail = False
    lit = await driver.async_apply({L1: claim(L1, RED, "t1")}, lit, False)
    assert lights.take() == [("turn_off", {"entity_id": L1}), on(L1, RED.looks[0])]  # flashed
    assert set(lit) == {L1}


async def test_a_light_coming_back_gets_its_look_again(hass, lights, driver) -> None:
    requested: list[int] = []
    driver.request_evaluation = lambda: requested.append(1)
    lights.add(L1, state="unavailable")
    lit = await driver.async_apply({L1: claim(L1, RED, "t1")}, (), False)
    assert lights.take() == [] and set(lit) == set()
    lights.add(L1, state="off")  # back
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0])]  # no flash on a return
    assert requested == [1]
    assert set(await driver.async_apply({L1: claim(L1, RED, "t1")}, (), False)) == {L1}
    assert lights.take() == []
    lights.add(L1, state="on")  # an ordinary change: nothing to do
    await hass.async_block_till_done()
    assert lights.take() == []


async def test_two_looks_alternate(hass, lights, driver, freezer) -> None:
    lights.add(L1)
    both = LookSet((RED.looks[0], GREEN.looks[0]), period=3)
    await driver.async_apply({L1: claim(L1, both)}, (), False)
    assert lights.take() == [on(L1, RED.looks[0])]
    for expected in (GREEN, RED):
        freezer.tick(timedelta(seconds=3))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert lights.take() == [on(L1, expected.looks[0])]
    await driver.async_apply({L1: claim(L1, GREEN)}, (L1,), False)
    lights.take()
    freezer.tick(timedelta(seconds=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert lights.take() == []  # one look: the timer stopped


async def test_press_feedback_flashes_the_current_look(hass, lights, driver) -> None:
    lights.add(L1)
    await driver.async_apply({L1: claim(L1, RED)}, (), False)
    lights.take()
    await driver.async_flash([L1])
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0]), ("turn_off", {"entity_id": L1}),
                             on(L1, RED.looks[0])]


# --- the Room Routines guard ------------------------------------------------------------------


def room_routines(hass: HomeAssistant, lights: list[str]) -> MockConfigEntry:
    """Room Routines before 0.18.0: its private options layout, ``rooms.<id>.lights``. The guard
    falls back to it until the minimum supported Room Routines is 0.18.0; if this layout changes
    before then, ``adapters/room_routines.py`` must follow."""
    entry = MockConfigEntry(domain="room_routines", state=ConfigEntryState.LOADED,
                            options={"rooms": {"a1b2c3d4": {"name": "Kitchen",
                                                            "lights": lights}}})
    entry.add_to_hass(hass)
    hass.config.components.add("room_routines")
    return entry


async def test_room_routines_contract(hass: HomeAssistant) -> None:
    assert room_routines_lights(hass) == frozenset()
    room_routines(hass, [L1, "light.kitchen"])
    assert room_routines_lights(hass) == {L1, "light.kitchen"}


async def test_the_guard_on_an_older_room_routines(hass, lights, driver) -> None:
    lights.add(L1)
    lights.add(L2)
    entry = room_routines(hass, [L1])
    lit = await driver.async_apply({L1: claim(L1, RED), L2: claim(L2, RED)}, (), False,
                                   claimed=(L1, L2))
    assert lights.take() == [on(L2, RED.looks[0])]
    assert set(lit) == {L2}
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue is not None and issue.translation_placeholders == {"lights": L1}
    await driver.async_flash([L1])
    assert lights.take() == []
    hass.config_entries.async_update_entry(entry, options={"rooms": {}})
    await driver.async_apply({L1: claim(L1, RED), L2: claim(L2, RED)}, lit, False,
                             claimed=(L1, L2))
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID) is None
    assert lights.take() == [on(L1, RED.looks[0])]


async def test_the_guard_reads_get_rooms(hass, lights, driver) -> None:
    """Room Routines 0.18.0: every room's lights, power circuits included, are never written,
    flashed or tried; the last known rooms hold while Room Routines reloads."""
    circuit = "light.kitchen_circuit"
    for target in (L1, L2, circuit):
        lights.add(target)
    fake = FakeRoomRoutines(hass, {"kitchen": room("Kitchen", [L1, circuit], power=[circuit])})
    await hass.async_block_till_done()  # Room Routines loaded: its rooms are read
    decision = {t: claim(t, RED) for t in (L1, L2, circuit)}
    lit = await driver.async_apply(decision, (), False, claimed=tuple(decision))
    assert lights.take() == [on(L2, RED.looks[0])]
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_placeholders == {"lights": f"{L1}, {circuit}"}
    await driver.async_flash([L1, circuit])
    driver.house_lights = lambda: {L1: LightSettings(attention="flash")}
    assert await driver.async_try(L1) is False
    assert lights.take() == []
    fake.unload()  # reloading: get_rooms answers nothing, the guard keeps the last rooms
    await hass.async_block_till_done()
    await driver.async_apply(decision, lit, False, claimed=tuple(decision))
    assert lights.take() == []
    fake.load({"kitchen": room("Kitchen", [circuit], power=[circuit])})  # L1 left the room
    await hass.async_block_till_done()
    await driver.async_apply(decision, lit, False, claimed=tuple(decision))
    assert lights.take() == [on(L1, RED.looks[0])]
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_ID)
    assert issue.translation_placeholders == {"lights": circuit}


# --- in the runtime ---------------------------------------------------------------------------


@pytest.fixture
def real_driver(monkeypatch):
    monkeypatch.setattr(runtime_module, "default_catalogue",
                        lambda: Catalogue([*discover_kinds(), *TEST_KINDS]))


FLASHY = {"color": [255, 0, 0], "brightness": 100, "effect": None, "flash": True}


@pytest.mark.usefixtures("real_driver")
async def test_flash_once_and_not_after_a_restart(hass: HomeAssistant, hass_storage,
                                                  lights) -> None:
    lights.add(L1)
    hass.states.async_set("input_boolean.a", "off")
    options = house(alert("a", block("in", "stub_input", when=cond("input_boolean.a")),
                          block("out", "light", lights=[L1])))
    options["alerts"][0]["looks"] = {"needs_you": FLASHY}
    stored(hass_storage, RuntimeState(alerts={"a": AlertRuntime(mode=Mode.LIVE)}))
    entry = await setup_entry(hass, options)
    lights.take()
    hass.states.async_set("input_boolean.a", "on")
    await hass.async_block_till_done()
    look = Look((255, 0, 0), 100, attention="flash")
    assert lights.take() == [("turn_off", {"entity_id": L1}), on(L1, look)]  # flashed once
    hass.states.async_set("input_boolean.a", "on", {"x": 1})
    await entry.runtime_data.async_evaluate()
    assert lights.take() == []

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, look)]  # sent again after the restart, no flash
    assert entry.runtime_data.state.lit_targets("light") == (L1,)

    hass.states.async_set("input_boolean.a", "off")
    await hass.async_block_till_done()
    assert lights.take() == [("turn_off", {"entity_id": L1})]
    assert entry.runtime_data.state.lit_targets("light") == ()


async def test_effects_match_ignoring_case_in_the_lights_spelling(hass, lights, driver,
                                                                  caplog) -> None:
    lights.add(L1, effects=["None", "pulse"])
    lights.add(L2, effects=["Rainbow"])
    await driver.async_apply({L1: claim(L1, PULSE), L2: claim(L2, PULSE)}, (), False)
    assert lights.take() == [on(L1, PULSE.looks[0], effect="pulse"), on(L2, PULSE.looks[0])]
    assert caplog.text.count("light.indicator_2 has no effect 'Pulse'") == 1
    other = LookSet.single(Look((0, 0, 255), 50, effect="Pulse"))
    await driver.async_apply({L1: claim(L1, PULSE), L2: claim(L2, other)}, (L1, L2), False)
    warnings = [r for r in caplog.records if r.levelname == "WARNING"
                and "has no effect" in r.getMessage()]
    assert len(warnings) == 1  # once per light


async def test_alternation_resumes_after_a_press_flash(hass, lights, driver, freezer) -> None:
    lights.add(L1, flash=True)
    both = LookSet((RED.looks[0], GREEN.looks[0]), period=3)
    await driver.async_apply({L1: claim(L1, both)}, (), False)
    lights.take()
    await driver.async_flash([L1])  # cancels the alternation timer
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0], flash="short")]
    freezer.tick(timedelta(seconds=2.5))  # the flash settles: the look again
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0])]
    for expected in (GREEN, RED):
        freezer.tick(timedelta(seconds=3))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        assert lights.take() == [on(L1, expected.looks[0])]


async def test_a_stopped_driver_sends_nothing_more(hass, lights, driver) -> None:
    lights.add(L1)
    await driver.async_apply({L1: claim(L1, RED)}, (), False)
    lights.take()
    hass.states.async_set(L1, "unavailable")
    await hass.async_block_till_done()
    await driver.async_stop()
    lights.add(L1)  # it comes back after the stop
    await hass.async_block_till_done()
    light = driver._lights[L1]
    await driver._async_resend(L1, light)
    await driver._async_reassert(L1, light)
    assert lights.take() == []


# --- GG-26b: brighten, alternation after a settle, press feedback per style, Try ---------------

BRIGHT = {"attention": "brighten", "brighten_pct": 100, "brighten_seconds": 4.0}


def tick(hass: HomeAssistant, freezer, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)


async def test_brighten_then_the_resting_look(hass, lights, driver, freezer) -> None:
    lights.add(L1, flash=True)  # a flash feature changes nothing for a brighten
    await driver.async_apply({L1: claim(L1, RED, "t1", **BRIGHT)}, (), False)
    assert lights.take() == [on(L1, Look((255, 0, 0), 100))]
    tick(hass, freezer, 3)
    await hass.async_block_till_done()
    assert lights.take() == []  # still bright
    tick(hass, freezer, 1.5)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0])]  # back to resting
    await driver.async_apply({L1: claim(L1, RED, "t1", **BRIGHT)}, (L1,), False)
    assert lights.take() == []  # same token: once


async def test_a_newer_token_mid_brighten(hass, lights, driver, freezer) -> None:
    lights.add(L1, flash=True)
    await driver.async_apply({L1: claim(L1, RED, "t1", **BRIGHT)}, (), False)
    lights.take()
    tick(hass, freezer, 2)
    await hass.async_block_till_done()
    await driver.async_apply({L1: claim(L1, GREEN, "t2", attention="flash")}, (L1,), False)
    assert lights.take() == [on(L1, GREEN.looks[0], flash="short")]
    tick(hass, freezer, 2.6)  # the flash settles; the brighten's return (at 4 s) never comes
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, GREEN.looks[0])]
    tick(hass, freezer, 10)
    await hass.async_block_till_done()
    assert lights.take() == []


async def test_none_sends_the_look_only(hass, lights, driver) -> None:
    lights.add(L1, flash=True)
    await driver.async_apply({L1: claim(L1, RED, "t1", attention="none")}, (), False)
    assert lights.take() == [on(L1, RED.looks[0])]


async def test_no_brighten_after_a_restart(hass, lights, driver, freezer) -> None:
    lights.add(L1)
    await driver.async_apply({L1: claim(L1, RED, "t1", **BRIGHT)}, (L1,), True)
    assert lights.take() == [on(L1, RED.looks[0])]
    tick(hass, freezer, 10)
    await hass.async_block_till_done()
    assert lights.take() == []
    await driver.async_apply({L1: claim(L1, RED, "t1", **BRIGHT)}, (L1,), False)
    assert lights.take() == []


async def test_two_looks_wait_for_a_brighten_longer_than_the_period(hass, lights, driver,
                                                                    freezer) -> None:
    lights.add(L1)
    both = LookSet((RED.looks[0], GREEN.looks[0]), period=3)
    await driver.async_apply({L1: claim(L1, both, "t1", attention="brighten",
                                        brighten_pct=100, brighten_seconds=7.0)}, (), False)
    assert lights.take() == [on(L1, Look((255, 0, 0), 100))]
    for _ in range(2):  # 6 s: no alternation while bright
        tick(hass, freezer, 3)
        await hass.async_block_till_done()
        assert lights.take() == []
    tick(hass, freezer, 1.5)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0])]  # resting, from the first look
    for expected in (GREEN, RED):
        tick(hass, freezer, 3)
        await hass.async_block_till_done()
        assert lights.take() == [on(L1, expected.looks[0])]


async def test_alternation_waits_for_a_flash_to_settle(hass, lights, driver, freezer) -> None:
    lights.add(L1, flash=True)
    both = LookSet((RED.looks[0], GREEN.looks[0]), period=1.5)
    await driver.async_apply({L1: claim(L1, both, "t1")}, (), False)
    assert lights.take() == [on(L1, RED.looks[0], flash="short")]
    tick(hass, freezer, 1.6)  # the period passes during the flash: nothing alternates yet
    await hass.async_block_till_done()
    assert lights.take() == []
    tick(hass, freezer, 1.0)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0])]  # settled: from the first look
    tick(hass, freezer, 1.5)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, GREEN.looks[0])]


def house_lights(driver: LightDriver, **lights_: LightSettings) -> None:
    by_id = {f"light.{name}": settings for name, settings in lights_.items()}
    driver.house_lights = lambda: by_id


async def test_press_feedback_brightens_a_brighten_light(hass, lights, driver, freezer) -> None:
    lights.add(L1)
    house_lights(driver, indicator_1=LightSettings(attention="brighten", brighten_seconds=2,
                                                   brighten_level=90))
    await driver.async_apply({L1: claim(L1, RED)}, (), False)
    lights.take()
    await driver.async_flash([L1])
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, Look((255, 0, 0), 90))]
    tick(hass, freezer, 2.1)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0])]


async def test_press_feedback_flashes_for_flash_and_none(hass, lights, driver, freezer) -> None:
    lights.add(L1, flash=True)
    lights.add(L2, flash=True)
    house_lights(driver, indicator_1=LightSettings(attention="flash"))  # L2: no entry, none
    await driver.async_apply({L1: claim(L1, RED), L2: claim(L2, GREEN)}, (), False)
    lights.take()
    await driver.async_flash([L1, L2])
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, RED.looks[0], flash="short"),
                             on(L2, GREEN.looks[0], flash="short")]


async def test_press_feedback_at_night_on_a_dark_light(hass, lights, driver, freezer) -> None:
    lights.add(L1)
    lights.add(L2, flash=True)
    house_lights(driver, indicator_1=LightSettings(attention="brighten", brighten_seconds=2),
                 indicator_2=LightSettings(resting_level=50))
    await driver.async_apply({L1: None, L2: None}, (), False)
    lights.take()
    await driver.async_flash([L1, L2], cap=10)
    await hass.async_block_till_done()
    dim = Look((255, 255, 255), 10)  # the dim white feedback look, capped by Night
    calls = lights.take()
    assert calls[0] == on(L1, Look((255, 255, 255), 20))  # brightened: at most twice the cap
    assert [c for c in calls if c[1]["entity_id"] == L2] == [on(L2, dim, flash="short")]
    tick(hass, freezer, 2.6)
    await hass.async_block_till_done()
    assert sorted(c[1]["entity_id"] for c in lights.take() if c[0] == "turn_off") == [L1, L2]


async def test_try_plays_the_lights_attention_once(hass, lights, driver, freezer) -> None:
    lights.add(L1)
    lights.add(L2)
    house_lights(driver, indicator_1=LightSettings(attention="brighten", brighten_seconds=3,
                                                   brighten_level=70))
    await driver.async_apply({L1: claim(L1, GREEN), L2: claim(L2, RED)}, (), False)
    lights.take()
    assert await driver.async_try(L1) is True
    assert lights.take() == [on(L1, Look((0, 255, 0), 70))]
    tick(hass, freezer, 3.1)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, GREEN.looks[0])]
    assert await driver.async_try(L2) is False  # attention none: nothing to play
    assert lights.take() == []


async def test_night_capped_brighten_through_the_runtime(hass: HomeAssistant, hass_storage,
                                                         lights, real_driver, freezer) -> None:
    lights.add(L1)
    hass.states.async_set("input_boolean.a", "off")
    options = house(alert("a", block("in", "stub_input", when=cond("input_boolean.a")),
                          block("out", "light", lights=[L1]),
                          block("night", "night", when=cond("input_boolean.night"), level=10)))
    options["alerts"][0]["looks"] = {"needs_you": {"color": [255, 0, 0], "brightness": 80,
                                                   "attention": "default"}}
    options["lights"] = {L1: {"attention": "brighten", "brighten_seconds": 5,
                              "brighten_level": 100}}
    hass.states.async_set("input_boolean.night", "on")
    stored(hass_storage, RuntimeState(alerts={"a": AlertRuntime(mode=Mode.LIVE)}))
    entry = await setup_entry(hass, options)
    lights.take()
    hass.states.async_set("input_boolean.a", "on")
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, Look((255, 0, 0), 20))]  # twice the night level
    tick(hass, freezer, 5.1)
    await hass.async_block_till_done()
    assert lights.take() == [on(L1, Look((255, 0, 0), 10))]  # resting, capped
    assert entry.runtime_data.house.light(L1).attention == "brighten"


# --- GG-27: the guard at start, on reload and on timer paths ---------------------------------


async def test_a_light_that_becomes_guarded_stops_its_timers(hass, lights, driver,
                                                             freezer) -> None:
    lights.add(L1, flash=True)
    lights.add(L2)
    fake = FakeRoomRoutines(hass, {"hall": room("Hall", ["light.other"])})
    await driver.room_routines.async_refresh()
    both = LookSet((RED.looks[0], GREEN.looks[0]), period=3)
    await driver.async_apply({L1: claim(L1, RED, "t1"), L2: claim(L2, both)}, (), False)
    lights.take()
    fake.load({"hall": room("Hall", [L1, L2])})  # both join a room mid-flash / mid-alternation
    await hass.async_block_till_done()
    await driver.async_apply({L1: claim(L1, RED, "t1"), L2: claim(L2, both)}, (L1, L2), False)
    for _ in range(4):
        tick(hass, freezer, 3.1)
        await hass.async_block_till_done()
    assert lights.take() == []  # no settle re-send, no alternation


async def test_the_first_apply_waits_for_room_routines_rooms(hass, lights) -> None:
    lights.add(L1)
    FakeRoomRoutines(hass, {"hall": room("Hall", [L1])})
    rr = RoomRoutines(hass)  # never refreshed yet
    d = LightDriver(hass)
    d.attach(rr)
    await d.async_apply({L1: claim(L1, RED)}, (), True)
    assert rr.answered and lights.take() == []
    await d.async_stop()
