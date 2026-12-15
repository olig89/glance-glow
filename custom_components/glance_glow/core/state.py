"""Runtime state: what a restart must remember (stored by the HA layer in a ``Store``).

Per alert: its mode (kept here, not in the options, so changing it never reloads), the state it
showed and since when, the last ``Shown`` (a failing modifier holds it), when a hold began, and
each block's slice under the block's id. For the house: ``lit``, per output kind, the targets
Glance Glow has lit. **The output's driver writes ``lit`` back** (``with_lit``) after its sends
succeed; arbitration turns off every target in ``lit`` that no live alert claims (an alert that
left live or was deleted), and at start-up turns off only those.

Versioned. ``MIGRATIONS`` turns an older layout into the current one step by step; a missing
step is an error. A store written by a **newer** version (after a downgrade) is read as far as it
matches, keeps its version, and is never overwritten: ``writable`` is False and ``to_dict``
refuses (``NewerStoreError``), so the HA layer runs from memory and leaves the newer store intact.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from .model import NEW_ALERT_MODE, AlertState, Mode, Shown, _plain

_LOGGER = logging.getLogger(__name__)

RUNTIME_VERSION = 1

# version n -> a function turning a version-n dict into a version-(n+1) dict.
MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}

Slice = Mapping[str, Any]


class NewerStoreError(ValueError):
    """Saving would overwrite runtime state written by a newer version."""


def _mode(value: Any) -> Mode:
    try:
        return Mode(value)
    except ValueError:
        return NEW_ALERT_MODE


def _time(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


@dataclass(frozen=True)
class AlertRuntime:
    mode: Mode = NEW_ALERT_MODE
    state: AlertState = AlertState.OFF
    since: datetime | None = None
    shown: Shown | None = None
    held_since: datetime | None = None  # a failing modifier holds the alert (age-capped)
    blocks: Mapping[str, Slice] = field(default_factory=dict)

    def slice(self, block_id: str) -> Slice:
        return self.blocks.get(block_id, {})

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value, "state": self.state.value,
            "since": self.since.isoformat() if self.since else None,
            "shown": self.shown.to_dict() if self.shown else None,
            "held_since": self.held_since.isoformat() if self.held_since else None,
            "blocks": {block_id: _plain(s) for block_id, s in self.blocks.items()},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AlertRuntime:
        shown = data.get("shown")
        return cls(
            mode=_mode(data.get("mode", NEW_ALERT_MODE)),
            state=AlertState(data.get("state", AlertState.OFF)),
            since=_time(data.get("since")),
            shown=Shown.from_dict(shown) if shown else None,
            held_since=_time(data.get("held_since")),
            blocks={str(k): _plain(v) for k, v in (data.get("blocks") or {}).items()},
        )

    @classmethod
    def from_dict_or_default(cls, alert_id: str, data: Any) -> AlertRuntime:
        """Never fails: an alert whose stored runtime doesn't parse starts fresh, keeping its mode
        if that much is readable."""
        try:
            return cls.from_dict(data)
        except Exception:  # noqa: BLE001 - one bad alert must not lose the others
            _LOGGER.warning("Stored runtime state of alert %s is unreadable; starting it fresh",
                            alert_id, exc_info=True)
            mode = data.get("mode") if isinstance(data, Mapping) else None
            return cls(mode=_mode(mode) if mode is not None else NEW_ALERT_MODE)


@dataclass(frozen=True)
class RuntimeState:
    alerts: Mapping[str, AlertRuntime] = field(default_factory=dict)
    lit: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # output kind -> targets
    version: int = RUNTIME_VERSION

    @property
    def writable(self) -> bool:
        """False when the store came from a newer version: never overwrite it."""
        return self.version <= RUNTIME_VERSION

    def alert(self, alert_id: str) -> AlertRuntime:
        """An alert's runtime; a new alert starts in log only."""
        return self.alerts.get(alert_id) or AlertRuntime()

    def with_alert(self, alert_id: str, runtime: AlertRuntime) -> RuntimeState:
        return replace(self, alerts={**self.alerts, alert_id: runtime})

    def without_alert(self, alert_id: str) -> RuntimeState:
        return replace(self, alerts={k: v for k, v in self.alerts.items() if k != alert_id})

    def with_mode(self, alert_id: str, mode: Mode) -> RuntimeState:
        return self.with_alert(alert_id, replace(self.alert(alert_id), mode=mode))

    def with_lit(self, output_kind: str, targets: tuple[str, ...] | list[str]) -> RuntimeState:
        """The driver's record of what it has lit, written after successful sends."""
        return replace(self, lit={**self.lit, output_kind: tuple(sorted(set(targets)))})

    def lit_targets(self, output_kind: str) -> tuple[str, ...]:
        return self.lit.get(output_kind, ())

    def to_dict(self) -> dict[str, Any]:
        if not self.writable:
            raise NewerStoreError(
                f"runtime state was written by a newer version (version {self.version}); "
                "not overwriting it")
        return {"version": self.version,
                "alerts": {alert_id: a.to_dict() for alert_id, a in self.alerts.items()},
                "lit": {kind: list(targets) for kind, targets in self.lit.items()}}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> RuntimeState:
        if not data:
            return cls()
        data = migrate(dict(data))
        alerts_data = data.get("alerts")
        alerts = {str(k): AlertRuntime.from_dict_or_default(str(k), v)
                  for k, v in (alerts_data.items() if isinstance(alerts_data, Mapping) else ())}
        lit_data = data.get("lit")
        lit = {str(k): tuple(str(t) for t in v)
               for k, v in (lit_data.items() if isinstance(lit_data, Mapping) else ())
               if isinstance(v, (list, tuple))}
        return cls(alerts=alerts, lit=lit, version=max(int(data["version"]), RUNTIME_VERSION))


def migrate(data: dict[str, Any]) -> dict[str, Any]:
    """Bring stored runtime state up to ``RUNTIME_VERSION`` step by step. A newer version is
    left as it is (read as far as it matches)."""
    version = int(data.get("version", 1))
    while version < RUNTIME_VERSION:
        step = MIGRATIONS.get(version)
        if step is None:
            raise ValueError(f"no migration for runtime state version {version} "
                             f"(to reach {RUNTIME_VERSION})")
        data = step(data)
        version += 1
        data["version"] = version
    data["version"] = version
    return data
