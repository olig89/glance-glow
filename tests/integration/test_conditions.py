"""GG-07b: the condition adapter's tri-state answers, table-tested against real Home Assistant
checkers, and how it looks again (state changes, templates with now(), for:, time, sun)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.glance_glow.adapters.conditions import (
    ConditionAdapter,
    async_alert_condition_errors,
    async_validation_error,
)
from custom_components.glance_glow.core.blocks.base import ConditionNeed
from custom_components.glance_glow.core.catalogue import Catalogue
from custom_components.glance_glow.core.model import Alert, BlockConfig, ConditionAnswer
from custom_components.glance_glow.core.schema import condition_id

from .helpers import TEST_KINDS

T0 = datetime(2026, 12, 15, 10, 0, 0)


def need(conditions: list[dict[str, Any]], block_id: str = "blk") -> ConditionNeed:
    return ConditionNeed(condition_id(block_id, "when", conditions), block_id, "when", conditions)


class Probe:
    """One adapter with one condition; counts change notifications."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.changes = 0
        self.adapter = ConditionAdapter(hass, self._changed)
        self.need: ConditionNeed | None = None

    def _changed(self) -> None:
        self.changes += 1

    async def watch(self, conditions: list[dict[str, Any]]) -> ConditionAnswer:
        self.need = need(conditions)
        await self.adapter.async_set_needs([self.need])
        return self.answer

    @property
    def answer(self) -> ConditionAnswer:
        assert self.need is not None
        return self.adapter.answers[self.need.id]


@pytest.fixture
async def probe(hass: HomeAssistant, freezer):
    freezer.move_to(dt_util.as_utc(T0.replace(tzinfo=dt_util.get_default_time_zone())))
    p = Probe(hass)
    yield p
    p.adapter.async_stop()


def state(entity_id: str, value: Any, **extra: Any) -> dict[str, Any]:
    return {"condition": "state", "entity_id": entity_id, "state": value, **extra}


def numeric(entity_id: str, **extra: Any) -> dict[str, Any]:
    return {"condition": "numeric_state", "entity_id": entity_id, **extra}


def template(text: str) -> dict[str, Any]:
    return {"condition": "template", "value_template": text}


ON, OFF, UNAVAILABLE = "on", "off", "unavailable"

# (states to set, condition list, expected value)
TABLE: list[tuple[str, dict[str, Any], list[dict[str, Any]], bool | None]] = [
    ("state matches", {"input_boolean.a": ON}, [state("input_boolean.a", ON)], True),
    ("state differs", {"input_boolean.a": OFF}, [state("input_boolean.a", ON)], False),
    ("state unavailable", {"input_boolean.a": UNAVAILABLE}, [state("input_boolean.a", ON)], None),
    ("state of a missing entity", {}, [state("input_boolean.a", ON)], None),
    ("state 'unknown' is HA's answer", {"input_boolean.a": "unknown"},
     [state("input_boolean.a", ON)], False),
    ("state testing for unavailable", {"input_boolean.a": UNAVAILABLE},
     [state("input_boolean.a", UNAVAILABLE)], True),
    ("state testing for unknown, entity unavailable", {"input_boolean.a": UNAVAILABLE},
     [state("input_boolean.a", ["unknown", UNAVAILABLE])], True),
    ("state attribute", {"sensor.plants": ("ok", {"due_today": True})},
     [state("sensor.plants", True, attribute="due_today")], True),
    ("state compared with an unavailable entity", {"input_select.a": "x",
                                                    "input_select.b": UNAVAILABLE},
     [state("input_select.a", "input_select.b")], None),
    ("numeric above", {"sensor.level": "5"}, [numeric("sensor.level", above=3)], True),
    ("numeric below", {"sensor.level": "5"}, [numeric("sensor.level", below=3)], False),
    ("numeric not a number", {"sensor.level": "abc"}, [numeric("sensor.level", above=3)], None),
    ("numeric unavailable", {"sensor.level": UNAVAILABLE}, [numeric("sensor.level", above=3)],
     None),
    ("numeric 'unknown' is HA's answer", {"sensor.level": "unknown"},
     [numeric("sensor.level", above=3)], False),
    ("numeric bound entity unavailable", {"sensor.level": "5", "sensor.limit": UNAVAILABLE},
     [numeric("sensor.level", above="sensor.limit")], None),
    ("template true", {"input_boolean.a": ON}, [template("{{ is_state('input_boolean.a', 'on') }}")],
     True),
    ("template false", {"input_boolean.a": OFF},
     [template("{{ is_state('input_boolean.a', 'on') }}")], False),
    ("template error", {}, [template("{{ states.sensor.nothing.state.foo() }}")], None),
    ("string shorthand template", {"input_boolean.a": ON},
     ["{{ is_state('input_boolean.a', 'on') }}"], True),
    ("time inside", {}, [{"condition": "time", "after": "08:00:00", "before": "17:00:00"}], True),
    ("time outside", {}, [{"condition": "time", "after": "11:00:00", "before": "17:00:00"}],
     False),
    ("time across midnight", {}, [{"condition": "time", "after": "22:00:00",
                                   "before": "06:00:00"}], False),
    ("list is AND: one unknown", {"input_boolean.a": ON},
     [state("input_boolean.a", ON), state("input_boolean.gone", ON)], None),
    ("list is AND: one false decides", {"input_boolean.a": OFF},
     [state("input_boolean.a", ON), state("input_boolean.gone", ON)], False),
    ("and: true and unknown", {"input_boolean.a": ON},
     [{"condition": "and", "conditions": [state("input_boolean.a", ON),
                                          state("input_boolean.gone", ON)]}], None),
    ("or: true decides over unknown", {"input_boolean.a": ON},
     [{"condition": "or", "conditions": [state("input_boolean.gone", ON),
                                         state("input_boolean.a", ON)]}], True),
    ("or: false and unknown", {"input_boolean.a": OFF},
     [{"condition": "or", "conditions": [state("input_boolean.gone", ON),
                                         state("input_boolean.a", ON)]}], None),
    ("or: all false", {"input_boolean.a": OFF, "input_boolean.b": OFF},
     [{"condition": "or", "conditions": [state("input_boolean.a", ON),
                                         state("input_boolean.b", ON)]}], False),
    ("not: false", {"input_boolean.a": OFF},
     [{"condition": "not", "conditions": [state("input_boolean.a", ON)]}], True),
    ("not: true", {"input_boolean.a": ON},
     [{"condition": "not", "conditions": [state("input_boolean.a", ON)]}], False),
    ("not: unknown", {},
     [{"condition": "not", "conditions": [state("input_boolean.gone", ON)]}], None),
    ("not: true decides over unknown", {"input_boolean.a": ON},
     [{"condition": "not", "conditions": [state("input_boolean.gone", ON),
                                          state("input_boolean.a", ON)]}], False),
    ("a disabled condition takes no part", {"input_boolean.a": ON},
     [state("input_boolean.a", ON), {**state("input_boolean.gone", ON), "enabled": False}],
     True),
    ("only disabled conditions", {},
     [{**state("input_boolean.gone", ON), "enabled": False}], True),
]


@pytest.mark.parametrize(("states", "conditions", "expected"),
                         [row[1:] for row in TABLE], ids=[row[0] for row in TABLE])
async def test_tri_state_table(hass: HomeAssistant, probe: Probe, states, conditions,
                               expected) -> None:
    for entity_id, value in states.items():
        if isinstance(value, tuple):
            hass.states.async_set(entity_id, value[0], value[1])
        else:
            hass.states.async_set(entity_id, value)
    answer = await probe.watch(conditions)
    assert answer.value is expected, answer.reason
    if expected is None:
        assert answer.reason


async def test_unknown_reasons_name_the_entity(hass: HomeAssistant, probe: Probe) -> None:
    hass.states.async_set("input_boolean.a", UNAVAILABLE)
    assert (await probe.watch([state("input_boolean.a", ON)])).reason == \
        "input_boolean.a is unavailable"
    probe.adapter.async_stop()
    probe.adapter = ConditionAdapter(hass, lambda: None)
    assert (await probe.watch([state("input_boolean.missing", ON)])).reason == \
        "input_boolean.missing doesn't exist"


async def test_a_state_change_answers_again_and_notifies(hass: HomeAssistant,
                                                         probe: Probe) -> None:
    hass.states.async_set("input_boolean.a", OFF)
    await probe.watch([state("input_boolean.a", ON)])
    assert probe.answer.value is False
    hass.states.async_set("input_boolean.a", ON)
    await hass.async_block_till_done()
    assert probe.answer.value is True
    assert probe.changes == 1
    assert probe.answer.changed == dt_util.as_local(hass.states.get("input_boolean.a").last_updated)
    hass.states.async_set("input_boolean.a", ON, {"friendly_name": "A"})  # attributes only
    await hass.async_block_till_done()
    assert probe.changes == 1
    hass.states.async_set("input_boolean.a", UNAVAILABLE)
    await hass.async_block_till_done()
    assert probe.answer.value is None and probe.changes == 2
    hass.states.async_set("input_boolean.a", ON)
    await hass.async_block_till_done()
    assert probe.answer.value is True and probe.changes == 3


async def test_an_entity_appearing_later_is_picked_up(hass: HomeAssistant, probe: Probe) -> None:
    await probe.watch([state("input_boolean.late", ON)])
    assert probe.answer.value is None
    hass.states.async_set("input_boolean.late", ON)
    await hass.async_block_till_done()
    assert probe.answer.value is True


async def test_first_answer_changed_hint_is_the_entities_last_change(
        hass: HomeAssistant, probe: Probe, freezer) -> None:
    hass.states.async_set("input_boolean.a", ON)
    when = dt_util.as_local(hass.states.get("input_boolean.a").last_changed)
    freezer.tick(timedelta(hours=2))
    answer = await probe.watch([state("input_boolean.a", ON)])
    assert answer.changed == when


async def test_template_with_now_is_looked_at_again(hass: HomeAssistant, probe: Probe,
                                                   freezer) -> None:
    answer = await probe.watch([template("{{ now().hour >= 11 }}")])
    assert answer.value is False and answer.reeval_at is None  # the template tracker handles it
    freezer.tick(timedelta(hours=1, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert probe.answer.value is True
    assert probe.changes == 1


async def test_template_follows_its_entities(hass: HomeAssistant, probe: Probe) -> None:
    hass.states.async_set("sensor.level", "1")
    await probe.watch([template("{{ states('sensor.level') | int > 3 }}")])
    assert probe.answer.value is False
    hass.states.async_set("sensor.level", "7")
    await hass.async_block_till_done()
    assert probe.answer.value is True


async def test_state_for_is_rechecked_when_the_period_ends(hass: HomeAssistant, probe: Probe,
                                                          freezer) -> None:
    hass.states.async_set("sensor.washer", "finished")
    freezer.tick(timedelta(minutes=2))
    answer = await probe.watch([state("sensor.washer", "finished", **{"for": "00:05:00"})])
    assert answer.value is False
    changed_at = hass.states.get("sensor.washer").last_changed
    assert answer.reeval_at == dt_util.as_local(changed_at + timedelta(minutes=5, seconds=1))
    freezer.tick(timedelta(minutes=3, seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert probe.answer.value is True
    assert probe.answer.reeval_at is None
    assert probe.changes == 1


async def test_time_condition_reevaluates_at_its_edges(hass: HomeAssistant, probe: Probe,
                                                      freezer) -> None:
    tz = dt_util.get_default_time_zone()
    answer = await probe.watch([{"condition": "time", "after": "08:00:00",
                                 "before": "10:30:00"}])
    assert answer.value is True
    assert answer.reeval_at == datetime(2026, 12, 15, 10, 30, tzinfo=tz)
    freezer.move_to(dt_util.as_utc(datetime(2026, 12, 15, 10, 30, tzinfo=tz)))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert probe.answer.value is False
    assert probe.answer.reeval_at == datetime(2026, 12, 16, 8, 0, tzinfo=tz)


async def test_time_condition_with_weekdays_looks_again_at_midnight(hass: HomeAssistant,
                                                                   probe: Probe) -> None:
    tz = dt_util.get_default_time_zone()
    answer = await probe.watch([{"condition": "time", "weekday": ["tue"]}])
    assert answer.value is True  # 15 Dec 2026 is a Tuesday
    assert answer.reeval_at == datetime(2026, 12, 16, 0, 0, tzinfo=tz)


@pytest.mark.parametrize("expected_lingering_timers", [True])  # the sun entity's own poll
async def test_sun_condition_ticks_every_minute(hass: HomeAssistant, probe: Probe) -> None:
    assert await async_setup_component(hass, "sun", {})
    await hass.async_block_till_done()
    answer = await probe.watch([{"condition": "sun", "after": "sunrise", "before": "sunset"}])
    assert answer.value in (True, False)
    assert answer.reeval_at == dt_util.now() + timedelta(minutes=1)


async def test_a_condition_that_no_longer_validates_is_unknown_and_reported(
        hass: HomeAssistant, probe: Probe) -> None:
    answer = await probe.watch([{"condition": "state", "state": "on"}])  # no entity
    assert answer.value is None
    assert answer.reason.startswith("doesn't validate")
    assert list(probe.adapter.errors_by_block()) == ["blk"]


async def test_editing_a_condition_starts_it_fresh_and_others_keep_their_answer(
        hass: HomeAssistant, probe: Probe) -> None:
    hass.states.async_set("input_boolean.a", ON)
    first = need([state("input_boolean.a", ON)], "one")
    second = need([state("input_boolean.a", OFF)], "two")
    await probe.adapter.async_set_needs([first, second])
    kept = probe.adapter.answers[first.id]
    edited = need([state("input_boolean.a", ON), state("input_boolean.a", ON)], "two")
    await probe.adapter.async_set_needs([first, edited])
    assert probe.adapter.answers[first.id] is kept
    assert second.id not in probe.adapter.answers
    assert probe.adapter.answers[edited.id].value is True


async def test_validation_for_the_page(hass: HomeAssistant) -> None:
    assert await async_validation_error(hass, [state("input_boolean.a", ON)]) is None
    assert await async_validation_error(hass, [{"condition": "nope"}])
    assert await async_validation_error(hass, [{"condition": "state", "state": "on"}])
    catalogue = Catalogue(TEST_KINDS)
    alert = Alert("a", "A", blocks=(
        BlockConfig("ok", "stub_input", {"when": [state("input_boolean.a", ON)]}),
        BlockConfig("bad", "stub_input", {"when": [{"condition": "numeric_state",
                                                     "entity_id": "sensor.x"}]}),
    ))
    errors = await async_alert_condition_errors(hass, catalogue, alert)
    assert [e.path for e in errors] == ["blocks[1].when"]


@pytest.mark.usefixtures("stub_runtime")
async def test_the_runtime_follows_conditions_and_reports_ones_that_dont_validate(
        hass: HomeAssistant) -> None:
    from .helpers import alert, block, house, setup_entry

    hass.states.async_set("input_boolean.a", OFF)
    options = house(
        alert("a", block("a_in", "stub_input", when=[state("input_boolean.a", ON)])),
        alert("bad", block("b_in", "stub_input", when=[{"condition": "state", "state": "on"}])))
    entry = await setup_entry(hass, options)
    runtime = entry.runtime_data
    assert runtime.view("a").shown.state.value == "off"
    hass.states.async_set("input_boolean.a", ON)
    await hass.async_block_till_done()
    assert runtime.view("a").shown.state.value == "needs_you"
    assert entry.state.name == "LOADED"
    errors = runtime.view("bad").errors
    assert len(errors) == 1 and "condition when doesn't validate" in errors[0]
    assert runtime.view("a").errors == ()
