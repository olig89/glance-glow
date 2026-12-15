"""GG-21: the Room Routines light output: one claim per light with the first look (resting level,
then the cap), None when showing nothing, the attention from the first look only, and the default
arbitration among alerts."""

from __future__ import annotations

from datetime import timedelta

from custom_components.glance_glow.core.blocks.light import Light
from custom_components.glance_glow.core.blocks.room_routines_light import RoomRoutinesLight
from custom_components.glance_glow.core.catalogue import Catalogue, default_catalogue
from custom_components.glance_glow.core.engine import Engine, EngineInput
from custom_components.glance_glow.core.model import (
    Alert,
    AlertState,
    House,
    LightSettings,
    Look,
    LookSet,
    TestOverride,
)

from .engine_stubs import ENGINE_KINDS
from .test_engine import FINISHED, RUNNING, T0, TZ, answer, block, events, live

ENGINE = Engine(Catalogue([*ENGINE_KINDS, Light, RoomRoutinesLight]))
SHELF, ISLAND = "light.kitchen_shelf", "light.kitchen_island"
ON = answer("in", "when", RUNNING, True)
OFF = answer("in", "when", RUNNING, False)
NIGHT = {**ON, **answer("night", "when", FINISHED, True)}
DAY = {**ON, **answer("night", "when", FINISHED, False)}


def one_alert(look: Look = Look((0, 0, 255), 80), targets=(SHELF, ISLAND), alert_id: str = "a",
              **house) -> House:
    return House(alerts=(alert(alert_id, look, targets),), **house)


def alert(alert_id: str, look: Look, targets=(SHELF,)) -> Alert:
    return Alert(alert_id, alert_id.upper(), looks={AlertState.RUNNING: look}, blocks=(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("rr", "room_routines_light", lights=list(targets)),
        block("night", "stub_night_cap", level=10, when=FINISHED)))


def run(house: House, conditions=ON, **kw):
    return ENGINE.evaluate(house, EngineInput(now=T0, tz=TZ, runtime=live(house),
                                              conditions=conditions, **kw))


def claims(house: House, conditions=ON, **kw):
    return {c.target: c for c in run(house, conditions, **kw).claims["room_routines"]}


def test_in_the_default_catalogue_and_listed() -> None:
    catalogue = default_catalogue()
    assert catalogue.get("room_routines_light") is RoomRoutinesLight
    assert catalogue.arbiter("room_routines") == RoomRoutinesLight.arbitrate
    listed = {k["kind"]: k for k in catalogue.listing()}
    assert listed["room_routines_light"]["output_kind"] == "room_routines"
    assert "Room Routines light" in listed["light"]["description"]


def test_one_claim_per_light_with_its_look() -> None:
    got = claims(one_alert(targets=(SHELF, ISLAND, SHELF)))
    assert list(got) == [SHELF, ISLAND]  # in order, without repeats
    for claim in got.values():
        assert claim.output_kind == "room_routines" and claim.alert_id == "a"
        assert claim.looks == LookSet.single(Look((0, 0, 255), 80))
        assert claim.attention == "none" and claim.flash_token is None


def test_showing_nothing_claims_none() -> None:
    got = claims(one_alert(), OFF)
    assert got[SHELF].looks is None and got[SHELF].flash_token is None


def test_resting_level_then_the_cap() -> None:
    house = one_alert(lights={SHELF: LightSettings(resting_level=50)})
    day = claims(house, DAY)
    assert day[SHELF].looks.looks[0].brightness == 40 and day[ISLAND].looks.looks[0].brightness == 80
    night = claims(house, NIGHT)
    assert night[SHELF].looks.looks[0].brightness == 10


def test_two_looks_hold_the_first() -> None:
    house = House(alerts=(Alert("bins", "Bins", blocks=(
        block("cal", "stub_cal_input", calendar="calendar.waste_collection", kinds=[
            {"pattern": "Paper", "look": {"color": [0, 0, 255], "brightness": 80}},
            {"pattern": "Bio", "look": {"color": [0, 255, 0], "brightness": 60,
                                        "attention": "flash"}}]),
        block("rr", "room_routines_light", lights=[SHELF]))),))
    result = ENGINE.evaluate(house, EngineInput(now=T0, tz=TZ, runtime=live(house),
                                                calendars=events("Paper", "Bio")))
    claim = result.decisions["room_routines"][SHELF]
    assert claim.looks == LookSet.single(Look((0, 0, 255), 80))
    # The attention comes from the first look only (the Light block would flash here).
    assert claim.attention == "none" and claim.flash_token is None


def test_the_attention_of_the_first_look_per_light() -> None:
    house = one_alert(Look((0, 0, 255), 60, attention="default"),
                      lights={SHELF: LightSettings(attention="flash"),
                              ISLAND: LightSettings(attention="brighten", brighten_level=90,
                                                    brighten_seconds=4)})
    day = claims(house, DAY)
    assert day[SHELF].attention == "flash" and day[SHELF].flash_token
    assert day[SHELF].brighten_pct is None
    assert (day[ISLAND].attention, day[ISLAND].brighten_pct, day[ISLAND].brighten_seconds) == \
        ("brighten", 90, 4.0)
    assert day[ISLAND].flash_token == day[SHELF].flash_token
    night = claims(house, NIGHT)
    assert night[ISLAND].brighten_pct == 20  # at most twice the cap
    flash = claims(one_alert(Look((0, 0, 255), 60, attention="flash")))
    assert flash[SHELF].attention == "flash" and flash[SHELF].flash_token


def test_the_token_names_the_occurrence() -> None:
    house = one_alert(Look((0, 0, 255), 60, attention="flash"))
    first = run(house)
    token = first.decisions["room_routines"][SHELF].flash_token
    later = ENGINE.evaluate(house, EngineInput(now=T0 + timedelta(minutes=10), tz=TZ,
                                               runtime=first.runtime, conditions=ON))
    assert later.decisions["room_routines"][SHELF].flash_token == token


def test_the_first_alert_wins_and_hands_over() -> None:
    house = House(alerts=(alert("first", Look((255, 0, 0), 80), (SHELF, ISLAND)),
                          alert("second", Look((0, 255, 0), 50), (SHELF,))))
    result = run(house)
    decision = result.decisions["room_routines"]
    assert decision[SHELF].alert_id == "first" and decision[ISLAND].alert_id == "first"
    # The first one shows nothing: the second takes the shelf; the island is in no hold.
    house = House(alerts=(
        Alert("first", "FIRST", blocks=(block("rr", "room_routines_light",
                                              lights=[SHELF, ISLAND]),)),
        alert("second", Look((0, 255, 0), 50), (SHELF,))))
    decision = run(house).decisions["room_routines"]
    assert decision[SHELF].alert_id == "second"
    assert ISLAND not in decision or decision[ISLAND] is None


def test_a_test_wins_its_lights() -> None:
    house = House(alerts=(alert("first", Look((255, 0, 0), 80)),
                          alert("second", Look((0, 255, 0), 50))))
    test = TestOverride(AlertState.HEADS_UP, T0 + timedelta(seconds=10), "t1",
                        LookSet.single(Look((255, 255, 0), 70)))
    decision = run(house, tests={"second": test}).decisions["room_routines"]
    assert decision[SHELF].alert_id == "second" and decision[SHELF].test
