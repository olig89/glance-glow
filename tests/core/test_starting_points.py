"""GG-06b: every starting point is a valid alert made of real blocks, and works in the engine."""

from __future__ import annotations

from datetime import datetime

import pytest

from custom_components.glance_glow.core.catalogue import Catalogue, discover_kinds
from custom_components.glance_glow.core.engine import Engine, EngineInput
from custom_components.glance_glow.core.model import House
from custom_components.glance_glow.core.starting_points import (
    STARTING_POINTS,
    StartingPoint,
    get,
    starting_points,
)
from custom_components.glance_glow.core.state import RuntimeState

from .test_engine import TZ

CATALOGUE = Catalogue(discover_kinds())


@pytest.mark.parametrize("point", STARTING_POINTS, ids=lambda p: p.id)
def test_each_validates_through_parse_alert(point: StartingPoint) -> None:
    raw = point.alert()
    alert, errors = CATALOGUE.parse_alert(raw)
    assert errors == []
    assert alert.name == point.name
    assert [b.kind for b in alert.blocks] == [b["kind"] for b in point.blocks]
    assert all(b.kind in CATALOGUE for b in alert.blocks)
    # It runs: no block errors on a first evaluation with nothing known yet.
    result = Engine(CATALOGUE).evaluate(House(alerts=(alert,)), EngineInput(
        now=datetime(2026, 12, 1, 12, 0, tzinfo=TZ), tz=TZ, runtime=RuntimeState()))
    assert result.alerts[alert.id].errors == ()


def test_fresh_ids_each_time() -> None:
    point = get("appliance_finished")
    first, second = point.alert(), point.alert(name="Tumble dryer", taken=["x"])
    assert first["id"] != second["id"] and second["id"].startswith("tumble_dryer_")
    ids = [b["id"] for b in first["blocks"]]
    assert len(set(ids)) == len(ids) and ids[0].startswith("latch_")
    assert {b["id"] for b in first["blocks"]}.isdisjoint(b["id"] for b in second["blocks"])
    assert point.alert(alert_id="given")["id"] == "given"
    # The template itself is never changed by making an alert from it.
    first["blocks"][0]["settings"]["state"] = "heads_up"
    assert point.blocks[0]["settings"]["state"] == "needs_you"


def test_listing_for_the_page() -> None:
    listing = starting_points()
    assert [p["id"] for p in listing] == ["appliance_finished", "appliance_finished_room_light",
                                          "appliance_status", "calendar_day", "chore_due"]
    assert all(p["title"] and p["description"] and p["blocks"] for p in listing)
    assert all("id" not in b for p in listing for b in p["blocks"])
    assert get("nope") is None


def test_chore_due_runs_its_action_before_acknowledging() -> None:
    kinds = [b["kind"] for b in get("chore_due").blocks]
    assert kinds.index("run_action") < kinds.index("acknowledge")
