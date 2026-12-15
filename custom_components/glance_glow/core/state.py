"""Runtime state: what a restart must remember (stored by the HA layer in a ``Store``).

Per alert: its mode (kept here, not in the options, so changing it never reloads), the state it
showed and since when, the last ``Shown`` (a failing modifier holds it), the lights Glance Glow
had lit (the start-up rule turns off only those), and each block's slice under the block's id.
Versioned; ``MIGRATIONS`` turns an older layout into the current one step by step.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from .model import NEW_ALERT_MODE, AlertState, Mode, Shown, _plain

RUNTIME_VERSION = 1

# version n -> a function turning a version-n dict into a version-(n+1) dict.
MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}

Slice = Mapping[str, Any]


@dataclass(frozen=True)
class AlertRuntime:
    mode: Mode = NEW_ALERT_MODE
    state: AlertState = AlertState.OFF
    since: datetime | None = None
    shown: Shown | None = None
    lit: tuple[str, ...] = ()
    blocks: Mapping[str, Slice] = field(default_factory=dict)

    def slice(self, block_id: str) -> Slice:
        return self.blocks.get(block_id, {})

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.value, "state": self.state.value,
            "since": self.since.isoformat() if self.since else None,
            "shown": self.shown.to_dict() if self.shown else None,
            "lit": list(self.lit),
            "blocks": {block_id: _plain(s) for block_id, s in self.blocks.items()},
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> AlertRuntime:
        try:
            mode = Mode(data.get("mode", NEW_ALERT_MODE))
        except ValueError:
            mode = NEW_ALERT_MODE
        since = data.get("since")
        shown = data.get("shown")
        return cls(
            mode=mode, state=AlertState(data.get("state", AlertState.OFF)),
            since=datetime.fromisoformat(since) if since else None,
            shown=Shown.from_dict(shown) if shown else None,
            lit=tuple(data.get("lit", ())),
            blocks={str(k): _plain(v) for k, v in (data.get("blocks") or {}).items()},
        )


@dataclass(frozen=True)
class RuntimeState:
    alerts: Mapping[str, AlertRuntime] = field(default_factory=dict)
    version: int = RUNTIME_VERSION

    def alert(self, alert_id: str) -> AlertRuntime:
        """An alert's runtime; a new alert starts in log only."""
        return self.alerts.get(alert_id) or AlertRuntime()

    def with_alert(self, alert_id: str, runtime: AlertRuntime) -> RuntimeState:
        return replace(self, alerts={**self.alerts, alert_id: runtime})

    def without_alert(self, alert_id: str) -> RuntimeState:
        return replace(self, alerts={k: v for k, v in self.alerts.items() if k != alert_id})

    def with_mode(self, alert_id: str, mode: Mode) -> RuntimeState:
        return self.with_alert(alert_id, replace(self.alert(alert_id), mode=mode))

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version,
                "alerts": {alert_id: a.to_dict() for alert_id, a in self.alerts.items()}}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> RuntimeState:
        if not data:
            return cls()
        data = migrate(dict(data))
        return cls(alerts={str(k): AlertRuntime.from_dict(v)
                           for k, v in (data.get("alerts") or {}).items()})


def migrate(data: dict[str, Any]) -> dict[str, Any]:
    """Bring stored runtime state up to ``RUNTIME_VERSION``. A newer layout (after a downgrade) is
    read as far as it matches; unknown keys are ignored."""
    version = int(data.get("version", 1))
    while version < RUNTIME_VERSION:
        data = MIGRATIONS[version](data)
        version += 1
        data["version"] = version
    return data
