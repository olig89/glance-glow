"""Starting points: ready-made stacks a user picks for a new alert, then edits.

Plain block configs, nothing more: a starting point is never special to the engine. Entities in
them are placeholders to replace (``sensor.appliance_operation_state``); they validate as they
are, so the editor opens on a complete alert. ``alert()`` makes a fresh alert from one, with new
ids for the alert and each block (ids are generated once and never change on a rename).

**Block order matters for presses**: the first reaction that handles a gesture wins, so Chore
due lists Run an action ("I just did it") before Acknowledge.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .model import new_id


@dataclass(frozen=True)
class StartingPoint:
    id: str
    title: str
    description: str
    name: str  # the new alert's default name
    blocks: tuple[Mapping[str, Any], ...]  # {"kind", "settings"}, in order
    looks: Mapping[str, Mapping[str, Any]] | None = None  # state -> look

    def to_dict(self) -> dict[str, Any]:
        """For the page's catalogue: what it is and the stack (without ids)."""
        return {"id": self.id, "title": self.title, "description": self.description,
                "name": self.name, "looks": _plain(self.looks or {}),
                "blocks": [_plain(b) for b in self.blocks]}

    def alert(self, name: str | None = None, alert_id: str | None = None,
              taken: Collection[str] = ()) -> dict[str, Any]:
        """A new alert (as ``Catalogue.parse_alert`` takes it) with fresh ids."""
        name = name or self.name
        block_ids: list[str] = []
        blocks = []
        for config in self.blocks:
            block_id = new_id(config["kind"], block_ids)
            block_ids.append(block_id)
            blocks.append({"id": block_id, "kind": config["kind"],
                           "settings": _plain(config.get("settings") or {})})
        return {"id": alert_id or new_id(name, list(taken)), "name": name,
                "looks": _plain(self.looks or {}), "blocks": blocks}


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _state(entity_id: str, state: str | Sequence[str], **extra: Any) -> dict[str, Any]:
    return {"condition": "state", "entity_id": entity_id,
            "state": state if isinstance(state, str) else list(state), **extra}


LIGHT = {"kind": "light", "settings": {"lights": ["light.indicator_1"]}}
OPERATION = "sensor.appliance_operation_state"

STARTING_POINTS: tuple[StartingPoint, ...] = (
    StartingPoint(
        id="appliance_finished",
        title="Appliance finished",
        description="Needs you when a programme finishes, until the door opens or the machine "
                    "is switched off. A press acknowledges.",
        name="Washing machine",
        looks={"needs_you": {"color": [0, 200, 80], "brightness": 80, "effect": "Pulse",
                             "attention": "flash"}},
        blocks=(
            {"kind": "latch", "settings": {
                "set": [_state(OPERATION, "Finished")],
                "clear": [{"condition": "or", "conditions": [
                    _state("binary_sensor.appliance_door", "on"),
                    _state("switch.appliance_power", "off")]}],
                "state": "needs_you", "reason": "Finished"}},
            {"kind": "acknowledge", "settings": {}},
            LIGHT,
        ),
    ),
    StartingPoint(
        id="appliance_finished_room_light",
        title="Appliance finished on a room light",
        description="As Appliance finished, shown on a room's light through Room Routines "
                    "(0.18.1 or later), which holds it like one of its own Informs and hands "
                    "it back when the alert is acknowledged or clears.",
        name="Washing machine",
        looks={"needs_you": {"color": [0, 200, 80], "brightness": 80, "attention": "flash"}},
        blocks=(
            {"kind": "latch", "settings": {
                "set": [_state(OPERATION, "Finished")],
                "clear": [{"condition": "or", "conditions": [
                    _state("binary_sensor.appliance_door", "on"),
                    _state("switch.appliance_power", "off")]}],
                "state": "needs_you", "reason": "Finished"}},
            {"kind": "acknowledge", "settings": {}},
            {"kind": "room_routines_light", "settings": {"lights": ["light.example_shelf"]}},
        ),
    ),
    StartingPoint(
        id="appliance_status",
        title="Appliance status",
        description="Scheduled, running and finished from an appliance's operation state; "
                    "finished shows until the door opens.",
        name="Dishwasher",
        blocks=(
            {"kind": "entity_state", "settings": {
                "when": [_state(OPERATION, "DelayedStart")], "state": "scheduled",
                "reason": "Delayed start"}},
            {"kind": "entity_state", "settings": {
                "when": [_state(OPERATION, "Run")], "state": "running", "reason": "Running"}},
            {"kind": "entity_state", "settings": {
                "when": [_state(OPERATION, "Finished"),
                         _state("binary_sensor.appliance_door", "off")],
                "state": "needs_you", "reason": "Finished"}},
            LIGHT,
        ),
    ),
    StartingPoint(
        id="calendar_day",
        title="Calendar day",
        description="Heads up from the evening before a calendar event (the bins), one colour "
                    "per kind; clears mid-morning or when acknowledged.",
        name="Bins",
        blocks=(
            {"kind": "calendar", "settings": {
                "calendar": "calendar.waste_collection",
                "kinds": [
                    {"pattern": "Paper", "name": "Paper",
                     "look": {"color": [0, 90, 255], "brightness": 60}},
                    {"pattern": "Bio", "name": "Bio",
                     "look": {"color": [120, 70, 20], "brightness": 60}},
                    {"pattern": "Mixed", "name": "Mixed",
                     "look": {"color": [160, 160, 160], "brightness": 60}},
                ],
                "days_before": 1, "show_at": "18:00:00", "backstop": "10:00:00",
                "state": "heads_up"}},
            {"kind": "acknowledge", "settings": {}},
            LIGHT,
        ),
    ),
    StartingPoint(
        id="chore_due",
        title="Chore due",
        description="Heads up on the day a chore is due, needs you once overdue. A press runs "
                    "the chore's own \"done\" (so the reminder clears at its source); a long "
                    "press acknowledges.",
        name="Plants",
        blocks=(
            {"kind": "entity_state", "settings": {
                "when": [_state("sensor.chore_days_until_due", "0")],
                "state": "heads_up", "reason": "Due today"}},
            {"kind": "entity_state", "settings": {
                "when": [_state("binary_sensor.chore_overdue", "on")],
                "state": "needs_you", "reason": "Overdue"}},
            {"kind": "run_action", "settings": {
                "action": [{"action": "button.press",
                            "target": {"entity_id": "button.chore_done"}}],
                "states": ["heads_up", "needs_you"], "gestures": ["press"]}},
            {"kind": "acknowledge", "settings": {"gestures": ["long_press"]}},
            LIGHT,
        ),
    ),
)

_BY_ID = {point.id: point for point in STARTING_POINTS}


def starting_points() -> list[dict[str, Any]]:
    """Every starting point, for the page's catalogue."""
    return [point.to_dict() for point in STARTING_POINTS]


def get(point_id: str) -> StartingPoint | None:
    return _BY_ID.get(point_id)
