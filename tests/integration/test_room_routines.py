"""GG-20: the Room Routines adapter, against a fake Room Routines 0.18.0 that follows its own
``services.yaml`` and README (``fake_room_routines.py``). The contract tests pin the three actions'
data, the ``get_rooms`` answer, refusals and the flash-on-replace rule; the rest pin the cache
(never cleared), availability, ending every hold on removal, and the runtime's wiring."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import HomeAssistant, SupportsResponse
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.glance_glow.adapters.room_routines import (
    Hold,
    Outcome,
    Room,
    RoomRoutines,
    RoomsAnswer,
    async_end_all_holds,
    source_for,
)
from custom_components.glance_glow.runtime import GlanceGlowRuntime

from .fake_room_routines import FakeRoomRoutines, room
from .helpers import RecordingDriver, alert, block, cond, house, setup_entry

ISLAND, SHELF, PENDANT, CIRCUIT, LOOSE = (
    "light.island", "light.shelf", "light.pendant", "switch.kitchen_circuit", "light.loose")
RED = {"rgb_color": [255, 0, 0], "brightness_pct": 80}
GREEN = {"rgb_color": [0, 255, 0], "brightness_pct": 50}
ROOMS = {"kitchen": room("Kitchen", [ISLAND, SHELF, CIRCUIT], power=[CIRCUIT]),
         "hall": room("Hall", [PENDANT], mode="off")}


@pytest.fixture
def fake(hass: HomeAssistant) -> FakeRoomRoutines:
    return FakeRoomRoutines(hass, ROOMS)


@pytest.fixture
async def rr(hass: HomeAssistant):
    adapter = RoomRoutines(hass)
    adapter.async_listen()
    yield adapter
    adapter.async_stop()


# --- the contract -----------------------------------------------------------------------------


async def test_get_rooms_answer(hass: HomeAssistant, fake, rr: RoomRoutines) -> None:
    assert rr.available
    assert not rr.answered and rr.holdable() == frozenset()
    assert await rr.async_refresh()
    assert rr.room_lights() == {ISLAND, SHELF, CIRCUIT, PENDANT}  # power circuits included
    assert rr.holdable() == {ISLAND, SHELF, PENDANT}  # not the circuit
    assert rr.rooms()["hall"] == Room("Hall", "hall", "off", (PENDANT,), (PENDANT,))
    assert rr.holds() == {}
    assert (await rr.async_start("other.washer", {ISLAND: RED}, name="Washer")).ok
    await rr.async_refresh()
    assert rr.holds() == {"other.washer": Hold("Washer", (ISLAND,), "2026-12-15T12:00:01+02:00",
                                                {"kitchen": (ISLAND,)})}


async def test_inform_start_data_and_response(hass: HomeAssistant, fake, rr) -> None:
    source = source_for("washer")
    assert source == "glance_glow.washer"
    result = await rr.async_start(source, {ISLAND: RED, PENDANT: GREEN}, name="Washer done",
                                  flash=True, effect="Pulse")
    assert result.outcome is Outcome.OK and result.ok
    assert result.rooms == {"kitchen": (ISLAND,), "hall": (PENDANT,)}
    # Passed Room Routines' own schema, as sent:
    assert fake.calls == [("inform_start", {
        "source": source, "name": "Washer done", "flash": True, "effect": "Pulse",
        "lights": {ISLAND: {"on": True, "rgb_color": (255, 0, 0), "brightness_pct": 80.0},
                   PENDANT: {"on": True, "rgb_color": (0, 255, 0), "brightness_pct": 50.0}}})]
    # Without the optional fields, none is sent (Room Routines' defaults: no flash, no effect).
    await rr.async_start(source, {ISLAND: RED})
    assert set(fake.calls[-1][1]) == {"source", "lights", "flash"}  # flash: its schema default
    assert fake.calls[-1][1]["flash"] is False and "effect" not in fake.calls[-1][1]
    assert fake.holds[source]["name"] == "Washer done"  # the name is kept


async def test_inform_end(hass: HomeAssistant, fake, rr) -> None:
    source = source_for("washer")
    await rr.async_start(source, {ISLAND: RED})
    assert (await rr.async_end(source)).ok
    assert fake.holds == {} and fake.calls[-1] == ("inform_end", {"source": source})
    assert (await rr.async_end(source)).ok  # an unknown source is not an error


async def test_refusals(hass: HomeAssistant, fake, rr) -> None:
    source = source_for("washer")
    await rr.async_start(source, {ISLAND: RED})
    loose = await rr.async_start(source, {ISLAND: GREEN, LOOSE: GREEN})
    assert loose.outcome is Outcome.REFUSED
    assert "light.loose is in no Room Routines room" in loose.reason
    circuit = await rr.async_start(source, {ISLAND: GREEN, CIRCUIT: GREEN})
    assert circuit.outcome is Outcome.REFUSED
    assert "only powers a room's lights" in circuit.reason
    # Nothing applied: the old hold stands (the driver sends again without the refused lights).
    assert fake.holds[source]["lights"] == {ISLAND: {"on": True, "rgb_color": (255, 0, 0),
                                                     "brightness_pct": 80.0}}
    assert fake.commands == [source]
    bad = await rr.async_start(source, {ISLAND: {"brightness_pct": 140}})
    assert bad.outcome is Outcome.REFUSED  # its schema


async def test_flash_on_replace(hass: HomeAssistant, fake, rr) -> None:
    """The rule Glance Glow relies on (Room Routines PR #12): a hold flashes when it starts and
    when a replace with ``flash`` changes its lights or looks; never otherwise."""
    s = source_for("washer")
    await rr.async_start(s, {ISLAND: RED}, flash=True)
    assert fake.flashes == [s] and fake.commands == [s]
    await rr.async_start(s, {ISLAND: RED}, flash=True)  # identical repeat: nothing at all
    assert fake.flashes == [s] and fake.commands == [s]
    await rr.async_start(s, {ISLAND: GREEN}, flash=True)  # a look changed
    assert fake.flashes == [s, s]
    await rr.async_start(s, {ISLAND: GREEN, SHELF: GREEN}, flash=True)  # a light added
    assert fake.flashes == [s, s, s]
    await rr.async_start(s, {ISLAND: GREEN, SHELF: GREEN}, flash=True, name="Renamed")
    await rr.async_start(s, {ISLAND: GREEN, SHELF: GREEN}, flash=True, effect="Pulse")
    assert fake.flashes == [s, s, s]  # a name or effect alone never flashes
    await rr.async_start(s, {ISLAND: RED})  # without flash: never
    assert fake.flashes == [s, s, s]
    await rr.async_start(s, {ISLAND: RED}, flash=True)  # the flash flag alone changed
    assert fake.flashes == [s, s, s]


# --- unavailable ------------------------------------------------------------------------------


async def test_not_set_up_is_unavailable_not_refused(hass: HomeAssistant, fake, rr) -> None:
    await rr.async_refresh()
    fake.set_up = False
    result = await rr.async_start(source_for("washer"), {ISLAND: RED})
    assert result.outcome is Outcome.UNAVAILABLE
    assert (await rr.async_end(source_for("washer"))).outcome is Outcome.UNAVAILABLE
    assert not await rr.async_refresh()  # {"rooms": {}, "holds": {}}: not an answer
    assert rr.holdable() == {ISLAND, SHELF, PENDANT}  # the last known one


async def test_no_room_routines(hass: HomeAssistant, rr) -> None:
    assert not rr.available
    assert (await rr.async_start(source_for("a"), {ISLAND: RED})).outcome is Outcome.UNAVAILABLE
    assert (await rr.async_end(source_for("a"))).outcome is Outcome.UNAVAILABLE
    assert not await rr.async_refresh()
    assert rr.room_lights() == frozenset() and rr.holdable() == frozenset() and rr.holds() == {}
    assert await async_end_all_holds(hass) == 0


def old_room_routines(hass: HomeAssistant, lights: list[str]) -> MockConfigEntry:
    """Room Routines before 0.18.0: its private options layout, ``rooms.<id>.lights``. The
    fallback reads it until the minimum supported Room Routines is 0.18.0."""
    entry = MockConfigEntry(domain="room_routines", state=ConfigEntryState.LOADED,
                            options={"rooms": {"a1b2c3d4": {"name": "Kitchen",
                                                            "lights": lights}}})
    entry.add_to_hass(hass)
    hass.config.components.add("room_routines")
    return entry


async def test_older_room_routines_falls_back_to_its_options(hass: HomeAssistant, rr) -> None:
    entry = old_room_routines(hass, [ISLAND, SHELF])
    assert not rr.available  # no inform_start: no holds
    assert rr.room_lights() == {ISLAND, SHELF}
    assert rr.holdable() == frozenset()
    # Reloading (not loaded for a moment): the last known set stays.
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    assert rr.room_lights() == {ISLAND, SHELF}
    entry.mock_state(hass, ConfigEntryState.LOADED)
    hass.config_entries.async_update_entry(entry, options={"rooms": {}})
    assert rr.room_lights() == frozenset()  # a loaded answer replaces it, even an empty one


async def test_get_rooms_replaces_the_fallback(hass: HomeAssistant, rr) -> None:
    old_room_routines(hass, [ISLAND])
    assert rr.room_lights() == {ISLAND}
    FakeRoomRoutines(hass, ROOMS)  # upgraded to 0.18.0
    await rr.async_refresh()
    assert rr.room_lights() == {ISLAND, SHELF, CIRCUIT, PENDANT}


# --- the cache --------------------------------------------------------------------------------


async def test_the_cache_follows_room_routines_and_is_never_cleared(
        hass: HomeAssistant, fake, rr) -> None:
    told = []
    rr.async_add_listener(lambda: told.append(rr.holdable()))
    await rr.async_refresh()
    fake.unload()  # a reload starts: the event fires, get_rooms answers nothing
    await hass.async_block_till_done()
    assert told == [{ISLAND, SHELF, PENDANT}]  # told, and the last known answer kept
    fake.load({"kitchen": room("Kitchen", [ISLAND])})  # set up again, with other rooms
    await hass.async_block_till_done()
    assert told[-1] == {ISLAND} and rr.room_lights() == {ISLAND}


async def test_a_failing_get_rooms_keeps_the_answer(hass: HomeAssistant, fake, rr) -> None:
    await rr.async_refresh()

    async def broken(call):
        raise RuntimeError("a bug in Room Routines")

    hass.services.async_register("room_routines", "get_rooms", broken,
                                 supports_response=SupportsResponse.ONLY)
    assert not await rr.async_refresh()
    assert rr.holdable() == {ISLAND, SHELF, PENDANT}


async def test_refreshed_when_room_routines_loads(hass: HomeAssistant, rr) -> None:
    told = []
    rr.async_add_listener(lambda: told.append(rr.answered))
    fake = FakeRoomRoutines(hass, ROOMS)  # its services register
    await hass.async_block_till_done()
    assert told and told[-1] is True  # one refresh for the services registered together
    assert len(told) == 1
    hass.bus.async_fire(EVENT_COMPONENT_LOADED, {"component": "room_routines"})
    hass.bus.async_fire(EVENT_COMPONENT_LOADED, {"component": "light"})
    await hass.async_block_till_done()
    assert len(told) == 2
    assert rr.holdable() == set(fake.rooms["kitchen"]["can_hold"]) | {PENDANT}


async def test_stopped_listens_no_more(hass: HomeAssistant, fake, rr) -> None:
    told = []
    rr.async_add_listener(lambda: told.append(1))
    rr.async_stop()
    fake.load()
    await hass.async_block_till_done()
    assert told == [] and not rr.answered


def test_an_answer_with_missing_keys() -> None:
    answer = RoomsAnswer.parse({"rooms": {"r1": {"lights": ["light.a"]},
                                          "r2": {"can_hold": "light.b", "mode": 3},
                                          "r3": "nonsense"},
                                "holds": {"x": {"lights": ["light.a"], "rooms": None},
                                          "y": None}})
    assert answer is not None
    assert answer.rooms == {"r1": Room("r1", None, None, ("light.a",), ()),
                            "r2": Room("r2", None, None, ("light.b",), ("light.b",))}
    assert answer.holds == {"x": Hold("x", ("light.a",), None, {})}
    assert RoomsAnswer.parse({"rooms": {}, "holds": {}}) is None  # Room Routines not set up
    assert RoomsAnswer.parse(None) is None and RoomsAnswer.parse({"holds": {}}) is None


# --- removal ----------------------------------------------------------------------------------


async def test_end_all_holds(hass: HomeAssistant, fake, rr, caplog) -> None:
    for source in (source_for("a"), source_for("b"), "other.washer"):
        await rr.async_start(source, {ISLAND: RED})
    assert await async_end_all_holds(hass) == 2
    assert list(fake.holds) == ["other.washer"]  # someone else's stays

    await rr.async_start(source_for("a"), {ISLAND: RED})
    fake.set_up = False
    with caplog.at_level(logging.WARNING):
        assert await async_end_all_holds(hass) == 0
    assert "Room Routines' page" in caplog.text
    assert source_for("a") in fake.holds


# --- in the runtime ---------------------------------------------------------------------------


@pytest.mark.usefixtures("stub_runtime")
async def test_the_runtime_reads_rooms_and_hands_them_to_the_drivers(
        hass: HomeAssistant, fake, freezer, monkeypatch) -> None:
    entry = await setup_entry(hass, house(alert("a", block("in", "stub_input",
                                                           when=cond("input_boolean.a")))))
    runtime: GlanceGlowRuntime = entry.runtime_data
    driver = RecordingDriver.instances[0]
    assert driver.room_routines is runtime.room_routines
    assert runtime.room_routines.answered  # read at the first evaluation
    assert runtime.room_routines.holdable() == {ISLAND, SHELF, PENDANT}
    evaluations = []
    evaluate = runtime.engine.evaluate
    monkeypatch.setattr(runtime.engine, "evaluate",
                        lambda *a, **k: evaluations.append(1) or evaluate(*a, **k))

    fake.load({"kitchen": room("Kitchen", [ISLAND])})  # the event: refreshed, then evaluated
    await hass.async_block_till_done()
    assert runtime.room_routines.holdable() == {ISLAND}
    assert len(evaluations) == 1

    fake.rooms = {"hall": room("Hall", [PENDANT])}  # changed without an event
    freezer.tick(timedelta(minutes=15, seconds=1))  # the backstop reads them again
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert runtime.room_routines.holdable() == {PENDANT}
    assert len(evaluations) == 2

    assert await hass.config_entries.async_unload(entry.entry_id)
    fake.load(ROOMS)  # no longer followed
    await hass.async_block_till_done()
    assert runtime.room_routines.holdable() == {PENDANT}
    assert len(evaluations) == 2


@pytest.mark.usefixtures("stub_runtime")
async def test_room_routines_set_up_after_glance_glow(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass, house(alert("a", block("in", "stub_input", when=cond("input_boolean.a")))))
    runtime: GlanceGlowRuntime = entry.runtime_data
    assert not runtime.room_routines.available and not runtime.room_routines.answered
    FakeRoomRoutines(hass, ROOMS)
    await hass.async_block_till_done()
    assert runtime.room_routines.available and runtime.room_routines.answered


# --- GG-27: the guard while Room Routines loads; the last known lights; removal -------------


async def test_the_guard_reads_options_while_room_routines_is_loading(hass: HomeAssistant,
                                                                      rr) -> None:
    entry = old_room_routines(hass, [ISLAND])
    for state in (ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.UNLOAD_IN_PROGRESS,
                  ConfigEntryState.SETUP_RETRY, ConfigEntryState.LOADED):
        entry.mock_state(hass, state)
        assert rr.room_lights() == {ISLAND}, state


async def test_the_last_known_lights_guard_the_next_start(hass: HomeAssistant, hass_storage,
                                                          freezer) -> None:
    fake = FakeRoomRoutines(hass, ROOMS)
    first = RoomRoutines(hass)
    await first.async_load()
    await first.async_refresh()
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert set(hass_storage["glance_glow.room_routines"]["data"]["room_lights"]) == {
        ISLAND, SHELF, CIRCUIT, PENDANT}
    # The next start: Room Routines' entry not loaded yet, get_rooms answers nothing.
    fake.set_up = False
    fake.entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    second = RoomRoutines(hass)
    await second.async_load()
    assert not await second.async_refresh()
    assert second.room_lights() == {ISLAND, SHELF, CIRCUIT, PENDANT}


async def test_removing_room_routines_forgets_its_rooms(hass: HomeAssistant, fake, rr) -> None:
    await rr.async_refresh()
    assert rr.answered
    await hass.config_entries.async_remove(fake.entry.entry_id)
    assert not rr.answered and rr.room_lights() == frozenset() and rr.holdable() == frozenset()


async def test_an_empty_answer_that_persists_drops_the_cache(hass: HomeAssistant, fake, rr,
                                                             freezer) -> None:
    told = []
    rr.async_add_listener(lambda: told.append(1))
    await rr.async_refresh()
    fake.unload()
    await hass.async_block_till_done()
    assert rr.answered  # a reload: kept for now
    freezer.tick(timedelta(seconds=301))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert not rr.answered and rr.holdable() == frozenset()
    assert rr.room_lights() == {ISLAND, SHELF, CIRCUIT, PENDANT}  # still guarded: last known
    assert len(told) == 2


async def test_a_short_timeout_for_the_page(hass: HomeAssistant, rr) -> None:
    import asyncio

    async def slow(call):
        await asyncio.sleep(5)
        return {"rooms": {}, "holds": {}}

    hass.services.async_register("room_routines", "get_rooms", slow,
                                 supports_response=SupportsResponse.ONLY)
    assert await rr.async_refresh(timeout=0.05) is False
