"""GG-03: the Entity state and Latch inputs, through the engine with a fake condition adapter."""

from __future__ import annotations

from datetime import datetime, timedelta

from custom_components.glance_glow.core.catalogue import Catalogue, discover_kinds
from custom_components.glance_glow.core.engine import Engine, EngineInput, EngineResult
from custom_components.glance_glow.core.model import (
    GESTURE_ACKNOWLEDGE,
    Alert,
    AlertState,
    BlockConfig,
    House,
    Mode,
    Press,
)
from custom_components.glance_glow.core.schema import condition_id
from custom_components.glance_glow.core.state import RuntimeState

from .fake_ha import Entity, answers, entities
from .stubs import StubAcknowledge
from .test_engine import T0, TZ

ENGINE = Engine(Catalogue([*discover_kinds(), StubAcknowledge]))


def state(entity_id: str, value, attribute: str | None = None) -> dict:
    condition = {"condition": "state", "entity_id": entity_id, "state": value}
    if attribute:
        condition["attribute"] = attribute
    return condition


def block(block_id: str, kind: str, **settings) -> BlockConfig:
    return BlockConfig(block_id, kind, settings)


def one(alert_id: str, *blocks: BlockConfig) -> House:
    return House(alerts=(Alert(alert_id, alert_id.title(), blocks=blocks),))


class Sim:
    """Runs one house step by step, carrying runtime state, answering conditions from entities."""

    def __init__(self, house: House, mode: Mode = Mode.LIVE) -> None:
        self.house = house
        self.runtime = RuntimeState()
        for alert in house.alerts:
            self.runtime = self.runtime.with_mode(alert.id, mode)
        self.now = T0
        self.result: EngineResult | None = None

    def step(self, minutes: int = 1, press: str | None = None, restart: bool = False,
             **states) -> EngineResult:
        self.now += timedelta(minutes=minutes)
        alert_id = self.house.alerts[0].id
        self.result = ENGINE.evaluate(self.house, EngineInput(
            now=self.now, tz=TZ, runtime=self.runtime,
            conditions=answers(ENGINE, self.house, entities(**states)),
            press=Press(alert_id, press, self.now) if press else None, restart=restart))
        self.runtime = self.result.runtime
        return self.result

    def shown(self, **states):
        return self.step(**states).alerts[self.house.alerts[0].id].shown

    def restart(self) -> None:
        self.runtime = RuntimeState.from_dict(self.runtime.to_dict())


# --- Entity state ------------------------------------------------------------------------------------

OP = "sensor.dishwasher_operation_state"
DOOR = "binary_sensor.dishwasher_door"


def dishwasher() -> House:
    return one("dish",
               block("scheduled", "entity_state", when=[state(OP, "DelayedStart")], state="scheduled",
                     reason="Delayed start"),
               block("running", "entity_state", when=[state(OP, "Run")], state="running"),
               block("finished", "entity_state", when=[state(OP, "Finished"), state(DOOR, "off")],
                     state="needs_you", reason="Finished"))


def dish(op: str, door: str = "off") -> dict:
    return {"sensor__dishwasher_operation_state": op, "binary_sensor__dishwasher_door": door}


def test_a_dishwasher_through_its_programme() -> None:
    sim = Sim(dishwasher())
    assert sim.shown(**dish("Ready")).state is AlertState.OFF
    shown = sim.shown(**dish("DelayedStart"))
    assert (shown.state, shown.reason, shown.source_block_id) == (
        AlertState.SCHEDULED, "Delayed start", "scheduled")
    assert sim.shown(**dish("Run")).state is AlertState.RUNNING
    assert sim.shown(**dish("Run")).reason == "Condition met"  # no reason given
    finished = sim.shown(**dish("Finished"))
    assert (finished.state, finished.reason) == (AlertState.NEEDS_YOU, "Finished")
    assert sim.shown(minutes=30, **dish("Finished")).since == finished.since
    assert sim.shown(**dish("Finished", door="on")).state is AlertState.OFF  # the `and` is false
    assert sim.shown(**dish("Finished", door="off")).state is AlertState.NEEDS_YOU  # a new stretch


def test_since_comes_from_the_change_time_hint_when_plausible() -> None:
    house = dishwasher()
    hint = T0 - timedelta(minutes=7)
    conditions = answers(ENGINE, house, entities(**dish("Run")), changed=hint)
    result = ENGINE.evaluate(house, EngineInput(now=T0, tz=TZ, conditions=conditions,
                                                runtime=RuntimeState().with_mode("dish", Mode.LIVE)))
    assert result.alerts["dish"].shown.since == hint
    future = answers(ENGINE, house, entities(**dish("Run")), changed=T0 + timedelta(hours=1))
    result = ENGINE.evaluate(house, EngineInput(now=T0, tz=TZ, conditions=future,
                                                runtime=RuntimeState().with_mode("dish", Mode.LIVE)))
    assert result.alerts["dish"].shown.since == T0


def test_unknown_holds_the_last_proposal_and_never_starts_one() -> None:
    sim = Sim(dishwasher())
    assert sim.shown(**dish("unavailable")).state is AlertState.OFF  # nothing to hold
    running = sim.shown(**dish("Run"))
    held = sim.shown(**dish("unavailable"))
    assert held.state is AlertState.RUNNING and held.since == running.since
    assert held.reason == "Condition met (held: condition unknown)"
    notes = sim.result.alerts["dish"].notes
    assert any("running" in n and "when is unknown: an entity is unavailable" in n for n in notes)
    back = sim.shown(**dish("Run"))
    assert back.since == running.since and back.key == running.key  # the same occurrence
    assert sim.shown(**dish("Finished")).state is AlertState.NEEDS_YOU


def test_an_acknowledged_occurrence_stays_acknowledged_over_a_restart() -> None:
    house = one("dish", *dishwasher().alerts[0].blocks, block("ack", "stub_acknowledge"))
    sim = Sim(house)
    finished = sim.shown(**dish("Finished"))
    assert sim.step(press=GESTURE_ACKNOWLEDGE, **dish("Finished")).alerts["dish"].shown.state \
        is AlertState.OFF
    sim.restart()
    after = sim.step(minutes=10, restart=True, **dish("Finished"))
    assert after.alerts["dish"].shown.state is AlertState.OFF
    assert after.runtime.alert("dish").blocks["finished"]["key"] == finished.key


def test_editing_the_condition_starts_fresh() -> None:
    sim = Sim(dishwasher())
    first = sim.shown(**dish("Run"))
    edited = one("dish", block("running", "entity_state", when=[state(OP, ["Run", "Rinse"])],
                               state="running"))
    sim.house = edited
    again = sim.shown(minutes=5, **dish("Run"))
    assert again.state is AlertState.RUNNING and again.since != first.since


def test_a_chore_overdue_sensor_plus_a_due_today_attribute() -> None:
    house = one("plants",
                block("due", "entity_state", state="heads_up", reason="Due today",
                      when=[state("sensor.plants_watering", 0, attribute="days_until_due")]),
                block("overdue", "entity_state", state="needs_you", reason="Overdue",
                      when=[state("binary_sensor.plants_watering_overdue", "on")]))
    sim = Sim(house)

    def chore(days: int, overdue: str) -> dict:
        return {"sensor__plants_watering": Entity("ok", {"days_until_due": days}),
                "binary_sensor__plants_watering_overdue": overdue}

    assert sim.shown(**chore(2, "off")).state is AlertState.OFF
    assert sim.shown(**chore(0, "off")).reason == "Due today"
    shown = sim.shown(**chore(0, "on"))
    assert (shown.state, shown.reason) == (AlertState.NEEDS_YOU, "Overdue")
    assert sim.shown(**chore(-1, "on")).state is AlertState.NEEDS_YOU
    assert sim.shown(**chore(6, "off")).state is AlertState.OFF  # watered


def test_an_and_condition() -> None:
    house = one("a", block("in", "entity_state", state="heads_up", when=[{
        "condition": "and", "conditions": [state("input_boolean.guest_mode", "off"),
                                           state("binary_sensor.mailbox", "on")]}]))
    sim = Sim(house)
    on = {"input_boolean__guest_mode": "off", "binary_sensor__mailbox": "on"}
    assert sim.shown(**on).state is AlertState.HEADS_UP
    assert sim.shown(**{**on, "input_boolean__guest_mode": "on"}).state is AlertState.OFF
    # One branch unknown, the other false: the and is decided false, not unknown.
    assert sim.shown(input_boolean__guest_mode="on").state is AlertState.OFF


# --- Latch ------------------------------------------------------------------------------------------

WM_OP = "sensor.washing_machine_operation_state"
WM_DOOR = "binary_sensor.washing_machine_door"
WM_POWER = "switch.washing_machine_power"


def washer(*extra: BlockConfig) -> House:
    return one("washer", block("latch", "latch", state="needs_you", reason="Washing done",
                               set=[state(WM_OP, "Finished")],
                               clear=[{"condition": "or", "conditions": [
                                   state(WM_DOOR, "on"), state(WM_POWER, "off")]}]), *extra)


def wm(op: str = "Run", door: str = "off", power: str = "on") -> dict:
    return {"sensor__washing_machine_operation_state": op,
            "binary_sensor__washing_machine_door": door, "switch__washing_machine_power": power}


def test_a_washing_machine_latch_set_on_finished_cleared_by_the_door() -> None:
    sim = Sim(washer())
    assert sim.shown(**wm("Run")).state is AlertState.OFF
    done = sim.shown(**wm("Finished"))
    assert (done.state, done.reason) == (AlertState.NEEDS_YOU, "Washing done")
    # Stays latched when the machine moves on to Ready by itself.
    assert sim.shown(minutes=20, **wm("Ready")).state is AlertState.NEEDS_YOU
    assert sim.shown(**wm("Ready", door="on")).state is AlertState.OFF
    assert sim.shown(**wm("Ready", door="off")).state is AlertState.OFF


def test_switching_the_machine_off_clears_it() -> None:
    sim = Sim(washer())
    sim.step(**wm("Run"))
    assert sim.shown(**wm("Finished")).state is AlertState.NEEDS_YOU
    assert sim.shown(**wm("Finished", power="off")).state is AlertState.OFF


def test_a_reconnect_does_not_set_it() -> None:
    sim = Sim(washer())
    sim.step(**wm("Run"))
    sim.step(**wm("Finished"))
    assert sim.shown(**wm("Finished", door="on")).state is AlertState.OFF
    sim.step(**wm("Finished", door="off"))
    # The machine drops off the network and comes back still showing Finished.
    assert sim.shown(**wm("unavailable", door="off")).state is AlertState.OFF
    assert sim.shown(**wm("Finished", door="off")).state is AlertState.OFF


def test_catch_up_sets_it_after_a_restart_and_after_unavailable() -> None:
    sim = Sim(washer())
    sim.step(**wm("Run"))
    sim.restart()  # finished while Home Assistant was restarting
    shown = sim.step(minutes=5, restart=True, **wm("Finished")).alerts["washer"].shown
    assert shown.state is AlertState.NEEDS_YOU
    sim2 = Sim(washer())
    sim2.step(**wm("Run"))
    assert sim2.shown(**wm("unavailable")).state is AlertState.OFF
    assert sim2.shown(**wm("Finished")).state is AlertState.NEEDS_YOU


def test_nothing_fires_without_a_last_seen_answer() -> None:
    sim = Sim(washer())
    assert sim.shown(**wm("Finished")).state is AlertState.OFF  # first sight: no transition
    assert sim.shown(**wm("Run")).state is AlertState.OFF
    assert sim.shown(**wm("Finished")).state is AlertState.NEEDS_YOU


def test_set_and_clear_at_once_clear_wins() -> None:
    sim = Sim(washer())
    sim.step(**wm("Run", door="off"))
    assert sim.shown(**wm("Finished", door="on")).state is AlertState.OFF


def test_a_new_finish_while_latched_is_a_new_occurrence() -> None:
    sim = Sim(washer())
    sim.step(**wm("Run"))
    first = sim.shown(**wm("Finished"))
    sim.step(**wm("Run"))
    second = sim.shown(minutes=60, **wm("Finished"))
    assert second.state is AlertState.NEEDS_YOU and second.key != first.key


def test_acknowledge_clears_the_latch_and_a_restart_keeps_it_clear() -> None:
    sim = Sim(washer(block("ack", "stub_acknowledge")))
    sim.step(**wm("Run"))
    sim.step(**wm("Finished"))
    acked = sim.step(press=GESTURE_ACKNOWLEDGE, **wm("Finished"))
    assert acked.alerts["washer"].shown.state is AlertState.OFF
    assert acked.runtime.alert("washer").blocks["latch"]["latched"] is None
    sim.restart()
    assert sim.step(minutes=10, restart=True, **wm("Finished")).alerts["washer"].shown.state \
        is AlertState.OFF


def test_a_latch_without_clear_and_an_edited_set_condition() -> None:
    house = one("washer", block("latch", "latch", set=[state(WM_OP, "Finished")]))
    sim = Sim(house)
    sim.step(**wm("Run"))
    shown = sim.shown(**wm("Finished"))
    assert (shown.state, shown.reason) == (AlertState.NEEDS_YOU, "Latched")
    edited_set = [state(WM_OP, ["Finished", "End"])]
    sim.house = one("washer", block("latch", "latch", set=edited_set))
    data = sim.step(**wm("Run")).runtime.alert("washer").blocks["latch"]
    assert data["last_seen"] == {condition_id("latch", "set", edited_set): False}  # old id pruned
    assert data["latched"] is not None  # still latched: only a clear or an acknowledge clears it


def test_log_only_latches_the_same_way() -> None:
    sim = Sim(washer(), mode=Mode.LOG_ONLY)
    sim.step(**wm("Run"))
    result = sim.step(**wm("Finished"))
    assert result.alerts["washer"].shown.state is AlertState.NEEDS_YOU
    assert result.decisions == {}


def test_latch_times() -> None:
    sim = Sim(washer())
    sim.step(**wm("Run"))
    at = sim.now + timedelta(minutes=1)
    shown = sim.shown(**wm("Finished"))
    assert shown.since == at and isinstance(shown.since, datetime)
