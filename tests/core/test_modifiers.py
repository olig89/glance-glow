"""GG-05a: the Only when, Timeout and Night modifiers, through the engine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.glance_glow.core.blocks.night import Night
from custom_components.glance_glow.core.blocks.timeout import Timeout
from custom_components.glance_glow.core.catalogue import Catalogue, discover_kinds
from custom_components.glance_glow.core.engine import Engine, EngineInput, EngineResult
from custom_components.glance_glow.core.model import (
    Alert,
    AlertState,
    BlockConfig,
    House,
    Mode,
)
from custom_components.glance_glow.core.state import RuntimeState

from .fake_ha import answers, entities
from .test_engine import TZ

ENGINE = Engine(Catalogue(discover_kinds()))
OP = "sensor.dishwasher_operation_state"
HOME = "binary_sensor.someone_home"
DARK = "input_boolean.night_mode"


def state(entity_id: str, value) -> dict:
    return {"condition": "state", "entity_id": entity_id, "state": value}


def block(block_id: str, kind: str, **settings) -> BlockConfig:
    return BlockConfig(block_id, kind, settings)


def dish_inputs() -> tuple[BlockConfig, ...]:
    return (block("sched", "entity_state", when=[state(OP, "DelayedStart")], state="scheduled"),
            block("run", "entity_state", when=[state(OP, "Run")], state="running"),
            block("done", "entity_state", when=[state(OP, "Finished")], state="needs_you"))


def house(*blocks: BlockConfig, house_blocks: tuple[BlockConfig, ...] = ()) -> House:
    return House(alerts=(Alert("a", "A", blocks=(*dish_inputs(), *blocks,
                                                 block("light", "light",
                                                       lights=["light.indicator_1"]))),),
                 house_blocks=house_blocks)


class Run:
    def __init__(self, h: House) -> None:
        self.house = h
        self.runtime = RuntimeState()
        for alert in h.alerts:
            self.runtime = self.runtime.with_mode(alert.id, Mode.LIVE)
        self.result: EngineResult | None = None

    def at(self, now: datetime, **states) -> EngineResult:
        self.result = ENGINE.evaluate(self.house, EngineInput(
            now=now, tz=TZ, runtime=self.runtime,
            conditions=answers(ENGINE, self.house, entities(**states))))
        self.runtime = self.result.runtime
        return self.result

    def shown(self, now: datetime, **states):
        return self.at(now, **states).alerts["a"].shown


def t(day: int, hour: int, minute: int = 0, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=TZ)


def op(value: str, home: str | None = None, dark: str | None = None) -> dict:
    out = {"sensor__dishwasher_operation_state": value}
    if home is not None:
        out["binary_sensor__someone_home"] = home
    if dark is not None:
        out["input_boolean__night_mode"] = dark
    return out


# --- Only when -----------------------------------------------------------------------------------


def test_only_when_hides_unless_true_and_holds_on_unknown() -> None:
    run = Run(house(block("home", "only_when", when=[state(HOME, "on")])))
    assert run.shown(t(1, 12), **op("Run", "unavailable")).state is AlertState.OFF  # never known
    assert run.shown(t(1, 12, 1), **op("Run", "off")).state is AlertState.OFF
    assert run.shown(t(1, 12, 2), **op("Run", "on")).state is AlertState.RUNNING
    held = run.at(t(1, 12, 3), **op("Run", "unavailable"))
    assert held.alerts["a"].shown.state is AlertState.RUNNING  # as before
    assert any("when is unknown" in n for n in held.alerts["a"].notes)
    assert run.shown(t(1, 12, 4), **op("Run", "off")).state is AlertState.OFF
    assert run.shown(t(1, 12, 5), **op("Run", "unavailable")).state is AlertState.OFF  # as before


def test_only_when_applies_below_a_state() -> None:
    run = Run(house(block("home", "only_when", when=[state(HOME, "on")], applies_below="needs_you")))
    assert run.shown(t(1, 12), **op("Run", "off")).state is AlertState.OFF
    assert run.shown(t(1, 12, 1), **op("Finished", "off")).state is AlertState.NEEDS_YOU
    assert run.shown(t(1, 12, 2), **op("Run", "on")).state is AlertState.RUNNING


# --- Timeout ---------------------------------------------------------------------------------------


def test_timeout_hides_a_state_after_its_time_until_it_happens_again() -> None:
    run = Run(house(block("to", "timeout", needs_you={"hours": 0, "minutes": 30, "seconds": 0})))
    first = run.at(t(1, 12), **op("Finished"))
    assert first.alerts["a"].shown.state is AlertState.NEEDS_YOU
    assert first.alerts["a"].next_run == t(1, 12, 30)
    assert run.shown(t(1, 12, 29), **op("Finished")).state is AlertState.NEEDS_YOU
    out = run.at(t(1, 12, 30), **op("Finished"))
    assert out.alerts["a"].shown.state is AlertState.OFF
    assert "timeout (to): needs_you timed out" in out.alerts["a"].notes
    assert out.decisions["light"] == {"light.indicator_1": None}
    assert run.shown(t(1, 15), **op("Finished")).state is AlertState.OFF
    # Running has no timeout; finishing again is a new occurrence with a new count.
    assert run.shown(t(1, 16), **op("Run")).state is AlertState.RUNNING
    assert run.at(t(1, 16), **op("Run")).alerts["a"].next_run is None
    assert run.shown(t(1, 18), **op("Finished")).state is AlertState.NEEDS_YOU


def test_a_timed_out_winner_lets_the_next_proposal_show() -> None:
    inputs = (block("due", "entity_state", when=[state(HOME, "on")], state="heads_up"),
              block("over", "entity_state", when=[state(OP, "Finished")], state="needs_you"),
              block("to", "timeout", needs_you={"hours": 1, "minutes": 0, "seconds": 0}))
    run = Run(House(alerts=(Alert("a", "A", blocks=inputs),)))
    assert run.shown(t(1, 12), **op("Finished", "on")).state is AlertState.NEEDS_YOU
    assert run.shown(t(1, 13), **op("Finished", "on")).state is AlertState.HEADS_UP


def test_timeout_counts_real_time_over_a_dst_night() -> None:
    run = Run(house(block("to", "timeout", running={"hours": 2, "minutes": 0, "seconds": 0})))
    start = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 01:30 CEST, before the clocks go back
    result = run.at(start, **op("Run"))
    assert result.alerts["a"].next_run == start + timedelta(hours=2)
    assert run.shown(start + timedelta(hours=1, minutes=59), **op("Run")).state \
        is AlertState.RUNNING
    assert run.shown(start + timedelta(hours=2), **op("Run")).state is AlertState.OFF


def test_timeout_validation() -> None:
    assert [e.path for e in Timeout.parse_settings({})[1]] == ["needs_you"]
    zero = {"hours": 0, "minutes": 0, "seconds": 0}
    assert [e.path for e in Timeout.parse_settings({"running": zero})[1]] == ["running"]
    assert Timeout.parse_settings({"heads_up": "02:00:00"})[1] == []


# --- Night -----------------------------------------------------------------------------------------


def test_night_caps_every_look_between_its_times_with_exact_edges() -> None:
    run = Run(house(house_blocks=(block("night", "night", start="22:00", end="07:00", level=10),)))
    day = run.at(t(1, 21, 59), **op("Finished"))
    assert day.alerts["a"].shown.brightness_cap is None
    assert day.alerts["a"].next_run == t(1, 22)
    night = run.at(t(1, 22), **op("Finished"))
    assert night.alerts["a"].shown.brightness_cap == 10
    assert night.decisions["light"]["light.indicator_1"].looks.looks[0].brightness == 10
    assert night.alerts["a"].next_run == t(2, 7)
    assert run.at(t(2, 6, 59), **op("Finished")).alerts["a"].shown.brightness_cap == 10
    morning = run.at(t(2, 7), **op("Finished"))
    assert morning.alerts["a"].shown.brightness_cap is None
    assert morning.alerts["a"].next_run == t(2, 22)


def test_night_hides_listed_states_and_needs_you_still_shows_dimmed() -> None:
    run = Run(house(house_blocks=(block("night", "night", hide=["scheduled", "running"]),)))
    hidden = run.shown(t(1, 23), **op("Run"))
    assert hidden.state is AlertState.RUNNING and not hidden.visible
    assert [(h.kind, h.until) for h in hidden.holds] == [("night", t(2, 7))]
    assert run.at(t(1, 23), **op("Run")).decisions["light"] == {"light.indicator_1": None}
    needs = run.shown(t(1, 23, 5), **op("Finished"))
    assert needs.visible and needs.brightness_cap == 10
    hide_all = Run(house(house_blocks=(block("night", "night", hide=["needs_you"]),)))
    assert not hide_all.shown(t(1, 23), **op("Finished")).visible


def test_an_alerts_own_night_overrides_the_house_one_and_can_opt_out() -> None:
    house_night = (block("night", "night", level=10),)
    own = Run(house(block("mine", "night", level=40), house_blocks=house_night))
    assert own.shown(t(1, 23), **op("Run")).brightness_cap == 40
    opted_out = Run(house(block("mine", "night", never_dim=True), house_blocks=house_night))
    result = opted_out.at(t(1, 23), **op("Run"))
    assert result.alerts["a"].shown.brightness_cap is None
    assert result.alerts["a"].next_run is None


def test_night_from_a_condition_and_unknown() -> None:
    run = Run(house(house_blocks=(block("night", "night", when=[state(DARK, "on")], level=5),)))
    assert run.shown(t(1, 12), **op("Run", dark="unavailable")).brightness_cap is None  # never known
    assert run.shown(t(1, 12, 1), **op("Run", dark="on")).brightness_cap == 5
    assert run.shown(t(1, 12, 2), **op("Run", dark="unavailable")).brightness_cap == 5  # as before
    result = run.at(t(1, 12, 3), **op("Run", dark="off"))
    assert result.alerts["a"].shown.brightness_cap is None
    assert result.alerts["a"].next_run is None  # edges come from the condition's re-evaluation


def test_a_dst_night() -> None:
    night = (block("night", "night", start="22:00", end="07:00"),)
    run = Run(house(house_blocks=night))
    evening = run.at(t(28, 22, month=3), **op("Run"))
    assert evening.alerts["a"].shown.brightness_cap == 10
    # The night of the spring change is an hour shorter: it ends at 07:00 summer time.
    assert evening.alerts["a"].next_run == datetime(2026, 3, 29, 5, 0, tzinfo=UTC)
    assert run.at(datetime(2026, 3, 29, 4, 59, tzinfo=UTC), **op("Run")) \
        .alerts["a"].shown.brightness_cap == 10
    # A start inside the skipped hour begins at the first instant after it (03:00 CEST).
    odd = Run(house(house_blocks=(block("night", "night", start="02:30", end="06:00"),)))
    before = odd.at(datetime(2026, 3, 29, 0, 59, tzinfo=UTC), **op("Run"))
    assert before.alerts["a"].shown.brightness_cap is None
    assert before.alerts["a"].next_run == datetime(2026, 3, 29, 1, 0, tzinfo=UTC)
    assert odd.shown(datetime(2026, 3, 29, 1, 0, tzinfo=UTC), **op("Run")).brightness_cap == 10


def test_night_validation_and_house_flags() -> None:
    assert [e.path for e in Night.parse_settings({"start": "22:00", "end": "22:00"})[1]] == ["end"]
    assert Night.parse_settings({"start": "22:00", "end": "22:00",
                                 "when": [state(DARK, "on")]})[1] == []
    assert Night.house and Night.runs_last
