"""GG-05b: Acknowledge, Snooze, Run an action; presses and modes, with real blocks only."""

from __future__ import annotations

from datetime import datetime, timedelta

from custom_components.glance_glow.core.blocks.run_action import RunAnAction
from custom_components.glance_glow.core.catalogue import Catalogue, discover_kinds
from custom_components.glance_glow.core.engine import Engine, EngineInput, EngineResult
from custom_components.glance_glow.core.model import (
    GESTURE_ACKNOWLEDGE,
    GESTURE_LONG_PRESS,
    GESTURE_PRESS,
    GESTURE_SNOOZE,
    Alert,
    AlertState,
    BlockConfig,
    House,
    Log,
    Mode,
    Press,
    RunAction,
)
from custom_components.glance_glow.core.state import RuntimeState

from .fake_ha import answers, entities
from .test_engine import TZ

CATALOGUE = Catalogue(discover_kinds())
ENGINE = Engine(CATALOGUE)
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=TZ)
OP = "sensor.dishwasher_operation_state"
L1 = "light.indicator_1"
PLAN = [{"action": "script.turn_on", "target": {"entity_id": "script.dishwasher_cheapest_start"}}]


def state(entity_id: str, value) -> dict:
    return {"condition": "state", "entity_id": entity_id, "state": value}


def block(block_id: str, kind: str, **settings) -> BlockConfig:
    return BlockConfig(block_id, kind, settings)


def dishwasher(*reactions: BlockConfig, default_snooze: int = 60) -> House:
    return House(alerts=(Alert("dish", "Dishwasher", blocks=(
        block("sched", "entity_state", when=[state(OP, "DelayedStart")], state="scheduled"),
        block("run", "entity_state", when=[state(OP, "Run")], state="running"),
        block("done", "entity_state", when=[state(OP, "Finished")], state="needs_you"),
        *reactions,
        block("light", "light", lights=[L1]),
    )),), default_snooze_minutes=default_snooze)


class Sim:
    def __init__(self, house: House, mode: Mode = Mode.LIVE) -> None:
        self.house = house
        self.runtime = RuntimeState().with_mode(house.alerts[0].id, mode)
        self.now = T0
        self.result: EngineResult | None = None

    def step(self, op: str, *, minutes: float = 1, press: str | None = None, data=None,
             restart: bool = False, **states) -> EngineResult:
        self.now += timedelta(minutes=minutes)
        alert_id = self.house.alerts[0].id
        self.result = ENGINE.evaluate(self.house, EngineInput(
            now=self.now, tz=TZ, runtime=self.runtime, restart=restart,
            conditions=answers(ENGINE, self.house,
                               entities(sensor__dishwasher_operation_state=op, **states)),
            press=Press(alert_id, press, self.now, data or {}) if press else None))
        self.runtime = self.result.runtime
        return self.result

    def shown(self, op: str, **kw):
        return self.step(op, **kw).alerts[self.house.alerts[0].id].shown

    def restart(self) -> None:
        self.runtime = RuntimeState.from_dict(self.runtime.to_dict())


def actions(result: EngineResult) -> list[RunAction]:
    return [e for e in result.effects if isinstance(e, RunAction)]


# --- Acknowledge -----------------------------------------------------------------------------------


def test_acknowledge_hides_the_occurrence_until_it_changes() -> None:
    sim = Sim(dishwasher(block("ack", "acknowledge")))
    sim.step("Finished")
    pressed = sim.step("Finished", press=GESTURE_PRESS)
    assert pressed.press_handled is True
    assert pressed.alerts["dish"].shown.state is AlertState.OFF
    assert pressed.decisions["light"] == {L1: None}
    assert sim.shown("Finished", minutes=30).state is AlertState.OFF
    assert sim.shown("Ready").state is AlertState.OFF
    assert sim.shown("Finished").state is AlertState.NEEDS_YOU  # a new occurrence


def test_acknowledge_only_in_its_states_and_gestures() -> None:
    sim = Sim(dishwasher(block("ack", "acknowledge", states=["needs_you"])))
    sim.step("Run")
    assert sim.step("Run", press=GESTURE_PRESS).press_handled is False
    assert sim.step("Run", press=GESTURE_ACKNOWLEDGE).press_handled is False  # not in its states
    sim.step("Finished")
    assert sim.step("Finished", press=GESTURE_LONG_PRESS).press_handled is False
    assert sim.step("Finished", press=GESTURE_ACKNOWLEDGE).press_handled is True  # always offered


def test_acknowledge_with_nothing_shown_is_nothing_to_do() -> None:
    sim = Sim(dishwasher(block("ack", "acknowledge")))
    sim.step("Ready")
    result = sim.step("Ready", press=GESTURE_PRESS)
    assert result.press_handled is False
    assert any(isinstance(e, Log) and "nothing to do here" in e.message for e in result.effects)


def test_acknowledge_a_latch_survives_a_restart() -> None:
    house = House(alerts=(Alert("washer", "Washing machine", blocks=(
        block("latch", "latch", set=[state("sensor.washing_machine_operation_state", "Finished")],
              clear=[state("binary_sensor.washing_machine_door", "on")]),
        block("ack", "acknowledge"),
    )),))
    runtime = RuntimeState().with_mode("washer", Mode.LIVE)

    def step(now, op, press=None):
        nonlocal runtime
        result = ENGINE.evaluate(house, EngineInput(
            now=now, tz=TZ, runtime=runtime,
            conditions=answers(ENGINE, house, entities(
                sensor__washing_machine_operation_state=op,
                binary_sensor__washing_machine_door="off")),
            press=Press("washer", press, now) if press else None))
        runtime = result.runtime
        return result.alerts["washer"].shown

    step(T0, "Run")
    assert step(T0 + timedelta(minutes=1), "Finished").state is AlertState.NEEDS_YOU
    assert step(T0 + timedelta(minutes=2), "Finished", GESTURE_PRESS).state is AlertState.OFF
    assert runtime.alert("washer").blocks["latch"]["latched"] is None
    runtime = RuntimeState.from_dict(runtime.to_dict())
    assert step(T0 + timedelta(minutes=30), "Finished").state is AlertState.OFF


def test_acknowledging_the_winner_lets_the_other_input_show() -> None:
    house = House(alerts=(Alert("plants", "Plants", blocks=(
        block("due", "entity_state", when=[state("binary_sensor.plants_due", "on")],
              state="heads_up"),
        block("overdue", "entity_state", when=[state("binary_sensor.plants_overdue", "on")],
              state="needs_you"),
        block("ack", "acknowledge"),
    )),))
    runtime = RuntimeState().with_mode("plants", Mode.LIVE)
    conditions = answers(ENGINE, house, entities(binary_sensor__plants_due="on",
                                                 binary_sensor__plants_overdue="on"))
    first = ENGINE.evaluate(house, EngineInput(now=T0, tz=TZ, runtime=runtime,
                                               conditions=conditions))
    assert first.alerts["plants"].shown.source_block_id == "overdue"
    acked = ENGINE.evaluate(house, EngineInput(now=T0, tz=TZ, runtime=first.runtime,
                                               conditions=conditions,
                                               press=Press("plants", GESTURE_PRESS, T0)))
    shown = acked.alerts["plants"].shown
    assert (shown.state, shown.source_block_id) == (AlertState.HEADS_UP, "due")


def test_a_press_while_the_state_changes_acknowledges_what_was_shown() -> None:
    sim = Sim(dishwasher(block("ack", "acknowledge")))
    sim.step("Finished")
    # Pressed as a new programme starts: the press means the Finished that was showing.
    result = sim.step("Run", press=GESTURE_PRESS)
    assert result.press_handled is True
    assert result.alerts["dish"].shown.state is AlertState.RUNNING
    acked = result.runtime.alert("dish").blocks["ack"]["acked"]
    assert [entry[0] for entry in acked] == ["done"]


def test_the_acknowledged_set_is_pruned_after_seven_days() -> None:
    sim = Sim(dishwasher(block("ack", "acknowledge")))
    sim.step("Finished")
    sim.step("Finished", press=GESTURE_PRESS)
    assert len(sim.runtime.alert("dish").blocks["ack"]["acked"]) == 1
    sim.step("Run", minutes=7 * 24 * 60)
    assert sim.runtime.alert("dish").blocks["ack"]["acked"] == []


def test_an_acknowledgement_lasts_as_long_as_its_occurrence() -> None:
    sim = Sim(dishwasher(block("ack", "acknowledge")))
    sim.step("Finished")
    sim.step("Finished", press=GESTURE_PRESS)
    for _ in range(10):  # ten days, still finished: still acknowledged
        assert sim.shown("Finished", minutes=24 * 60).state is AlertState.OFF
    [entry] = sim.runtime.alert("dish").blocks["ack"]["acked"]
    assert entry[3] == sim.now.isoformat()  # last seen today
    sim.step("Run", minutes=60)
    assert len(sim.runtime.alert("dish").blocks["ack"]["acked"]) == 1  # kept for 7 days more
    sim.step("Run", minutes=7 * 24 * 60)
    assert sim.runtime.alert("dish").blocks["ack"]["acked"] == []


def test_an_old_acknowledged_entry_without_last_seen_is_read() -> None:
    sim = Sim(dishwasher(block("ack", "acknowledge")))
    sim.step("Finished")
    sim.step("Finished", press=GESTURE_PRESS)
    source, key, at, _seen = sim.runtime.alert("dish").blocks["ack"]["acked"][0]
    old = sim.runtime.alert("dish")
    sim.runtime = sim.runtime.with_alert("dish", type(old)(
        mode=old.mode, state=old.state, since=old.since, shown=old.shown,
        blocks={**old.blocks, "ack": {"acked": [[source, key, at]]}}))
    assert sim.shown("Finished", minutes=8 * 24 * 60).state is AlertState.OFF


# --- Snooze ----------------------------------------------------------------------------------------


def test_snooze_hides_with_a_hold_until_its_time() -> None:
    sim = Sim(dishwasher(block("snooze", "snooze"), default_snooze=45))
    sim.step("Finished")
    snoozed = sim.step("Finished", press=GESTURE_LONG_PRESS)
    shown = snoozed.alerts["dish"].shown
    until = sim.now + timedelta(minutes=45)
    assert shown.state is AlertState.NEEDS_YOU and not shown.visible
    assert [(h.kind, h.until) for h in shown.holds] == [("snooze", until)]
    assert snoozed.decisions["light"] == {L1: None}
    assert snoozed.alerts["dish"].next_run == until
    assert not sim.shown("Finished", minutes=44).visible
    back = sim.step("Finished", minutes=1)
    assert back.alerts["dish"].shown.visible and back.alerts["dish"].shown.holds == ()
    assert back.runtime.alert("dish").blocks["snooze"] == {}


def test_snooze_minutes_from_the_block_and_from_the_action() -> None:
    sim = Sim(dishwasher(block("snooze", "snooze", minutes=10)))
    sim.step("Finished")
    sim.step("Finished", press=GESTURE_LONG_PRESS)
    assert sim.result.alerts["dish"].next_run == sim.now + timedelta(minutes=10)
    sim.step("Finished", press=GESTURE_SNOOZE, data={"minutes": 90})
    assert sim.result.alerts["dish"].next_run == sim.now + timedelta(minutes=90)
    sim.step("Finished", press=GESTURE_SNOOZE, data={"minutes": "lots"})
    assert sim.result.alerts["dish"].next_run == sim.now + timedelta(minutes=10)
    assert sim.step("Finished", press=GESTURE_PRESS).press_handled is False  # not its gesture


def test_snooze_ends_early_when_the_occurrence_changes_or_nothing_shows() -> None:
    sim = Sim(dishwasher(block("snooze", "snooze")))
    sim.step("Run")
    sim.step("Run", press=GESTURE_LONG_PRESS)
    assert not sim.shown("Run").visible
    assert sim.shown("Finished").visible  # another occurrence: the snooze ended
    sim.step("Finished", press=GESTURE_LONG_PRESS)
    assert sim.shown("Ready").state is AlertState.OFF
    assert sim.runtime.alert("dish").blocks["snooze"] == {}
    assert sim.shown("Finished").visible  # finished again: shows


def test_snooze_then_acknowledge() -> None:
    sim = Sim(dishwasher(block("ack", "acknowledge"), block("snooze", "snooze")))
    sim.step("Finished")
    sim.step("Finished", press=GESTURE_LONG_PRESS)
    assert not sim.result.alerts["dish"].shown.visible
    acked = sim.step("Finished", press=GESTURE_ACKNOWLEDGE)
    assert acked.alerts["dish"].shown.state is AlertState.OFF
    assert acked.runtime.alert("dish").blocks["snooze"] == {}
    assert acked.alerts["dish"].next_run is None


def test_snooze_survives_a_restart() -> None:
    sim = Sim(dishwasher(block("snooze", "snooze")))
    sim.step("Finished")
    sim.step("Finished", press=GESTURE_LONG_PRESS)
    sim.restart()
    after = sim.step("Finished", minutes=5, restart=True)
    assert not after.alerts["dish"].shown.visible


def test_snoozing_nothing_is_nothing_to_do() -> None:
    sim = Sim(dishwasher(block("snooze", "snooze")))
    sim.step("Ready")
    assert sim.step("Ready", press=GESTURE_LONG_PRESS).press_handled is False


# --- Run an action ------------------------------------------------------------------------------------


def test_run_an_action_in_its_states_then_acknowledge() -> None:
    sim = Sim(dishwasher(block("plan", "run_action", action=PLAN, states=["off", "scheduled"]),
                         block("ack", "acknowledge", states=["needs_you"])))
    sim.step("Ready")
    idle = sim.step("Ready", press=GESTURE_PRESS)
    [action] = actions(idle)
    assert action.actions == tuple(PLAN) and action.block_id == "plan" and not action.dry_run
    assert action.alert_id == "dish"
    sim.step("DelayedStart")
    assert len(actions(sim.step("DelayedStart", press=GESTURE_PRESS))) == 1  # re-plan
    sim.step("Run")
    running = sim.step("Run", press=GESTURE_PRESS)
    assert running.press_handled is False and actions(running) == []
    sim.step("Finished")
    done = sim.step("Finished", press=GESTURE_PRESS)
    assert actions(done) == [] and done.alerts["dish"].shown.state is AlertState.OFF


def test_run_an_action_gestures_and_templates() -> None:
    sim = Sim(dishwasher(block("plan", "run_action", action=PLAN, gestures=["long_press"])))
    sim.step("Ready")
    assert sim.step("Ready", press=GESTURE_PRESS).press_handled is False
    assert len(actions(sim.step("Ready", press=GESTURE_LONG_PRESS))) == 1
    assert sim.step("Ready", press=GESTURE_ACKNOWLEDGE).press_handled is False
    templated = [{"action": "notify.notify", "data": {"message": "{{ states('sensor.x') }}"}}]
    _, errors = RunAnAction.parse_settings({"action": templated})
    assert [e.path for e in errors] == ["action"]
    assert RunAnAction.parse_settings({"action": PLAN})[1] == []


# --- presses and modes --------------------------------------------------------------------------------


def stack() -> House:
    return dishwasher(block("plan", "run_action", action=PLAN, states=["off"]),
                      block("ack", "acknowledge"), block("snooze", "snooze"))


def test_log_only_reports_what_would_happen_and_changes_nothing() -> None:
    sim = Sim(stack(), mode=Mode.LOG_ONLY)
    sim.step("Ready")
    idle = sim.step("Ready", press=GESTURE_PRESS)
    [action] = actions(idle)
    assert action.dry_run is True
    assert any(isinstance(e, Log) and e.dry_run and "would be handled by Run an action" in e.message
               for e in idle.effects)
    assert idle.claims["light"][0].live is False and idle.decisions == {"light": {}}
    sim.step("Finished")
    before = sim.runtime.alert("dish").blocks
    acked = sim.step("Finished", press=GESTURE_PRESS)
    assert acked.press_handled is True
    assert acked.alerts["dish"].shown.state is AlertState.NEEDS_YOU  # not acknowledged
    assert acked.runtime.alert("dish").blocks["ack"] == before["ack"]
    snoozed = sim.step("Finished", press=GESTURE_LONG_PRESS)
    assert snoozed.alerts["dish"].shown.visible  # not snoozed either


def test_off_shows_off_and_holds_nothing() -> None:
    sim = Sim(stack(), mode=Mode.OFF)
    result = sim.step("Finished", press=GESTURE_PRESS)
    assert result.alerts["dish"].shown.state is AlertState.OFF
    assert result.press_handled is False and actions(result) == []
    assert result.runtime.alert("dish").blocks == {}
    assert result.decisions == {"light": {}}


def test_off_forgets_what_the_inputs_remember_but_keeps_acknowledgements() -> None:
    sim = Sim(stack())
    sim.step("Finished")
    sim.step("Finished", press=GESTURE_PRESS)
    blocks = sim.runtime.alert("dish").blocks
    assert {"done", "ack"} <= set(blocks)
    acked = blocks["ack"]
    sim.runtime = sim.runtime.with_mode("dish", Mode.OFF)
    sim.step("Finished")
    kept = sim.runtime.alert("dish").blocks
    assert not {"sched", "run", "done"} & set(kept)  # the inputs' slices are gone
    assert kept["ack"] == acked  # the acknowledged set stays


def test_live_presses_change_state_at_once() -> None:
    sim = Sim(stack())
    sim.step("Finished")
    result = sim.step("Finished", press=GESTURE_PRESS)
    assert result.alerts["dish"].shown.state is AlertState.OFF
    assert result.decisions["light"] == {L1: None}


def test_gestures_for_the_ha_layer() -> None:
    alert = stack().alerts[0]
    assert CATALOGUE.alert_gestures(alert, stack()) == {
        GESTURE_PRESS, GESTURE_LONG_PRESS, GESTURE_ACKNOWLEDGE, GESTURE_SNOOZE}
    plain = dishwasher().alerts[0]
    assert CATALOGUE.alert_gestures(plain, dishwasher()) == frozenset()


def test_templates_are_refused_in_keys_too() -> None:
    keyed = [{"action": "notify.notify", "data": {"{{ 'message' }}": "hi"}}]
    assert [e.path for e in RunAnAction.parse_settings({"action": keyed})[1]] == ["action"]
    nested = [{"action": "notify.notify", "data": {"a": [{"{% if x %}": 1}]}}]
    assert [e.path for e in RunAnAction.parse_settings({"action": nested})[1]] == ["action"]
