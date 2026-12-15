"""GG-26a2: per-light settings (resting level, default attention, brighten), their resolution in
the Light block, the Night cap on brighten, and the migration of 0.1's per-block scale."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from custom_components.glance_glow.core.blocks.light import (
    Light,
    light_targets,
    migrate_scales,
    resolve_attention,
)
from custom_components.glance_glow.core.catalogue import Catalogue, parse_lights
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

ENGINE = Engine(Catalogue([*ENGINE_KINDS, Light]))
L1, L2, L3 = "light.indicator_1", "light.indicator_2", "light.indicator_3"
ON = answer("in", "when", RUNNING, True)
NIGHT = {**ON, **answer("night", "when", FINISHED, True)}
DAY = {**ON, **answer("night", "when", FINISHED, False)}


def one_alert(attention: str = "none", brightness: int = 60, targets=(L1,), **house) -> House:
    return House(alerts=(Alert("a", "A", looks={AlertState.RUNNING: Look(
        (0, 0, 255), brightness, attention=attention)}, blocks=(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("light", "light", lights=list(targets)),
        block("night", "stub_night_cap", level=10, when=FINISHED))),), **house)


def claims(house: House, conditions=ON, **kw):
    result = ENGINE.evaluate(house, EngineInput(now=T0, tz=TZ, runtime=live(house),
                                                conditions=conditions, **kw))
    return {c.target: c for c in result.claims["light"]}


# --- the settings themselves -------------------------------------------------------------------


def test_a_light_with_no_entry_is_resting_100_and_attention_none() -> None:
    house = House()
    assert house.light(L1) == LightSettings(100, "none", 3, 100)
    claim = claims(one_alert(attention="default"))[L1]
    assert claim.looks.looks[0].brightness == 60
    assert claim.attention == "none" and claim.flash_token is None


def test_light_settings_round_trip_and_tolerate_odd_values() -> None:
    settings = LightSettings(40, "brighten", 5, 80)
    assert LightSettings.from_dict(settings.to_dict()) == settings
    assert LightSettings.from_dict({"resting_level": 0, "attention": "sparkle",
                                    "brighten_seconds": 31, "brighten_level": True}) == \
        LightSettings()
    house = House(lights={L1: settings, "light.gone": LightSettings(20)})
    assert House.from_dict(house.to_dict()) == house  # an orphan entry is kept


def test_parse_lights_checks_format_and_ranges_only() -> None:
    lights, errors = parse_lights({L1: {"resting_level": 40, "attention": "flash"},
                                   "light.not_in_home_assistant": {}})
    assert errors == []
    assert lights == {L1: LightSettings(40, "flash"), "light.not_in_home_assistant":
                      LightSettings()}
    _, errors = parse_lights({
        L1: {"resting_level": 0, "attention": "default", "brighten_seconds": 31,
             "brighten_level": 2.5},
        "switch.kettle": {}, L2: "bright"})
    assert {e.path for e in errors} == {
        f"lights[{L1}].resting_level", f"lights[{L1}].attention",
        f"lights[{L1}].brighten_seconds", f"lights[{L1}].brighten_level",
        "lights[switch.kettle]", f"lights[{L2}]"}
    assert parse_lights([])[1][0].path == "lights"


def test_parse_house_keeps_lights() -> None:
    house, errors = Catalogue([*ENGINE_KINDS, Light]).parse_house(
        {"alerts": [], "lights": {L1: {"resting_level": 30}}})
    assert errors == [] and house.lights == {L1: LightSettings(30)}


# --- resolution in the Light block -------------------------------------------------------------


@pytest.mark.parametrize(("look", "light", "expected"), [
    ("none", "flash", "none"),  # the look's own wins
    ("flash", "brighten", "flash"),
    ("brighten", "none", "brighten"),
    ("default", "flash", "flash"),  # default = the light's own
    ("default", "brighten", "brighten"),
    ("default", "none", "none"),
])
def test_the_look_or_the_lights_default(look: str, light: str, expected: str) -> None:
    house = one_alert(attention=look, lights={L1: LightSettings(attention=light)})
    claim = claims(house)[L1]
    assert claim.attention == expected
    assert (claim.flash_token is not None) is (expected != "none")


def test_lights_with_different_defaults_get_their_own_claims() -> None:
    house = one_alert(attention="default", targets=(L1, L2, L3))
    house = replace(house, lights={L1: LightSettings(attention="flash"),
                                   L2: LightSettings(attention="brighten", brighten_seconds=5)})
    got = claims(house)
    assert (got[L1].attention, got[L2].attention, got[L3].attention) == ("flash", "brighten",
                                                                         "none")
    assert got[L1].flash_token == got[L2].flash_token is not None
    assert got[L3].flash_token is None
    assert (got[L2].brighten_pct, got[L2].brighten_seconds) == (100, 5.0)
    assert got[L1].brighten_pct is None


def test_the_first_look_with_an_attention_decides_a_set() -> None:
    light = LightSettings(attention="brighten")
    assert resolve_attention(LookSet((Look((1, 1, 1)), Look((2, 2, 2), attention="flash"))),
                             light) == "flash"  # as 0.1: any flashing look flashed
    assert resolve_attention(LookSet((Look((1, 1, 1), attention="default"),
                                      Look((2, 2, 2), attention="flash"))), light) == "brighten"
    assert resolve_attention(LookSet((Look((1, 1, 1)), Look((2, 2, 2)))), light) == "none"


def test_resting_level_scales_then_the_cap_applies() -> None:
    house = one_alert(brightness=80, lights={L1: LightSettings(resting_level=50)})
    assert claims(house, DAY)[L1].looks.looks[0].brightness == 40
    assert claims(house, NIGHT)[L1].looks.looks[0].brightness == 10


def test_brighten_level_and_the_night_cap() -> None:
    house = one_alert(attention="brighten", brightness=60,
                      lights={L1: LightSettings(brighten_level=90, brighten_seconds=4)})
    day = claims(house, DAY)[L1]
    assert (day.looks.looks[0].brightness, day.brighten_pct, day.brighten_seconds) == \
        (60, 90, 4.0)
    night = claims(house, NIGHT)[L1]  # cap 10: at most twice the cap
    assert (night.looks.looks[0].brightness, night.brighten_pct) == (10, 20)
    # Never below the resting brightness.
    low = one_alert(attention="brighten", brightness=60,
                    lights={L1: LightSettings(brighten_level=30)})
    assert claims(low, DAY)[L1].brighten_pct == 60
    assert LightSettings(brighten_level=100).brighten_pct(resting=5, cap=60) == 100


def test_a_test_plays_the_attention_once_per_test() -> None:
    house = one_alert(lights={L1: LightSettings(attention="brighten")})
    test = TestOverride(AlertState.HEADS_UP, T0 + timedelta(seconds=10), "t1",
                        LookSet.single(Look((255, 255, 0), 70, attention="default")))
    result = ENGINE.evaluate(house, EngineInput(now=T0, tz=TZ, runtime=live(house),
                                                conditions=ON, tests={"a": test}))
    claim = result.decisions["light"][L1]
    assert claim.test and claim.attention == "brighten" and claim.flash_token == "|test:t1|heads_up|"


# --- 0.1's per-block scale ---------------------------------------------------------------------


def scaled(alert_id: str, *blocks_) -> Alert:
    return Alert(alert_id, alert_id.title(), blocks=tuple(blocks_))


def test_scale_migration_order_and_conflict_warning() -> None:
    house = House(alerts=(
        scaled("first", block("a", "light", lights=[L1], scale=100),
               block("b", "light", lights=[L2, L1], scale=40)),
        scaled("second", block("c", "light", lights=[L1, L3], scale=70),
               block("d", "light", lights=[L3], scale=20)),
        scaled("third", block("e", "light", lights=["light.untouched"]),
               block("f", "stub_input", lights=["light.other_kind"], scale=10)),
    ), lights={"light.kept": LightSettings(30)})
    migrated, warnings = migrate_scales(house)
    assert migrated.lights == {
        "light.kept": LightSettings(30),
        L2: LightSettings(40),
        L1: LightSettings(40),  # block a says 100: the first other than 100 is b's
        L3: LightSettings(70),  # c comes before d
    }
    assert len(warnings) == 2
    assert warnings[0].startswith(f"{L1} had different brightness scales")
    assert "First: 100 %" in warnings[0] and "Second: 70 %" in warnings[0]
    assert warnings[1].startswith(L3)
    # The stored scales stay (a downgrade keeps them); a second run changes nothing.
    assert migrated.alerts == house.alerts
    assert migrate_scales(migrated) == (migrated, [])


def test_scale_migration_leaves_lights_with_an_entry() -> None:
    house = House(alerts=(scaled("a", block("a", "light", lights=[L1, L2], scale=50)),),
                  lights={L1: LightSettings(90)})
    migrated, warnings = migrate_scales(house)
    assert migrated.lights == {L1: LightSettings(90), L2: LightSettings(50)}
    assert warnings == []
    assert migrate_scales(House(alerts=(scaled("a", block("a", "light", lights=[L1])),))) == \
        (House(alerts=(scaled("a", block("a", "light", lights=[L1])),)), [])


def test_a_migrated_house_shows_what_0_1_showed() -> None:
    """Calendar two-look set at scale 50 (0.1: 80 → 40, 60 → 30): the same after migration."""
    house = House(alerts=(Alert("bins", "Bins", blocks=(
        block("cal", "stub_cal_input", calendar="calendar.waste_collection", kinds=[
            {"pattern": "Paper", "look": {"color": [0, 0, 255], "brightness": 80}},
            {"pattern": "Bio", "look": {"color": [0, 255, 0], "brightness": 60}}]),
        block("light", "light", lights=[L1], scale=50))),))
    migrated, _ = migrate_scales(house)
    assert migrated.lights == {L1: LightSettings(50)}
    for h in (house, migrated):
        result = ENGINE.evaluate(h, EngineInput(now=T0, tz=TZ, runtime=live(h),
                                                calendars=events("Paper", "Bio")))
        assert [lk.brightness for lk in result.decisions["light"][L1].looks.looks] == [40, 30]


def test_a_downgrade_round_trip() -> None:
    """0.2 stores lights, the old scale and flash; 0.1 reads what it knows. If 0.1 then saves
    the house (dropping ``lights``), 0.2 rebuilds the resting levels from the kept scales."""
    house = House(alerts=(Alert("a", "A", looks={AlertState.NEEDS_YOU: Look(
        (255, 0, 0), attention="flash")}, blocks=(
        block("light", "light", lights=[L1], scale=40),)),))
    migrated, _ = migrate_scales(house)
    stored = migrated.to_dict()
    assert stored["lights"] == {L1: LightSettings(40).to_dict()}
    assert stored["alerts"][0]["blocks"][0]["settings"]["scale"] == 40
    assert stored["alerts"][0]["looks"]["needs_you"]["flash"] is True
    saved_by_0_1 = {k: v for k, v in stored.items() if k != "lights"}
    again, _ = migrate_scales(House.from_dict(saved_by_0_1))
    assert again == migrated
    assert light_targets(again) == [L1]
