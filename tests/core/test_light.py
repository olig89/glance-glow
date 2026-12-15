"""GG-06: the Light output and light arbitration, through the engine."""

from __future__ import annotations

from datetime import datetime, timedelta

from custom_components.glance_glow.core.blocks.light import Light
from custom_components.glance_glow.core.catalogue import Catalogue, default_catalogue
from custom_components.glance_glow.core.engine import Engine, EngineInput
from custom_components.glance_glow.core.model import (
    Alert,
    AlertState,
    House,
    Look,
    LookSet,
    Mode,
    TestOverride,
)
from custom_components.glance_glow.core.state import RuntimeState

from .engine_stubs import ENGINE_KINDS
from .test_engine import FINISHED, RUNNING, T0, TZ, answer, block, events, live

ENGINE = Engine(Catalogue([*ENGINE_KINDS, Light]))
L1, L2 = "light.indicator_1", "light.indicator_2"


def run(house: House, runtime: RuntimeState | None = None, now: datetime = T0, **kw):
    return ENGINE.evaluate(house, EngineInput(now=now, tz=TZ, runtime=runtime or live(house), **kw))


def two_alerts() -> House:
    """Two alerts on one light; the first also has its own second light."""
    return House(alerts=(
        Alert("first", "First", looks={AlertState.RUNNING: Look((0, 0, 255), 40, attention="flash")},
              blocks=(block("in1", "stub_input", when=RUNNING, state="running"),
                      block("l1", "light", lights=[L1, L2]))),
        Alert("second", "Second", blocks=(block("in2", "stub_input", when=FINISHED),
                                          block("l2", "light", lights=[L1]))),
    ))


BOTH = {**answer("in1", "when", RUNNING, True), **answer("in2", "when", FINISHED, True)}
ONLY_SECOND = {**answer("in1", "when", RUNNING, False), **answer("in2", "when", FINISHED, True)}


def test_light_is_in_the_default_catalogue() -> None:
    assert default_catalogue().get("light") is Light
    assert default_catalogue().arbiter("light") == Light.arbitrate


def test_the_first_alert_in_the_list_wins_and_releases_to_the_next() -> None:
    house = two_alerts()
    result = run(house, conditions=BOTH)
    decision = result.decisions["light"]
    assert decision[L1].alert_id == "first" and decision[L2].alert_id == "first"
    assert decision[L1].looks.looks == (Look((0, 0, 255), 40, attention="flash"),)
    released = run(house, result.runtime.with_lit("light", [L1, L2]), conditions=ONLY_SECOND)
    decision = released.decisions["light"]
    assert decision[L1].alert_id == "second"
    assert decision[L1].looks.looks[0].color == (255, 0, 0)  # the default needs_you look
    assert decision[L2] is None  # the first alert shows nothing now: its own light goes off


def test_log_only_never_takes_a_light_from_a_live_alert() -> None:
    house = two_alerts()
    runtime = live(house).with_mode("first", Mode.LOG_ONLY)
    result = run(house, runtime, conditions=BOTH)
    assert result.alerts["first"].shown.state is AlertState.RUNNING
    assert result.decisions["light"][L1].alert_id == "second"
    assert L2 not in result.decisions["light"]  # only a log-only alert claims it: left alone
    assert {(c.alert_id, c.live) for c in result.claims["light"]} == {
        ("first", False), ("second", True)}


def test_a_two_look_set_is_scaled_then_capped() -> None:
    house = House(
        alerts=(Alert("bins", "Bins", blocks=(
            block("cal", "stub_cal_input", calendar="calendar.waste_collection", kinds=[
                {"pattern": "Paper", "look": {"color": [0, 0, 255], "brightness": 80}},
                {"pattern": "Bio", "look": {"color": [0, 255, 0], "brightness": 60}}]),
            block("light", "light", lights=[L1], scale=50),
            block("night", "stub_night_cap", level=35, when=FINISHED),
        )),))
    day = run(house, calendars=events("Paper", "Bio"),
              conditions=answer("night", "when", FINISHED, False))
    claim = day.decisions["light"][L1]
    assert [lk.brightness for lk in claim.looks.looks] == [40, 30]
    assert [lk.color for lk in claim.looks.looks] == [(0, 0, 255), (0, 255, 0)]
    assert claim.looks.period == 3
    night = run(house, day.runtime, calendars=events("Paper", "Bio"),
                conditions=answer("night", "when", FINISHED, True))
    assert [lk.brightness for lk in night.decisions["light"][L1].looks.looks] == [35, 30]


def test_flash_token_once_per_occurrence() -> None:
    house = two_alerts()
    first = run(house, conditions=BOTH)
    token = first.decisions["light"][L1].flash_token
    assert token and "running" in token
    later = run(house, first.runtime, T0 + timedelta(minutes=10), conditions=BOTH)
    assert later.decisions["light"][L1].flash_token == token  # same occurrence: no new flash
    # The second alert's look doesn't flash: no token at all.
    second = run(house, first.runtime, conditions=ONLY_SECOND)
    assert second.decisions["light"][L1].flash_token is None
    # A new occurrence of the first alert's state: a new token.
    again = run(house, second.runtime, T0 + timedelta(minutes=20), conditions=BOTH)
    assert again.decisions["light"][L1].flash_token not in (None, token)
    # A restart keeps the occurrence (and its since): the same token, which the driver primes.
    restored = RuntimeState.from_dict(again.runtime.to_dict())
    after = run(house, restored, T0 + timedelta(hours=1), conditions=BOTH, restart=True)
    assert after.decisions["light"][L1].flash_token == again.decisions["light"][L1].flash_token


def test_a_hidden_alert_claims_its_lights_with_nothing() -> None:
    house = two_alerts()
    result = run(house, conditions=ONLY_SECOND)
    claims = {(c.alert_id, c.target): c for c in result.claims["light"]}
    assert claims[("first", L1)].looks is None and claims[("first", L2)].looks is None
    assert claims[("first", L1)].flash_token is None
    assert result.decisions["light"] == {L1: claims[("second", L1)], L2: None}


def test_a_test_overrides_a_live_alert_and_gives_the_light_back() -> None:
    house = two_alerts()
    test = TestOverride(AlertState.HEADS_UP, T0 + timedelta(seconds=10), "t1",
                        LookSet.single(Look((255, 255, 0), 70, attention="flash")))
    during = run(house, conditions=BOTH, tests={"second": test})
    claim = during.decisions["light"][L1]
    assert claim.test and claim.alert_id == "second"
    assert claim.looks.looks == (Look((255, 255, 0), 70, attention="flash"),)
    assert claim.flash_token == "|test:t1|heads_up|"
    assert during.decisions["light"][L2].alert_id == "first"  # not under test
    assert during.alerts["second"].next_run == T0 + timedelta(seconds=10)
    after = run(house, during.runtime, T0 + timedelta(seconds=10), conditions=BOTH,
                tests={"second": test})
    assert after.decisions["light"][L1].alert_id == "first" and not after.decisions["light"][L1].test


def test_a_test_in_log_only_and_off_still_shows() -> None:
    house = two_alerts()
    test = TestOverride(AlertState.NEEDS_YOU, T0 + timedelta(seconds=10), "t2")
    for mode in (Mode.LOG_ONLY, Mode.OFF):
        runtime = live(house).with_mode("first", Mode.OFF).with_mode("second", mode)
        result = run(house, runtime, conditions=BOTH, tests={"second": test})
        claim = result.decisions["light"][L1]
        assert claim.test and claim.looks.looks[0].color == (255, 0, 0), mode


def test_lights_keep_their_order_without_repeats() -> None:
    house = House(alerts=(Alert("a", "A", blocks=(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("light", "light", lights=[L2, L1, L2]))),))
    result = run(house, conditions=answer("in", "when", RUNNING, True))
    assert [c.target for c in result.claims["light"]] == [L2, L1]


def test_the_old_scale_is_kept_in_stored_settings_but_no_longer_edited() -> None:
    settings, errors = Light.parse_settings({"lights": [L1]})
    assert errors == [] and "scale" not in settings
    assert "scale" not in {f.name for f in Light.schema}
    # A stored 0.1 scale survives a save untouched (a downgrade keeps it).
    settings, errors = Light.parse_settings({"lights": [L1], "scale": 40})
    assert errors == [] and settings["scale"] == 40
    _, errors = Light.parse_settings({"lights": ["switch.kettle"]})
    assert {e.path for e in errors} == {"lights"}


def test_look_capabilities_lists_the_lights_effects() -> None:
    states = {
        L1: {"effect_list": ["None", "Pulse", "Rainbow"], "supported_features": 44},
        L2: {"effect_list": ["off", "Pulse", "Strobe"]},
        "light.indicator_3": {},
    }
    caps = Light.look_capabilities({"lights": [L1, L2, "light.indicator_3", "light.gone"]}, states)
    assert caps["effects"] == ["Pulse", "Rainbow", "Strobe"]
    assert caps["by_light"] == {L1: ["Pulse", "Rainbow"], L2: ["Pulse", "Strobe"],
                                "light.indicator_3": []}
    assert Light.look_capabilities({}, states) == {"effects": [], "by_light": {}}


def test_look_capabilities_list_an_effect_once_ignoring_case() -> None:
    states = {L1: {"effect_list": ["Pulse", "rainbow"]}, L2: {"effect_list": ["pulse", "Strobe"]}}
    caps = Light.look_capabilities({"lights": [L1, L2]}, states)
    assert caps["effects"] == ["Pulse", "rainbow", "Strobe"]
    assert caps["by_light"][L2] == ["pulse", "Strobe"]


def test_an_old_config_behaves_as_before() -> None:
    """0.1's stored looks (``flash`` only): flash false or missing gives no token; flash true
    gives the same token as before."""
    stored = {"alerts": [
        {"id": "quiet", "name": "Quiet", "button": None,
         "looks": {"running": {"color": [0, 0, 255], "brightness": 40, "effect": None,
                               "flash": False}},
         "blocks": [{"id": "in1", "kind": "stub_input", "settings": {
             "when": RUNNING, "state": "running"}},
             {"id": "l1", "kind": "light", "settings": {"lights": [L1], "scale": 100}}]},
        {"id": "loud", "name": "Loud", "button": None,
         "looks": {"needs_you": {"color": [255, 0, 0], "brightness": 100, "effect": None,
                                 "flash": True}},
         "blocks": [{"id": "in2", "kind": "stub_input", "settings": {"when": FINISHED}},
                    {"id": "l2", "kind": "light", "settings": {"lights": [L2]}}]},
        {"id": "plain", "name": "Plain", "button": None, "looks": {},
         "blocks": [{"id": "in3", "kind": "stub_input", "settings": {"when": FINISHED}},
                    {"id": "l3", "kind": "light", "settings": {"lights": ["light.three"]}}]},
    ]}
    house = House.from_dict(stored)
    result = run(house, conditions={**answer("in1", "when", RUNNING, True),
                                    **answer("in2", "when", FINISHED, True),
                                    **answer("in3", "when", FINISHED, True)})
    decision = result.decisions["light"]
    assert decision[L1].flash_token is None
    assert decision["light.three"].flash_token is None  # the default looks never flash
    assert decision[L2].flash_token == f"in2|{result.alerts['loud'].shown.key}|needs_you|" \
                                       f"{result.alerts['loud'].shown.since.isoformat()}"
