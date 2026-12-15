"""Round trips and small rules of the shared model."""

from datetime import UTC, date, datetime

import pytest

from custom_components.glance_glow.core.model import (
    DEFAULT_LOOKS,
    Alert,
    AlertState,
    BlockConfig,
    CalendarEvent,
    Hold,
    House,
    Look,
    LookSet,
    Mode,
    RunAction,
    Shown,
    new_id,
    slugify,
)

T0 = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


def test_states_ordered_by_urgency() -> None:
    order = [AlertState.OFF, AlertState.SCHEDULED, AlertState.RUNNING, AlertState.HEADS_UP,
             AlertState.NEEDS_YOU]
    assert sorted(AlertState, key=lambda s: s.urgency) == order
    assert [s.value for s in order] == ["off", "scheduled", "running", "heads_up", "needs_you"]


def test_modes() -> None:
    assert [m.value for m in Mode] == ["off", "log_only", "live"]


def test_look_round_trip_and_caps() -> None:
    look = Look((10, 20, 30), 80, "pulse", "flash")
    assert Look.from_dict(look.to_dict()) == look
    assert look.capped(20).brightness == 20
    assert look.capped(90) is look
    assert look.capped(None) is look
    assert look.scaled(0.5).brightness == 40
    assert Look.from_dict({"color": [1, 2, 3]}) == Look((1, 2, 3))


def test_lookset_caps_every_look() -> None:
    looks = LookSet((Look((255, 0, 0), 100), Look((0, 0, 255), 30)), period=2)
    capped = looks.capped(25)
    assert [lk.brightness for lk in capped.looks] == [25, 25]
    assert LookSet.from_dict(looks.to_dict()) == looks
    with pytest.raises(ValueError):
        LookSet(())


def test_shown_round_trip_and_effective_looks() -> None:
    shown = Shown(AlertState.NEEDS_YOU, T0, True,
                  LookSet((Look((0, 255, 0), 90), Look((0, 0, 255), 60))), 40,
                  (Hold("snooze_1", "snooze", T0),), "Washing done", "occ-1", "latch_1")
    assert Shown.from_dict(shown.to_dict()) == shown
    assert [lk.brightness for lk in shown.effective_looks.looks] == [40, 40]
    assert Shown.from_dict(Shown.off(None).to_dict()) == Shown.off(None)
    assert Shown.off(T0).effective_looks is None
    hidden = Shown(AlertState.NEEDS_YOU, T0, False, shown.looks)
    assert hidden.effective_looks is None


def test_alert_and_house_round_trip() -> None:
    alert = Alert(
        id="dishwasher_a1b2c3", name="Dishwasher",
        looks={AlertState.NEEDS_YOU: Look((0, 255, 0), 100, "pulse")},
        blocks=(BlockConfig("entity_state_1", "entity_state", {"state": "running"}),
                BlockConfig("future_9", "from_a_newer_version", {"anything": [1, {"x": 2}]})),
        button="event.dishwasher_button",
    )
    house = House(alerts=(alert,), house_blocks=(BlockConfig("night_1", "night", {}),),
                  default_snooze_minutes=45)
    assert House.from_dict(house.to_dict()) == house
    assert house.alert("dishwasher_a1b2c3") is alert
    assert house.alert("nope") is None
    assert House.from_dict({}) == House()


def test_alert_looks_fall_back_to_defaults() -> None:
    alert = Alert("a", "A", looks={AlertState.RUNNING: Look((1, 1, 1))})
    assert alert.look_for(AlertState.RUNNING) == Look((1, 1, 1))
    assert alert.look_for(AlertState.HEADS_UP) == DEFAULT_LOOKS[AlertState.HEADS_UP]
    assert alert.look_for(AlertState.OFF) is None


def test_block_config_settings_are_copied() -> None:
    settings = {"kinds": [{"pattern": "Paper"}]}
    block = BlockConfig.from_dict({"id": "b", "kind": "calendar", "settings": settings})
    settings["kinds"][0]["pattern"] = "changed"
    assert block.settings["kinds"][0]["pattern"] == "Paper"


def test_ids_are_slug_plus_suffix() -> None:
    first = new_id("Washing machine!")
    assert first.startswith("washing_machine_") and len(first) == len("washing_machine_") + 6
    assert new_id("Washing machine!") != first
    assert slugify("  ") == "item"
    assert slugify("Ääh") == "h"


def test_effects_and_events() -> None:
    effect = RunAction(alert_id="a", block_id="b", actions=({"action": "script.turn_on"},))
    assert effect.dry_run is False
    event = CalendarEvent("Paper", date(2026, 12, 2), date(2026, 12, 3), all_day=True)
    assert event.all_day


# --- GG-26a1: attention on looks -------------------------------------------------------------


@pytest.mark.parametrize(("stored", "attention"), [
    ({"color": [1, 2, 3]}, "none"),  # 0.1, flash missing
    ({"color": [1, 2, 3], "flash": False}, "none"),
    ({"color": [1, 2, 3], "flash": True}, "flash"),
    ({"color": [1, 2, 3], "flash": False, "attention": "brighten"}, "brighten"),
    ({"color": [1, 2, 3], "flash": False, "attention": "default"}, "default"),
    ({"color": [1, 2, 3], "flash": True, "attention": "none"}, "none"),  # attention wins
    ({"color": [1, 2, 3], "flash": True, "attention": "sparkle"}, "flash"),  # a newer value
])
def test_look_attention_migrates_from_flash(stored, attention) -> None:
    assert Look.from_dict(stored).attention == attention


def test_look_attention_defaults_to_none() -> None:
    assert Look((1, 2, 3)).attention == "none"
    assert all(look.attention == "none" for look in DEFAULT_LOOKS.values())


@pytest.mark.parametrize("attention", ["none", "flash", "brighten", "default"])
def test_look_writes_flash_for_a_downgrade(attention) -> None:
    look = Look((1, 2, 3), 50, None, attention)
    stored = look.to_dict()
    assert stored["attention"] == attention
    assert stored["flash"] is (attention == "flash")  # what 0.1 reads
    assert Look.from_dict(stored) == look


def test_an_old_alert_round_trips_with_its_flash() -> None:
    old = {"id": "a_1", "name": "A", "looks": {
        "needs_you": {"color": [255, 0, 0], "brightness": 100, "effect": None, "flash": True},
        "heads_up": {"color": [255, 140, 0], "brightness": 60, "effect": None, "flash": False}},
        "blocks": [], "button": None}
    alert = Alert.from_dict(old)
    assert alert.looks[AlertState.NEEDS_YOU].attention == "flash"
    assert alert.looks[AlertState.HEADS_UP].attention == "none"
    stored = alert.to_dict()["looks"]
    assert stored["needs_you"]["flash"] is True and stored["heads_up"]["flash"] is False
