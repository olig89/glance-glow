"""The engine's contract, proved with stub blocks for the hard cases (GG-02b)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.glance_glow.core.catalogue import Catalogue
from custom_components.glance_glow.core.engine import Engine, EngineInput
from custom_components.glance_glow.core.model import (
    GESTURE_ACKNOWLEDGE,
    GESTURE_LONG_PRESS,
    GESTURE_PRESS,
    Alert,
    AlertState,
    BlockConfig,
    CalendarEvent,
    ConditionAnswer,
    House,
    Log,
    Look,
    Mode,
    Press,
    RunAction,
)
from custom_components.glance_glow.core.schema import condition_id
from custom_components.glance_glow.core.state import RuntimeState

from .engine_stubs import ENGINE_KINDS

TZ = ZoneInfo("Europe/Berlin")
T0 = datetime(2026, 12, 1, 18, 0, tzinfo=TZ)
ENGINE = Engine(Catalogue(ENGINE_KINDS))

DOOR = [{"condition": "state", "entity_id": "binary_sensor.washing_machine_door", "state": "on"}]
FINISHED = [{"condition": "state", "entity_id": "sensor.washing_machine_operation_state",
             "state": "finished"}]
RUNNING = [{"condition": "state", "entity_id": "sensor.dishwasher_operation_state", "state": "run"}]
BROKEN = [{"condition": "state", "entity_id": "input_boolean.broken", "state": "on"}]
LIGHT_1 = {"lights": ["light.indicator_1"]}


def block(block_id: str, kind: str, **settings) -> BlockConfig:
    return BlockConfig(block_id, kind, settings)


def answer(block_id: str, path: str, conditions, value: bool | None) -> dict[str, ConditionAnswer]:
    return {condition_id(block_id, path, conditions): ConditionAnswer(value)}


def run(house: House, runtime: RuntimeState | None = None, now: datetime = T0, *,
        conditions=None, calendars=None, press: Press | None = None, restart: bool = False):
    return ENGINE.evaluate(house, EngineInput(
        now=now, tz=TZ, runtime=runtime or live(house), conditions=conditions or {},
        calendars=calendars or {}, press=press, restart=restart))


def live(house: House) -> RuntimeState:
    runtime = RuntimeState()
    for alert in house.alerts:
        runtime = runtime.with_mode(alert.id, Mode.LIVE)
    return runtime


def press(alert_id: str, gesture: str = GESTURE_PRESS, at: datetime = T0) -> Press:
    return Press(alert_id, gesture, at)


# --- Acknowledge reaches inputs through consume ---------------------------------------------------


def washer() -> House:
    return House(alerts=(Alert("washer", "Washing machine", blocks=(
        block("latch", "stub_latch", set=FINISHED, clear=DOOR),
        block("ack", "stub_acknowledge"),
        block("light", "stub_light", **LIGHT_1),
    )),))


def test_acknowledge_clears_a_latch_through_consume() -> None:
    house = washer()
    off = {**answer("latch", "set", FINISHED, False), **answer("latch", "clear", DOOR, False)}
    on = {**answer("latch", "set", FINISHED, True), **answer("latch", "clear", DOOR, False)}
    first = run(house, conditions=off)
    assert first.alerts["washer"].shown.state is AlertState.OFF
    second = run(house, first.runtime, T0 + timedelta(minutes=1), conditions=on)
    shown = second.alerts["washer"].shown
    assert shown.state is AlertState.NEEDS_YOU and shown.source_block_id == "latch"
    assert second.decisions["light"]["light.indicator_1"].looks is not None

    pressed = run(house, second.runtime, T0 + timedelta(minutes=2), conditions=on,
                  press=press("washer"))
    assert pressed.press_handled is True
    assert pressed.alerts["washer"].shown.state is AlertState.OFF
    assert pressed.runtime.alert("washer").blocks["latch"]["latched"] is None
    assert pressed.decisions["light"] == {"light.indicator_1": None}
    # The finished state is still true but not newly so: the latch stays clear.
    later = run(house, pressed.runtime, T0 + timedelta(minutes=3), conditions=on)
    assert later.alerts["washer"].shown.state is AlertState.OFF


def bins() -> House:
    return House(alerts=(Alert("bins", "Bins", blocks=(
        block("cal", "stub_cal_input", calendar="calendar.waste_collection", kinds=[
            {"pattern": "Paper", "look": {"color": [0, 0, 255], "brightness": 80}},
            {"pattern": "Bio", "look": {"color": [0, 255, 0], "brightness": 60}},
        ]),
        block("ack", "stub_acknowledge"),
        block("light", "stub_light", **LIGHT_1),
    )),))


def events(*titles: str, day: date = T0.date()) -> dict[str, tuple[CalendarEvent, ...]]:
    return {"cal": tuple(CalendarEvent(t, day, day + timedelta(days=1), all_day=True) for t in titles)}


def test_acknowledge_clears_a_calendar_occurrence_and_a_restart_remembers() -> None:
    house = bins()
    shown = run(house, calendars=events("Paper"))
    assert shown.alerts["bins"].shown.state is AlertState.HEADS_UP
    acked = run(house, shown.runtime, calendars=events("Paper"), press=press("bins", GESTURE_ACKNOWLEDGE))
    assert acked.alerts["bins"].shown.state is AlertState.OFF
    assert acked.runtime.alert("bins").blocks["cal"]["acked"] == [f"{T0.date()}:Paper"]
    restored = RuntimeState.from_dict(acked.runtime.to_dict())
    after = run(house, restored, T0 + timedelta(minutes=5), calendars=events("Paper"), restart=True)
    assert after.alerts["bins"].shown.state is AlertState.OFF
    # A new occurrence (another kind joins) is a new key: it shows again.
    again = run(house, after.runtime, calendars=events("Paper", "Bio"))
    assert again.alerts["bins"].shown.state is AlertState.HEADS_UP


def test_dual_stage_block_has_one_instance_and_one_slice() -> None:
    """Acknowledge is a reaction and a modifier: what react stores, modify reads (same slice)."""
    house = House(alerts=(Alert("dish", "Dishwasher", blocks=(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("ack", "stub_acknowledge"),
    )),))
    on = answer("in", "when", RUNNING, True)
    first = run(house, conditions=on)
    assert first.alerts["dish"].shown.state is AlertState.RUNNING
    acked = run(house, first.runtime, conditions=on, press=press("dish"))
    assert acked.runtime.alert("dish").blocks["ack"] == {"acked": [["in", "k"]]}
    assert acked.alerts["dish"].shown.state is AlertState.OFF
    assert set(acked.runtime.alert("dish").blocks) == {"in", "ack"}


def test_acknowledging_the_winner_lets_the_other_input_show() -> None:
    house = House(alerts=(Alert("plants", "Plants", blocks=(
        block("due", "stub_input", when=RUNNING, state="heads_up"),
        block("overdue", "stub_input", when=FINISHED, state="needs_you"),
        block("ack", "stub_acknowledge"),
    )),))
    both = {**answer("due", "when", RUNNING, True), **answer("overdue", "when", FINISHED, True)}
    first = run(house, conditions=both)
    assert first.alerts["plants"].shown.source_block_id == "overdue"
    acked = run(house, first.runtime, conditions=both, press=press("plants"))
    shown = acked.alerts["plants"].shown
    assert shown.state is AlertState.HEADS_UP and shown.source_block_id == "due"


def test_equal_urgency_keeps_block_order() -> None:
    house = House(alerts=(Alert("a", "A", blocks=(
        block("first", "stub_input", when=RUNNING, state="running"),
        block("second", "stub_input", when=FINISHED, state="running"),
    )),))
    both = {**answer("first", "when", RUNNING, True), **answer("second", "when", FINISHED, True)}
    assert run(house, conditions=both).alerts["a"].shown.source_block_id == "first"


# --- house blocks, Night, look sets ---------------------------------------------------------------


def night_house() -> House:
    return House(
        alerts=(
            Alert("bins", "Bins", blocks=bins().alerts[0].blocks),
            Alert("dish", "Dishwasher", blocks=(
                block("in", "stub_input", when=RUNNING, state="running"),
                block("own_night", "stub_night_cap", never_dim=True),
                block("light2", "stub_light", lights=["light.indicator_2"]),
            )),
        ),
        house_blocks=(block("night", "stub_night_cap", level=10),),
    )


def test_house_night_with_an_alert_override_and_never_dim() -> None:
    result = run(night_house(), calendars=events("Paper"), conditions=answer("in", "when", RUNNING, True))
    bins_shown = result.alerts["bins"].shown
    dish_shown = result.alerts["dish"].shown
    assert bins_shown.brightness_cap == 10
    assert dish_shown.brightness_cap is None  # its own Night (never dim) replaced the house one
    assert "night" in result.runtime.alert("bins").blocks  # a house block's slice, per alert
    assert "night" not in result.runtime.alert("dish").blocks
    light_2 = result.decisions["light"]["light.indicator_2"]
    assert light_2.looks.looks[0].brightness == 40  # the default running look, undimmed


def test_a_two_look_set_is_capped_by_night() -> None:
    result = run(night_house(), calendars=events("Paper", "Bio"))
    claim = result.decisions["light"]["light.indicator_1"]
    assert [lk.color for lk in claim.looks.looks] == [(0, 0, 255), (0, 255, 0)]
    assert [lk.brightness for lk in claim.looks.looks] == [10, 10]
    assert claim.looks.period == 3


def test_runs_last_modifiers_come_after_the_others() -> None:
    house = House(alerts=(Alert("a", "A", blocks=(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("night", "stub_night_cap"),
        block("trace", "stub_trace"),
    )),))
    shown = run(house, conditions=answer("in", "when", RUNNING, True)).alerts["a"].shown
    assert shown.reason.endswith("+trace+night")


# --- failures --------------------------------------------------------------------------------------


def test_a_failing_modifier_holds_the_previous_shown() -> None:
    house = House(alerts=(Alert("a", "A", blocks=(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("in2", "stub_input", when=FINISHED, state="needs_you"),
        block("boom", "stub_explode", when=BROKEN),
        block("light", "stub_light", **LIGHT_1),
    )),))
    ok = {**answer("in", "when", RUNNING, True), **answer("in2", "when", FINISHED, False),
          **answer("boom", "when", BROKEN, False)}
    first = run(house, conditions=ok)
    assert first.alerts["a"].shown.state is AlertState.RUNNING
    assert first.runtime.alert("a").blocks["boom"] == {"calls": 1}

    # Another input now proposes needs_you, but the modifier fails: hold RUNNING, never show wrongly.
    failing = {**answer("in", "when", RUNNING, True), **answer("in2", "when", FINISHED, True),
               **answer("boom", "when", BROKEN, True)}
    held = run(house, first.runtime, T0 + timedelta(minutes=1), conditions=failing)
    result = held.alerts["a"]
    assert result.shown.state is AlertState.RUNNING and result.shown.visible
    assert result.shown.since == first.alerts["a"].shown.since
    assert "stub_explode (boom) failed in modifier: RuntimeError: boom" in result.shown.reason
    assert [e.block_id for e in result.errors] == ["boom"]
    assert held.decisions["light"]["light.indicator_1"].looks is not None
    assert held.runtime.alert("a").blocks["boom"] == {"calls": 1}  # slices not advanced
    assert any(isinstance(e, Log) and e.level == "error" for e in held.effects)


def test_failing_input_output_and_reaction() -> None:
    house = House(alerts=(Alert("a", "A", blocks=(
        block("broken_in", "stub_broken_input"),
        block("in", "stub_input", when=RUNNING, state="running"),
        block("broken_react", "stub_broken_reaction"),
        block("action", "stub_run_action", action=[{"action": "script.turn_on"}]),
        block("broken_out", "stub_broken_output"),
        block("light", "stub_light", **LIGHT_1),
    )),))
    result = run(house, conditions=answer("in", "when", RUNNING, True), press=press("a"))
    alert = result.alerts["a"]
    assert alert.shown.state is AlertState.RUNNING  # the failed input proposed nothing
    assert {e.block_id for e in alert.errors} == {"broken_in", "broken_react", "broken_out"}
    assert result.press_handled is True  # the next reaction handled it
    assert [e for e in result.effects if isinstance(e, RunAction)][0].block_id == "action"
    assert list(result.decisions["light"]) == ["light.indicator_1"]  # the good output still claims


def test_unknown_kinds_are_skipped_and_their_slices_kept() -> None:
    house = House(alerts=(Alert("a", "A", blocks=(
        block("future", "from_a_newer_version", x=1),
        block("in", "stub_input", when=RUNNING, state="running"),
    )),))
    runtime = live(house)
    runtime = runtime.with_alert("a", runtime.alert("a").__class__(
        mode=Mode.LIVE, blocks={"future": {"kept": True}, "removed_block": {"x": 1}}))
    result = run(house, runtime, conditions=answer("in", "when", RUNNING, True))
    assert result.alerts["a"].shown.state is AlertState.RUNNING
    assert result.runtime.alert("a").blocks["future"] == {"kept": True}
    assert "removed_block" not in result.runtime.alert("a").blocks


# --- presses ----------------------------------------------------------------------------------------


def dishwasher() -> House:
    return House(alerts=(Alert("dish", "Dishwasher", blocks=(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("plan", "stub_run_action", action=[{"action": "script.start_cheapest"}], states=["off"]),
        block("snooze_like", "stub_run_action", action=[{"action": "script.other"}],
              gesture=GESTURE_LONG_PRESS),
        block("light", "stub_light", **LIGHT_1),
    )),))


def test_a_press_decides_with_the_state_at_press_time() -> None:
    house = dishwasher()
    idle = run(house, conditions=answer("in", "when", RUNNING, False))
    # Pressed while idle (off); by now the programme has started: the press still means "plan".
    result = run(house, idle.runtime, conditions=answer("in", "when", RUNNING, True), press=press("dish"))
    assert result.press_handled is True
    [action] = [e for e in result.effects if isinstance(e, RunAction)]
    assert action.actions == ({"action": "script.start_cheapest"},) and not action.dry_run
    assert result.runtime.alert("dish").blocks["plan"] == {"runs": 1}
    assert result.alerts["dish"].shown.state is AlertState.RUNNING
    # Pressed while running: nothing reacts in that state.
    again = run(house, result.runtime, conditions=answer("in", "when", RUNNING, True), press=press("dish"))
    assert again.press_handled is False
    assert any(isinstance(e, Log) and "nothing to do" in e.message for e in again.effects)
    assert again.runtime.alert("dish").blocks["plan"] == {"runs": 1}


def test_a_press_for_an_unknown_alert() -> None:
    result = run(dishwasher(), press=press("nope"))
    assert result.press_handled is False
    assert any(isinstance(e, Log) and "nope" in e.message for e in result.effects)


# --- modes and arbitration ---------------------------------------------------------------------------


def two_alerts_one_light() -> House:
    return House(alerts=(
        Alert("first", "First", blocks=(block("in1", "stub_input", when=RUNNING, state="running"),
                                       block("l1", "stub_light", **LIGHT_1))),
        Alert("second", "Second", blocks=(block("in2", "stub_input", when=FINISHED),
                                         block("l2", "stub_light", **LIGHT_1),
                                         block("act", "stub_run_action", action=[{"action": "script.x"}],
                                               states=["needs_you"]))),
    ))


def test_first_alert_in_the_list_wins_a_shared_light_and_releases_it() -> None:
    house = two_alerts_one_light()
    both = {**answer("in1", "when", RUNNING, True), **answer("in2", "when", FINISHED, True)}
    result = run(house, conditions=both)
    assert result.decisions["light"]["light.indicator_1"].alert_id == "first"
    only_second = {**answer("in1", "when", RUNNING, False), **answer("in2", "when", FINISHED, True)}
    released = run(house, result.runtime, conditions=only_second)
    assert released.decisions["light"]["light.indicator_1"].alert_id == "second"


def test_log_only_never_takes_a_light_and_only_logs_effects() -> None:
    house = two_alerts_one_light()
    runtime = live(house).with_mode("first", Mode.LOG_ONLY)
    both = {**answer("in1", "when", RUNNING, True), **answer("in2", "when", FINISHED, True)}
    result = run(house, runtime, conditions=both)
    assert result.alerts["first"].shown.state is AlertState.RUNNING  # computed as usual
    assert result.decisions["light"]["light.indicator_1"].alert_id == "second"
    assert [c.live for c in result.claims["light"]] == [False, True]

    runtime = result.runtime.with_mode("second", Mode.LOG_ONLY)
    result = run(house, runtime, conditions=both, press=press("second"))
    [action] = [e for e in result.effects if isinstance(e, RunAction)]
    assert action.dry_run is True
    assert result.decisions["light"] == {}  # nobody live: the light is left alone


def test_off_shows_off_and_holds_nothing() -> None:
    house = two_alerts_one_light()
    runtime = live(house).with_mode("first", Mode.OFF)
    on = {**answer("in1", "when", RUNNING, True), **answer("in2", "when", FINISHED, False)}
    result = run(house, runtime, conditions=on, press=press("first"))
    assert result.alerts["first"].shown.state is AlertState.OFF
    assert result.alerts["first"].shown.reason == "Mode is off"
    assert result.press_handled is False
    assert result.decisions["light"] == {"light.indicator_1": None}  # the live second owns it, unlit
    assert result.alerts["first"].next_run is None


# --- since, restarts, needs, next runs ------------------------------------------------------------------


def test_the_same_occurrence_keeps_its_since_over_a_restart() -> None:
    house = washer()
    off = {**answer("latch", "set", FINISHED, False), **answer("latch", "clear", DOOR, False)}
    on = {**answer("latch", "set", FINISHED, True), **answer("latch", "clear", DOOR, False)}
    first = run(house, run(house, conditions=off).runtime, conditions=on)
    since = first.alerts["washer"].shown.since
    restored = RuntimeState.from_dict(first.runtime.to_dict())
    after = run(house, restored, T0 + timedelta(hours=1), conditions=on, restart=True)
    assert after.alerts["washer"].shown.since == since
    assert after.alerts["washer"].changed is False


def test_changed_flags_state_changes_only() -> None:
    house = dishwasher()
    first = run(house, conditions=answer("in", "when", RUNNING, True))
    assert first.alerts["dish"].changed is True
    same = run(house, first.runtime, T0 + timedelta(minutes=5), conditions=answer("in", "when", RUNNING, True))
    assert same.alerts["dish"].changed is False
    assert same.alerts["dish"].shown.since == first.alerts["dish"].shown.since


def test_off_keeps_its_since() -> None:
    house = dishwasher()
    first = run(house, conditions=answer("in", "when", RUNNING, False))
    later = run(house, first.runtime, T0 + timedelta(hours=2), conditions=answer("in", "when", RUNNING, False))
    assert later.alerts["dish"].shown.since == T0


def test_unknown_condition_answers_never_count() -> None:
    house = washer()
    off = {**answer("latch", "set", FINISHED, False), **answer("latch", "clear", DOOR, False)}
    first = run(house, conditions=off)
    unknown = run(house, first.runtime, conditions={})  # nothing evaluated yet
    assert unknown.alerts["washer"].shown.state is AlertState.OFF
    assert unknown.runtime.alert("washer").blocks["latch"]["last_set"] is False


def test_needs_and_next_run() -> None:
    house = House(
        alerts=(Alert("a", "A", blocks=(block("in", "stub_input", when=RUNNING),
                                        block("tick", "stub_ticker", minutes=7))),
                Alert("b", "B", blocks=(block("tick2", "stub_ticker", minutes=3),))),
        house_blocks=(block("night", "stub_night_cap", when=DOOR),),
    )
    needs = ENGINE.needs(house)
    assert sorted((n.block_id, n.path) for n in needs.conditions) == [
        ("in", "when"), ("night", "when"), ("night", "when")]
    result = run(house)
    assert result.alerts["a"].next_run == T0 + timedelta(minutes=7)
    assert result.next_run == T0 + timedelta(minutes=3)


@pytest.mark.parametrize("gesture", [GESTURE_PRESS, GESTURE_ACKNOWLEDGE])
def test_acknowledge_gestures_reach_the_block(gesture: str) -> None:
    house = washer()
    off = {**answer("latch", "set", FINISHED, False), **answer("latch", "clear", DOOR, False)}
    on = {**answer("latch", "set", FINISHED, True), **answer("latch", "clear", DOOR, False)}
    shown = run(house, run(house, conditions=off).runtime, conditions=on)
    acked = run(house, shown.runtime, conditions=on, press=press("washer", gesture))
    assert acked.alerts["washer"].shown.state is AlertState.OFF


def test_alert_looks_apply_when_the_input_has_none() -> None:
    house = House(alerts=(Alert("a", "A", looks={AlertState.RUNNING: Look((1, 2, 3), 55)}, blocks=(
        block("in", "stub_input", when=RUNNING, state="running"),
        block("light", "stub_light", **LIGHT_1))),))
    result = run(house, conditions=answer("in", "when", RUNNING, True))
    assert result.decisions["light"]["light.indicator_1"].looks.looks == (Look((1, 2, 3), 55),)
