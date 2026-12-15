"""Runtime state: versioned, round-trips, new alerts start in log only."""

from datetime import UTC, datetime

import pytest

from custom_components.glance_glow.core import state as state_module
from custom_components.glance_glow.core.model import AlertState, Look, LookSet, Mode, Shown
from custom_components.glance_glow.core.state import AlertRuntime, RuntimeState

T0 = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


def test_round_trip() -> None:
    runtime = RuntimeState(alerts={
        "washer_1": AlertRuntime(
            mode=Mode.LIVE, state=AlertState.NEEDS_YOU, since=T0,
            shown=Shown(AlertState.NEEDS_YOU, T0, True, LookSet.single(Look((0, 255, 0)))),
            held_since=T0,
            blocks={"latch_1": {"latched": {"state": "needs_you", "since": T0.isoformat()}}}),
    }).with_lit("light", ["light.indicator_2", "light.indicator_1", "light.indicator_1"])
    assert runtime.lit_targets("light") == ("light.indicator_1", "light.indicator_2")
    data = runtime.to_dict()
    assert data["version"] == 1
    assert RuntimeState.from_dict(data) == runtime


def test_new_alert_starts_in_log_only() -> None:
    runtime = RuntimeState()
    assert runtime.alert("new").mode is Mode.LOG_ONLY
    runtime = runtime.with_mode("new", Mode.LIVE)
    assert runtime.alert("new").mode is Mode.LIVE
    assert runtime.without_alert("new").alerts == {}


def test_empty_and_odd_stored_values() -> None:
    assert RuntimeState.from_dict(None) == RuntimeState()
    odd = RuntimeState.from_dict({"version": 1, "alerts": {"a": {"mode": "warp"}}})
    assert odd.alert("a").mode is Mode.LOG_ONLY


def test_migration_hook(monkeypatch) -> None:
    monkeypatch.setattr(state_module, "RUNTIME_VERSION", 2)
    monkeypatch.setitem(state_module.MIGRATIONS, 1, lambda d: {**d, "alerts": {"a": {"mode": "live"}}})
    assert state_module.migrate({"version": 1})["alerts"] == {"a": {"mode": "live"}}


def test_one_unreadable_alert_keeps_the_others_and_its_mode() -> None:
    runtime = RuntimeState.from_dict({"version": 1, "alerts": {
        "good": {"mode": "live", "state": "running"},
        "bad": {"mode": "live", "state": "boiling"},
        "worse": "not a dict",
    }, "lit": {"light": ["light.indicator_1"], "odd": 5}})
    assert runtime.alert("good").state is AlertState.RUNNING
    assert runtime.alert("bad") == AlertRuntime(mode=Mode.LIVE)
    assert runtime.alert("worse") == AlertRuntime()
    assert runtime.lit == {"light": ("light.indicator_1",)}


def test_a_newer_store_is_read_but_never_overwritten() -> None:
    runtime = RuntimeState.from_dict({"version": 7, "alerts": {"a": {"mode": "live", "x": 1}}})
    assert runtime.version == 7 and not runtime.writable
    assert runtime.alert("a").mode is Mode.LIVE
    with pytest.raises(state_module.NewerStoreError):
        runtime.to_dict()
    assert RuntimeState().writable


def test_a_missing_migration_step_is_a_clear_error(monkeypatch) -> None:
    monkeypatch.setattr(state_module, "RUNTIME_VERSION", 3)
    monkeypatch.setitem(state_module.MIGRATIONS, 1, lambda d: d)
    with pytest.raises(ValueError, match="no migration for runtime state version 2"):
        state_module.migrate({"version": 1})
