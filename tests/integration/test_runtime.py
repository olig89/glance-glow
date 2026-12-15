"""GG-07a: the runtime, its store, options without a reload, and effects."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.glance_glow import runtime as runtime_module
from custom_components.glance_glow.const import DOMAIN, EVENT_LOGBOOK, STORE_KEY, unique_id
from custom_components.glance_glow.core.model import AlertState, Mode
from custom_components.glance_glow.core.state import AlertRuntime, RuntimeState
from custom_components.glance_glow.runtime import GlanceGlowRuntime

from .helpers import (
    RecordingDriver,
    alert,
    answer,
    block,
    cond,
    house,
    setup_entry,
    stored,
)


async def setup_entry_failing(hass: HomeAssistant, options: dict) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, title="Glance Glow", data={}, options=options)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry

pytestmark = pytest.mark.usefixtures("stub_runtime")

WASHER_SET = cond("binary_sensor.washer_finished")
A_WHEN = cond("input_boolean.a")
B_WHEN = cond("input_boolean.b")


def washer_house() -> dict:
    return house(alert("washer",
                       block("latch", "stub_latch", set=WASHER_SET),
                       block("light", "flash_light", lights=["light.indicator_1"])))


def two_alerts(b_name: str = "b") -> dict:
    return house(
        alert("a", block("a_in", "stub_input", when=A_WHEN),
              block("a_light", "flash_light", lights=["light.indicator_1"])),
        alert("b", block("b_in", "stub_input", when=B_WHEN, state="heads_up"),
              block("b_light", "flash_light", lights=["light.indicator_2"]), name=b_name))


def live(*alert_ids: str) -> RuntimeState:
    return RuntimeState(alerts={a: AlertRuntime(mode=Mode.LIVE) for a in alert_ids})


async def test_restore_then_adapters_then_a_restart_evaluation_with_catch_up(
        hass: HomeAssistant, hass_storage, monkeypatch) -> None:
    # Stored: the washer is live, its latch saw "finished" false before the restart.
    state = live("washer").with_alert("washer", AlertRuntime(
        mode=Mode.LIVE, blocks={"latch": {"latched": None, "last_set": False}}))
    stored(hass_storage, state)
    order: list[str] = []

    async def start_adapters(self: GlanceGlowRuntime) -> None:
        # Restored before the adapters start: the mode and the latch's last answer are there.
        assert self.state.alert("washer").mode is Mode.LIVE
        order.append("adapters")
        self.conditions.update(answer("latch", "set", WASHER_SET, True))

    real_evaluate = GlanceGlowRuntime._async_evaluate_locked

    async def evaluate(self: GlanceGlowRuntime, press):
        order.append("evaluate")
        return await real_evaluate(self, press)

    monkeypatch.setattr(GlanceGlowRuntime, "_async_start_adapters", start_adapters)
    monkeypatch.setattr(GlanceGlowRuntime, "_async_evaluate_locked", evaluate)

    entry = await setup_entry(hass, washer_house())
    runtime: GlanceGlowRuntime = entry.runtime_data

    assert order[:2] == ["adapters", "evaluate"]
    # Catch-up: the washing finished while Home Assistant was down.
    assert runtime.view("washer").shown.state is AlertState.NEEDS_YOU
    driver = RecordingDriver.instances[0]
    assert driver.sends == [("light.indicator_1", driver.sends[0][1], False, True)]  # no flash
    assert runtime.state.lit_targets("light") == ("light.indicator_1",)


async def test_a_state_that_is_the_same_after_a_restart_keeps_its_since(
        hass: HomeAssistant, hass_storage, freezer, monkeypatch) -> None:
    async def start_adapters(self: GlanceGlowRuntime) -> None:
        self.conditions.update(answer("a_in", "when", A_WHEN, True))

    monkeypatch.setattr(GlanceGlowRuntime, "_async_start_adapters", start_adapters)
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    await runtime.async_set_mode("a", Mode.LIVE)
    runtime.conditions.update(answer("a_in", "when", A_WHEN, True))
    await runtime.async_evaluate()
    since = runtime.view("a").shown.since
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    freezer.tick(timedelta(minutes=30))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    runtime = entry.runtime_data
    assert runtime.view("a").shown.since == since
    assert runtime.state.alert("a").mode is Mode.LIVE


async def test_saving_alert_b_does_not_flash_or_resend_alert_a(
        hass: HomeAssistant, hass_storage) -> None:
    stored(hass_storage, live("a", "b"))
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    runtime.conditions.update(answer("a_in", "when", A_WHEN, True))
    await runtime.async_evaluate()
    driver = RecordingDriver.instances[0]
    assert [s for s in driver.sends if s[0] == "light.indicator_1"][-1][2] is True  # flashed once
    sends_before = len(driver.sends)

    hass.config_entries.async_update_entry(entry, options=two_alerts(b_name="b renamed"))
    await hass.async_block_till_done()

    assert entry.runtime_data is runtime  # not reloaded
    assert runtime.house.alert("b").name == "b renamed"
    assert RecordingDriver.instances == [driver]  # the same driver, its cache kept
    assert driver.sends[sends_before:] == []
    assert runtime.view("a").shown.state is AlertState.NEEDS_YOU


async def test_adding_an_alert_reloads_with_restart_rules(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass, house(alert("a", block("a_in", "stub_input", when=A_WHEN))))
    runtime = entry.runtime_data
    hass.config_entries.async_update_entry(entry, options=two_alerts())
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is not runtime
    assert entry.runtime_data.state.alert("b").mode is Mode.LOG_ONLY  # new alerts: log only
    assert RecordingDriver.instances[-1].applies[0] is True  # the first evaluation: a restart


async def test_removing_an_alert_removes_its_state_device_and_entities(
        hass: HomeAssistant, hass_storage, caplog) -> None:
    stored(hass_storage, live("a", "b"))
    entry = await setup_entry(hass, two_alerts())
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    device = dev_reg.async_get_or_create(config_entry_id=entry.entry_id,
                                         identifiers={(DOMAIN, "b")}, name="b")
    keep = dev_reg.async_get_or_create(config_entry_id=entry.entry_id,
                                       identifiers={(DOMAIN, "a")}, name="a")
    entity = ent_reg.async_get_or_create("sensor", DOMAIN, unique_id("b", "state"),
                                         config_entry=entry, device_id=device.id)
    kept_entity = ent_reg.async_get_or_create("sensor", DOMAIN, unique_id("a", "state"),
                                              config_entry=entry, device_id=keep.id)

    hass.config_entries.async_update_entry(
        entry, options=house(two_alerts()["alerts"][0]))
    await hass.async_block_till_done()

    runtime: GlanceGlowRuntime = entry.runtime_data
    assert "b" not in runtime.state.alerts
    assert dev_reg.async_get(device.id) is None
    assert ent_reg.async_get(entity.entity_id) is None
    assert dev_reg.async_get(keep.id) is not None
    assert ent_reg.async_get(kept_entity.entity_id) is not None
    assert "async_update_device" not in caplog.text  # removed, not detached (deprecated)

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert set(hass_storage[STORE_KEY]["data"]["alerts"]) == {"a"}


async def test_removing_a_block_removes_its_slice(hass: HomeAssistant, hass_storage) -> None:
    stored(hass_storage, live("washer").with_alert("washer", AlertRuntime(
        mode=Mode.LIVE, blocks={"latch": {"latched": None, "last_set": False}})))
    entry = await setup_entry(hass, washer_house())
    options = washer_house()
    options["alerts"][0]["blocks"] = options["alerts"][0]["blocks"][1:]
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    assert "latch" not in entry.runtime_data.state.alert("washer").blocks


async def test_runtime_state_is_saved_debounced_and_on_unload(
        hass: HomeAssistant, hass_storage, freezer) -> None:
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    await runtime.async_set_mode("a", Mode.LIVE)
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass_storage[STORE_KEY]["data"]["alerts"]["a"]["mode"] == "live"

    await runtime.async_set_mode("a", Mode.OFF)
    assert await hass.config_entries.async_unload(entry.entry_id)  # saved at once on unload
    assert hass_storage[STORE_KEY]["data"]["alerts"]["a"]["mode"] == "off"


async def test_a_newer_store_is_never_overwritten(hass: HomeAssistant, hass_storage,
                                                  freezer) -> None:
    newer = {"version": 2, "alerts": {"a": {"mode": "live"}}, "lit": {}, "future": True}
    stored(hass_storage, newer)
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    assert runtime.state.alert("a").mode is Mode.LIVE  # read as far as it matches
    await runtime.async_set_mode("a", Mode.OFF)
    freezer.tick(timedelta(seconds=5))
    async_fire_time_changed(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass_storage[STORE_KEY]["data"] == newer


async def test_changes_trigger_one_evaluation_and_timers_run_it(
        hass: HomeAssistant, freezer, monkeypatch) -> None:
    entry = await setup_entry(hass, house(alert("t", block("tick", "stub_ticker", minutes=10))))
    runtime: GlanceGlowRuntime = entry.runtime_data
    count = 0
    real = runtime.engine.evaluate

    def counting(*args, **kwargs):
        nonlocal count
        count += 1
        return real(*args, **kwargs)

    monkeypatch.setattr(runtime.engine, "evaluate", counting)
    runtime.async_request_evaluation()
    runtime.async_request_evaluation()
    await hass.async_block_till_done()
    assert count == 1  # requests share one evaluation

    freezer.tick(timedelta(minutes=10, seconds=1))  # the block's next run
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert count == 2

    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(timedelta(minutes=30))  # next runs and the backstop are cancelled
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert count == 2


async def test_the_backstop_evaluates_every_15_minutes(hass: HomeAssistant, freezer,
                                                       monkeypatch) -> None:
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    calls = []
    monkeypatch.setattr(runtime, "async_request_evaluation", lambda: calls.append(1))
    freezer.tick(timedelta(minutes=15, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert calls


def press_house(action: list[dict]) -> dict:
    return house(alert("dish", block("in", "stub_input", when=A_WHEN),
                       block("run", "stub_run_action", action=action),
                       block("light", "flash_light", lights=["light.indicator_1"])))


async def test_an_action_error_lands_on_the_view_and_in_the_logbook(
        hass: HomeAssistant, hass_storage) -> None:
    stored(hass_storage, live("dish"))
    entry = await setup_entry(hass, press_house([{"action": "script.missing"}]))
    runtime: GlanceGlowRuntime = entry.runtime_data
    events = async_capture_events(hass, EVENT_LOGBOOK)
    result = await runtime.async_press("dish", "press")
    await hass.async_block_till_done()
    assert result.press_handled is True
    error = runtime.view("dish").last_action_error
    assert error and "script.missing failed" in error
    assert any(e.data["kind"] == "action" and "failed" in e.data["message"] for e in events)
    assert entry.state is ConfigEntryState.LOADED  # never raised


async def test_an_action_runs_and_clears_the_last_error(hass: HomeAssistant,
                                                        hass_storage) -> None:
    stored(hass_storage, live("dish"))
    calls = async_mock_service(hass, "test", "done")
    entry = await setup_entry(hass, press_house([{"action": "test.done",
                                                  "data": {"what": "dishes"}}]))
    runtime: GlanceGlowRuntime = entry.runtime_data
    runtime._extra_for("dish").last_action_error = "old"
    await runtime.async_press("dish", "press")
    await hass.async_block_till_done()
    assert [c.data for c in calls] == [{"what": "dishes"}]
    assert runtime.view("dish").last_action_error is None


async def test_log_only_logs_an_action_and_runs_nothing(hass: HomeAssistant) -> None:
    calls = async_mock_service(hass, "test", "done")
    entry = await setup_entry(hass, press_house([{"action": "test.done"}]))
    runtime: GlanceGlowRuntime = entry.runtime_data
    events = async_capture_events(hass, EVENT_LOGBOOK)
    await runtime.async_press("dish", "press")
    await hass.async_block_till_done()
    assert calls == []
    assert any(e.data["message"] == "would run test.done" for e in events)
    assert RecordingDriver.instances[0].sends == []  # log only never takes a light


async def test_mode_changes_apply_without_a_reload(hass: HomeAssistant) -> None:
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    runtime.conditions.update(answer("a_in", "when", A_WHEN, True))
    changed: list[frozenset[str]] = []
    runtime.async_add_listener(changed.append)
    await runtime.async_set_mode("a", Mode.LIVE)
    driver = RecordingDriver.instances[0]
    assert driver.sends[-1][0] == "light.indicator_1" and driver.sends[-1][1] is not None
    assert changed[-1] == frozenset({"a"})
    await runtime.async_set_mode("a", Mode.LOG_ONLY)
    assert driver.sends[-1] == ("light.indicator_1", None, False, False)  # released, turned off
    assert runtime.state.lit_targets("light") == ()
    assert entry.runtime_data is runtime


async def test_a_test_override_shows_for_ten_seconds(hass: HomeAssistant, freezer) -> None:
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    await runtime.async_test("b", AlertState.NEEDS_YOU)
    driver = RecordingDriver.instances[0]
    assert driver.sends[-1][0] == "light.indicator_2" and driver.sends[-1][1] is not None
    freezer.tick(timedelta(seconds=11))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert driver.sends[-1] == ("light.indicator_2", None, False, False)


async def test_a_flash_effect_goes_to_the_driver(hass: HomeAssistant, hass_storage,
                                                 monkeypatch) -> None:
    from custom_components.glance_glow.core.model import Flash

    stored(hass_storage, live("a", "b"))
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    runtime.conditions.update(answer("a_in", "when", A_WHEN, True))
    real = runtime.engine.evaluate

    def with_flash(house, inp):
        result = real(house, inp)
        from dataclasses import replace
        return replace(result, effects=(*result.effects, Flash(alert_id="a"),
                                        Flash(alert_id="b", dry_run=True)))

    monkeypatch.setattr(runtime.engine, "evaluate", with_flash)
    await runtime.async_evaluate()
    await hass.async_block_till_done()
    assert RecordingDriver.instances[0].flashes == [["light.indicator_1"]]


async def test_block_errors_are_logged_once(hass: HomeAssistant, caplog) -> None:
    entry = await setup_entry(hass, house(alert("x", block("bad", "stub_broken_input"))))
    runtime: GlanceGlowRuntime = entry.runtime_data
    await runtime.async_evaluate()
    await runtime.async_evaluate()
    assert caplog.text.count("stub_broken_input (bad) failed") == 1
    assert runtime.view("x").errors


async def test_options_that_do_not_parse_skip_only_that_alert(hass: HomeAssistant) -> None:
    options = two_alerts()
    options["alerts"].append({"id": "broken", "looks": {"nope": {}}})
    entry = await setup_entry(hass, options)
    assert entry.state is ConfigEntryState.LOADED
    assert [a.id for a in entry.runtime_data.house.alerts] == ["a", "b"]


def test_now_is_aware_and_local() -> None:
    assert runtime_module.now().tzinfo is not None


async def test_an_evaluation_that_changes_nothing_is_not_saved(hass: HomeAssistant,
                                                              monkeypatch) -> None:
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    saves: list[object] = []
    monkeypatch.setattr(runtime._store, "async_delay_save",
                        lambda *args, **kwargs: saves.append(args))
    await runtime.async_evaluate()
    await runtime.async_evaluate()
    assert saves == []
    hass.states.async_set("input_boolean.a", "on")  # not a condition the stub reads: no change
    await runtime.async_set_mode("a", Mode.LIVE)  # a change: saved once
    assert len(saves) == 1
    await runtime.async_evaluate()
    assert len(saves) == 1


async def test_a_failed_start_stops_what_it_started(hass: HomeAssistant, monkeypatch) -> None:
    async def broken(self: GlanceGlowRuntime) -> None:
        raise RuntimeError("adapter trouble")

    monkeypatch.setattr(GlanceGlowRuntime, "_async_start_adapters", broken)
    entry = await setup_entry_failing(hass, two_alerts())
    assert entry.state is ConfigEntryState.SETUP_ERROR
    runtime: GlanceGlowRuntime = entry.runtime_data
    assert runtime._stopped
    assert all(driver.stopped for driver in RecordingDriver.instances)
    assert runtime._unsubs == []


async def test_options_are_applied_under_the_lock(hass: HomeAssistant, monkeypatch) -> None:
    entry = await setup_entry(hass, two_alerts())
    runtime: GlanceGlowRuntime = entry.runtime_data
    seen: list[bool] = []
    real = GlanceGlowRuntime._async_update_adapters

    async def update(self: GlanceGlowRuntime) -> None:
        seen.append(self._lock.locked())
        await real(self)

    monkeypatch.setattr(GlanceGlowRuntime, "_async_update_adapters", update)
    hass.config_entries.async_update_entry(entry, options=two_alerts("renamed"))
    await hass.async_block_till_done()
    assert seen == [True]
    assert runtime.house.alert("b").name == "renamed"


async def test_scripts_are_pruned_by_action_key(hass: HomeAssistant) -> None:
    from custom_components.glance_glow.effects import ActionRunner, action_key

    async_mock_service(hass, "test", "one")
    async_mock_service(hass, "test", "two")
    runner = ActionRunner(hass)
    one, two = [{"action": "test.one"}], [{"action": "test.two"}]
    await runner.async_run("run", one, "a")
    await runner.async_run("run", two, "a")
    assert set(runner._scripts) == {action_key("run", one), action_key("run", two)}
    await runner.async_prune({action_key("run", two)})  # the block's action was edited
    assert set(runner._scripts) == {action_key("run", two)}
    await runner.async_stop()
    assert runner._scripts == {}
