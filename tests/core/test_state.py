"""Runtime state: versioned, round-trips, new alerts start in log only."""

from datetime import UTC, datetime

from custom_components.glance_glow.core import state as state_module
from custom_components.glance_glow.core.model import AlertState, Look, LookSet, Mode, Shown
from custom_components.glance_glow.core.state import AlertRuntime, RuntimeState

T0 = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


def test_round_trip() -> None:
    runtime = RuntimeState(alerts={
        "washer_1": AlertRuntime(
            mode=Mode.LIVE, state=AlertState.NEEDS_YOU, since=T0,
            shown=Shown(AlertState.NEEDS_YOU, T0, True, LookSet.single(Look((0, 255, 0)))),
            lit=("light.indicator_1",),
            blocks={"latch_1": {"latched": {"state": "needs_you", "since": T0.isoformat()}}}),
    })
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
