"""GG-02c: the interface fixes from the audit of GG-02a/b, one test (or more) per item."""

from __future__ import annotations

from datetime import UTC, date, time, timedelta

from custom_components.glance_glow.core.arbitration import first_live_claim_wins
from custom_components.glance_glow.core.blocks.base import CalendarNeed
from custom_components.glance_glow.core.engine import HOLD_CAP
from custom_components.glance_glow.core.model import (
    GESTURE_ACKNOWLEDGE,
    GESTURE_PRESS,
    Alert,
    AlertState,
    BlockConfig,
    Claim,
    House,
    Log,
    Look,
    LookSet,
    Mode,
    RunAction,
    TestOverride,
)
from custom_components.glance_glow.core.schema import parse_time, to_timedelta

from .test_engine import (
    BROKEN,
    DOOR,
    ENGINE,
    FINISHED,
    LIGHT_1,
    RUNNING,
    T0,
    TZ,
    answer,
    block,
    live,
    press,
    run,
    washer,
)

CATALOGUE = ENGINE.catalogue


def one_alert(*blocks: BlockConfig, alert_id: str = "a") -> House:
    return House(alerts=(Alert(alert_id, alert_id.title(), blocks=blocks),))


def lamp() -> House:
    return one_alert(block("in", "stub_input", when=RUNNING, state="running"),
                     block("light", "stub_light", **LIGHT_1))


ON = answer("in", "when", RUNNING, True)
OFF = answer("in", "when", RUNNING, False)


# 1. Test override ---------------------------------------------------------------------------------


def test_a_test_override_wins_in_any_mode_and_is_never_stored() -> None:
    house = lamp()
    test = TestOverride(AlertState.NEEDS_YOU, T0 + timedelta(seconds=10), "t1",
                        LookSet.single(Look((255, 0, 255), 70)))
    for mode in Mode:
        runtime = live(house).with_mode("a", mode)
        result = run(house, runtime, conditions=ON, tests={"a": test})
        winner = result.decisions["light"]["light.indicator_1"]
        assert winner.test and winner.live and winner.priority == -1, mode
        assert winner.looks.looks == (Look((255, 0, 255), 70),)
        assert result.alerts["a"].next_run == T0 + timedelta(seconds=10)
        assert result.runtime == run(house, runtime, conditions=ON).runtime  # nothing stored
        if mode is Mode.LIVE:
            assert result.alerts["a"].shown.state is AlertState.RUNNING  # the real state goes on


def test_an_expired_test_is_ignored_and_off_tests_turn_the_light_off() -> None:
    house = lamp()
    expired = TestOverride(AlertState.NEEDS_YOU, T0, "t0")
    result = run(house, conditions=ON, tests={"a": expired})
    assert not result.decisions["light"]["light.indicator_1"].test
    off_test = TestOverride(AlertState.OFF, T0 + timedelta(seconds=10), "t2")
    result = run(house, conditions=ON, tests={"a": off_test})
    assert result.decisions["light"] == {"light.indicator_1": None}


# 2. lit: lights go dark when an alert leaves live or is deleted -----------------------------------------


def lit_after_first_run(house: House):
    first = run(house, conditions=ON)
    assert first.decisions["light"]["light.indicator_1"] is not None
    return first.runtime.with_lit("light", ["light.indicator_1"])  # what the driver writes back


def test_live_to_log_only_turns_the_lit_light_off() -> None:
    house = lamp()
    runtime = lit_after_first_run(house).with_mode("a", Mode.LOG_ONLY)
    assert run(house, runtime, conditions=ON).decisions["light"] == {"light.indicator_1": None}


def test_live_to_off_turns_the_lit_light_off() -> None:
    house = lamp()
    runtime = lit_after_first_run(house).with_mode("a", Mode.OFF)
    assert run(house, runtime, conditions=ON).decisions["light"] == {"light.indicator_1": None}


def test_a_deleted_alert_turns_its_lit_light_off() -> None:
    runtime = lit_after_first_run(lamp()).without_alert("a")
    other = one_alert(block("x", "stub_input", when=FINISHED), alert_id="b")
    result = run(other, runtime)
    assert result.decisions == {"light": {"light.indicator_1": None}}


def test_start_up_turns_off_only_lit_targets() -> None:
    house = House(alerts=(Alert("a", "A", blocks=(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("light", "stub_light", lights=["light.indicator_1", "light.indicator_2"]))),))
    runtime = live(house).with_lit("light", ["light.indicator_2"])
    result = run(house, runtime, conditions=OFF, restart=True)
    assert result.restart is True
    assert result.decisions["light"] == {"light.indicator_2": None}  # indicator_1 left alone
    later = run(house, result.runtime, conditions=OFF)
    assert later.decisions["light"] == {"light.indicator_1": None, "light.indicator_2": None}


def test_default_arbitration_rules() -> None:
    def claim(target, priority, looks=True, live_=True, test=False):
        return Claim("light", target, f"a{priority}", priority,
                     LookSet.single(Look((1, 1, 1))) if looks else None, live_, test=test)
    decision = first_live_claim_wins([
        claim("l1", 1), claim("l1", 0, looks=False), claim("l2", 0, live_=False),
        claim("l3", 2), claim("l3", -1, test=True), claim("l4", 0, looks=False),
    ], lit=["l5"])
    assert decision["l1"].priority == 1
    assert "l2" not in decision
    assert decision["l3"].test
    assert decision["l4"] is None and decision["l5"] is None


# 3. restart is exposed --------------------------------------------------------------------------------


def test_restart_is_on_the_result() -> None:
    assert run(lamp(), conditions=ON, restart=True).restart is True
    assert run(lamp(), conditions=ON).restart is False


# 4. off drops slices ---------------------------------------------------------------------------------------


def test_off_drops_slices_so_nothing_stale_fires_later() -> None:
    house = washer()
    off = {**answer("latch", "set", FINISHED, False), **answer("latch", "clear", DOOR, False)}
    on = {**answer("latch", "set", FINISHED, True), **answer("latch", "clear", DOOR, False)}
    first = run(house, conditions=off)
    assert first.runtime.alert("washer").blocks["latch"]["last_set"] is False
    turned_off = run(house, first.runtime.with_mode("washer", Mode.OFF), conditions=off)
    assert turned_off.runtime.alert("washer").blocks == {}
    # Finished while it was off; turned back on: no remembered "false", so nothing fires.
    back = run(house, turned_off.runtime.with_mode("washer", Mode.LIVE), conditions=on)
    assert back.alerts["washer"].shown.state is AlertState.OFF


# 5. ctx.shown for render and next_run -------------------------------------------------------------------


def test_next_run_sees_the_current_shown() -> None:
    house = one_alert(block("in", "stub_input", when=RUNNING, state="running"),
                      block("timer", "stub_shown_timer"))
    result = run(house, conditions=ON)
    assert result.alerts["a"].next_run == T0 + timedelta(minutes=5)
    assert run(house, conditions=OFF).alerts["a"].next_run is None


# 6. + 7. notes, effects, calendar status --------------------------------------------------------------


def test_notes_and_effects_from_inputs_and_calendar_status() -> None:
    house = one_alert(block("chat", "stub_chatty"))
    result = run(house, live(house).with_mode("a", Mode.LOG_ONLY),
                 calendar_status={"chat": "fetch failed; keeping the last good events"})
    assert result.alerts["a"].notes == (
        "stub_chatty (chat): no kind matched: Glass",
        "stub_chatty (chat): calendar: fetch failed; keeping the last good events")
    [action] = [e for e in result.effects if isinstance(e, RunAction)]
    assert action.block_id == "chat" and action.dry_run is True
    assert any(isinstance(e, Log) and "no kind matched" in e.message for e in result.effects)


def test_calendar_window_is_half_open_local_days() -> None:
    need = CalendarNeed("cal", "calendar.waste_collection", days_ahead=2)
    start, end = need.window(date(2026, 3, 28), TZ)  # spans the spring DST night
    assert start.hour == 0 and start.date() == date(2026, 3, 28)
    assert end.hour == 0 and end.date() == date(2026, 3, 31)
    assert end.astimezone(UTC) - start.astimezone(UTC) == timedelta(days=3, hours=-1)


# 8. the reason stays clean ----------------------------------------------------------------------------------


def test_block_errors_never_reach_the_reason() -> None:
    house = one_alert(block("broken", "stub_broken_input"),
                      block("in", "stub_input", when=RUNNING, state="running"))
    result = run(house, conditions=ON)
    assert result.alerts["a"].shown.reason == ""
    assert [e.block_id for e in result.alerts["a"].errors] == ["broken"]


# 10. gestures per alert ---------------------------------------------------------------------------------------


def test_alert_gestures_over_effective_blocks() -> None:
    house = House(alerts=(Alert("a", "A", blocks=(block("ack", "stub_acknowledge"),)),
                          Alert("b", "B", blocks=(block("in", "stub_input", when=RUNNING),))),
                  house_blocks=(block("act", "stub_run_action", action=[{"action": "script.x"}]),))
    # stub_run_action isn't a house kind, but effective_blocks doesn't police that (parse does)
    assert CATALOGUE.alert_gestures(house.alerts[0], house) == {
        GESTURE_PRESS, GESTURE_ACKNOWLEDGE, "long_press"}
    assert CATALOGUE.alert_gestures(house.alerts[1], house) == {GESTURE_PRESS, "long_press"}
    assert CATALOGUE.alert_gestures(house.alerts[1], House()) == frozenset()


# 11. invalid stored settings ---------------------------------------------------------------------------------


def test_invalid_stored_blocks_are_skipped_and_reported() -> None:
    house = one_alert(
        block("bad_in", "stub_input", when=RUNNING, state="boiling"),
        block("in", "stub_input", when=FINISHED, state="heads_up"),
        block("bad_night", "stub_night_cap", level=500),
        block("bad_light", "stub_light", lights="switch.not_a_light"),
        block("light", "stub_light", lights=["light.indicator_2"]),
    )
    conditions = {**answer("bad_in", "when", RUNNING, True), **answer("in", "when", FINISHED, True)}
    result = run(house, conditions=conditions)
    alert = result.alerts["a"]
    assert alert.shown.state is AlertState.HEADS_UP  # the invalid input was skipped
    assert alert.shown.brightness_cap is None  # the invalid modifier passed the value through
    assert list(result.decisions["light"]) == ["light.indicator_2"]
    assert {(e.block_id, e.stage) for e in alert.errors} == {
        ("bad_in", "settings"), ("bad_night", "settings"), ("bad_light", "settings")}
    assert "level" in next(e.message for e in alert.errors if e.block_id == "bad_night")
    assert all(n.block_id != "bad_in" for n in ENGINE.needs(house).conditions)


# 12. helpers ------------------------------------------------------------------------------------------------


def test_time_and_duration_helpers() -> None:
    assert parse_time("19:05:30") == time(19, 5, 30)
    assert parse_time("7:00") == time(7, 0)
    assert to_timedelta({"hours": 1, "minutes": 30, "seconds": 0}) == timedelta(minutes=90)
    assert to_timedelta({"days": 1, "hours": 0, "minutes": 0, "seconds": 5}) == timedelta(days=1, seconds=5)
    assert to_timedelta(45) == timedelta(seconds=45)


def test_parse_house() -> None:
    catalogue = CATALOGUE
    data = {
        "alerts": [
            {"id": "bins_1", "name": "Bins", "blocks": [{"id": "in", "kind": "stub_input", "settings": {}}]},
            {"id": "bins_1", "name": "Again"},
            {"id": "new_1", "name": "New"},
        ],
        "house_blocks": [{"id": "night", "kind": "stub_night_cap", "settings": {"level": 5}}],
        "default_snooze_minutes": 0,
    }
    house, errors = catalogue.parse_house(data, known_ids={"bins_1"})
    assert sorted(e.path for e in errors) == [
        "alerts[0].blocks[0].when", "alerts[1].id", "alerts[2].id", "default_snooze_minutes"]
    assert house.default_snooze_minutes == 60
    assert [b.settings["level"] for b in house.house_blocks] == [5]
    good, errors = catalogue.parse_house({"alerts": [], "default_snooze_minutes": 30})
    assert errors == [] and good.default_snooze_minutes == 30


def test_iter_condition_paths_for_mapping_ha_errors() -> None:
    alert = Alert("a", "A", blocks=(
        block("future", "from_a_newer_version", when=DOOR),
        block("in", "stub_input", when=RUNNING),
        block("latch", "stub_latch", set=FINISHED, clear=DOOR),
    ))
    assert [p for p, _ in CATALOGUE.iter_condition_paths(alert)] == [
        "blocks[1].when", "blocks[2].set", "blocks[2].clear"]


# 13. semantics ------------------------------------------------------------------------------------------------


def test_changed_compares_the_whole_shown() -> None:
    house = one_alert(block("in", "stub_input", when=RUNNING, state="running"),
                      block("night", "stub_night_cap", when=DOOR))
    base = {**ON, **answer("night", "when", DOOR, False)}
    first = run(house, conditions=base)
    capped = run(house, first.runtime, conditions={**ON, **answer("night", "when", DOOR, True)})
    assert capped.alerts["a"].shown.state is AlertState.RUNNING
    assert capped.alerts["a"].changed is True  # only the cap changed


def test_a_press_in_log_only_changes_nothing() -> None:
    house = washer()
    off = {**answer("latch", "set", FINISHED, False), **answer("latch", "clear", DOOR, False)}
    on = {**answer("latch", "set", FINISHED, True), **answer("latch", "clear", DOOR, False)}
    runtime = live(house).with_mode("washer", Mode.LOG_ONLY)
    shown = run(house, run(house, runtime, conditions=off).runtime, conditions=on)
    assert shown.alerts["washer"].shown.state is AlertState.NEEDS_YOU
    pressed = run(house, shown.runtime, conditions=on, press=press("washer"))
    assert pressed.press_handled is True
    assert pressed.alerts["washer"].shown.state is AlertState.NEEDS_YOU  # not acknowledged
    assert pressed.runtime.alert("washer").blocks == shown.runtime.alert("washer").blocks
    assert any(isinstance(e, Log) and e.dry_run and "would be handled" in e.message
               for e in pressed.effects)


def test_a_hold_is_age_capped() -> None:
    house = one_alert(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("in2", "stub_input", when=FINISHED, state="needs_you"),
        block("boom", "stub_explode", when=BROKEN),
    )
    ok = {**ON, **answer("in2", "when", FINISHED, False), **answer("boom", "when", BROKEN, False)}
    failing = {**ON, **answer("in2", "when", FINISHED, True), **answer("boom", "when", BROKEN, True)}
    first = run(house, conditions=ok)
    held = run(house, first.runtime, T0 + timedelta(minutes=1), conditions=failing)
    assert held.alerts["a"].held and held.alerts["a"].shown.state is AlertState.RUNNING
    assert held.alerts["a"].next_run == T0 + timedelta(minutes=1) + HOLD_CAP
    still = run(house, held.runtime, T0 + timedelta(minutes=30), conditions=failing)
    assert still.alerts["a"].held
    expired = run(house, still.runtime, T0 + timedelta(minutes=1) + HOLD_CAP, conditions=failing)
    result = expired.alerts["a"]
    assert not result.held
    assert result.shown.state is AlertState.NEEDS_YOU  # evaluated as if the modifier were absent
    assert [e.block_id for e in result.errors] == ["boom"]  # the error is kept
    recovered = run(house, expired.runtime, T0 + timedelta(hours=2), conditions=ok)
    assert recovered.runtime.alert("a").held_since is None

