"""Field types: validation with paths, stored values, ha-form serialisation, conditions."""

import pytest

from custom_components.glance_glow.core.schema import (
    ACTION,
    BOOLEAN,
    COLOR,
    CONDITION,
    DRAWABLE_SELECTORS,
    DURATION,
    ENTITY,
    FIELD_TYPES,
    LOOK,
    LOOK_FIELDS,
    NUMBER,
    OBJECTS,
    SELECT,
    STATE,
    TEXT,
    TIME,
    Field,
    Option,
    check_schema,
    condition_id,
    example_settings,
    iter_conditions,
    normalise,
    normalise_duration,
    normalise_look,
    normalise_time,
    selectors_used,
    to_ha_form,
    value_at,
)

KINDS = Field("kinds", OBJECTS, "Kinds", label_field="name", description_field="pattern", fields=(
    Field("pattern", TEXT, "Title pattern", required=True),
    Field("name", TEXT, "Name"),
    Field("look", LOOK, "Look"),
    Field("only_if", CONDITION, "Only if"),
))

EVERY_TYPE = (
    Field("entity", ENTITY, domains=("sensor", "binary_sensor")),
    Field("entities", ENTITY, multiple=True),
    Field("state", STATE, entity_field="entity"),
    Field("pattern", TEXT),
    Field("level", NUMBER, minimum=0, maximum=10, integer=True),
    Field("enabled", BOOLEAN),
    Field("state_to", SELECT, options=(Option("heads_up", "Heads up"), Option("needs_you", "Needs you"))),
    Field("states", SELECT, multiple=True, options=(Option("heads_up", ""), Option("needs_you", ""))),
    Field("at", TIME),
    Field("timeout", DURATION),
    Field("color", COLOR),
    Field("do", ACTION),
    Field("when", CONDITION),
    Field("look", LOOK),
    KINDS,
)


def test_every_field_type_is_covered_here() -> None:
    assert {f.type for f in EVERY_TYPE} == FIELD_TYPES


def test_example_settings_validate_and_round_trip() -> None:
    settings, errors = normalise(EVERY_TYPE, example_settings(EVERY_TYPE))
    assert errors == []
    again, errors = normalise(EVERY_TYPE, settings)
    assert errors == [] and again == settings


def test_stored_values() -> None:
    settings, errors = normalise(EVERY_TYPE, {
        "entity": "sensor.dishwasher_operation_state",
        "entities": "light.indicator_1",
        "level": 3.0,
        "at": "19:00",
        "timeout": {"hours": 1, "minutes": 90, "seconds": 0},
        "color": (255, 0, 10),
        "do": {"action": "script.turn_on", "target": {"entity_id": "script.example"}},
        "when": "{{ true }}",
        "look": {"color": [0, 255, 0], "effect": ""},
        "kinds": {"pattern": "Paper"},
    })
    assert errors == []
    assert settings["entities"] == ["light.indicator_1"]
    assert settings["level"] == 3 and isinstance(settings["level"], int)
    assert settings["at"] == "19:00:00"
    assert settings["timeout"] == {"hours": 2, "minutes": 30, "seconds": 0}
    assert settings["color"] == [255, 0, 10]
    assert settings["do"] == [{"action": "script.turn_on", "target": {"entity_id": "script.example"}}]
    assert settings["when"] == [{"condition": "template", "value_template": "{{ true }}"}]
    assert settings["look"] == {"color": [0, 255, 0], "brightness": 100, "effect": None,
                                "attention": "none", "flash": False}
    assert settings["kinds"] == [{"pattern": "Paper"}]


def test_errors_carry_paths() -> None:
    _, errors = normalise(EVERY_TYPE, {
        "entity": "light.indicator_1",
        "level": 11,
        "state_to": "boiling",
        "at": "25:00",
        "color": [0, 0, 256],
        "when": [{"condition": "trigger", "id": "x"}],
        "kinds": [{"pattern": "ok"}, {"name": "no pattern"},
                  {"pattern": "x", "look": {"color": [1, 2]}}],
    })
    paths = {e.path: e.message for e in errors}
    assert set(paths) == {"entity", "level", "state_to", "at", "color", "when", "kinds[1].pattern",
                          "kinds[2].look"}
    assert paths["kinds[1].pattern"] == "required"
    assert "sensor" in paths["entity"]


def test_required_and_defaults_and_unknown_keys_kept() -> None:
    schema = (Field("minutes", NUMBER, required=True), Field("gestures", SELECT, multiple=True,
              options=(Option("press", ""),), default=["press"]))
    settings, errors = normalise(schema, {"minutes": 5, "from_newer_version": {"x": 1}})
    assert errors == []
    assert settings == {"minutes": 5, "gestures": ["press"], "from_newer_version": {"x": 1}}
    _, errors = normalise(schema, {})
    assert [e.path for e in errors] == ["minutes"]


@pytest.mark.parametrize(("raw", "expected"), [
    (90, {"hours": 0, "minutes": 1, "seconds": 30}),
    ("01:30", {"hours": 1, "minutes": 30, "seconds": 0}),
    ("00:00:45", {"hours": 0, "minutes": 0, "seconds": 45}),
    ({"days": 1, "hours": 2}, {"days": 1, "hours": 2, "minutes": 0, "seconds": 0}),
    ({"minutes": 5, "milliseconds": 600}, {"hours": 0, "minutes": 5, "seconds": 1}),
])
def test_durations(raw, expected) -> None:
    assert normalise_duration(raw) == expected


@pytest.mark.parametrize("raw", [-5, "abc", {"weeks": 1}, {"hours": -1}, True, None])
def test_bad_durations(raw) -> None:
    with pytest.raises((TypeError, ValueError)):
        normalise_duration(raw)


@pytest.mark.parametrize(("raw", "expected"), [("7:05", "07:05:00"), ("23:59:59", "23:59:59")])
def test_times(raw, expected) -> None:
    assert normalise_time(raw) == expected


def test_ha_form_serialisation() -> None:
    form = to_ha_form(EVERY_TYPE)
    by_name = {item["name"]: item for item in form}
    assert by_name["entity"]["selector"] == {"entity": {"multiple": False, "domain": ["sensor", "binary_sensor"]}}
    assert by_name["state"]["context"] == {"filter_entity": "entity"}
    assert by_name["color"]["selector"] == {"color_rgb": {}}
    assert by_name["when"]["selector"] == {"condition": {}}
    assert by_name["do"]["selector"] == {"action": {}}
    assert by_name["look"]["field_type"] == "look"
    assert "object" in by_name["look"]["selector"]
    kinds = by_name["kinds"]["selector"]["object"]
    assert kinds["multiple"] is True and kinds["label_field"] == "name"
    assert kinds["fields"]["pattern"]["required"] is True
    assert "object" in kinds["fields"]["look"]["selector"]
    assert selectors_used(form) <= DRAWABLE_SELECTORS


def test_check_schema_finds_problems() -> None:
    assert check_schema(EVERY_TYPE) == []
    bad = (Field("s", STATE, entity_field="missing"), Field("pick", SELECT),
           Field("n", NUMBER, maximum=5, default=9))
    problems = check_schema(bad)
    assert len(problems) == 3


def test_iter_conditions_walks_lists_of_objects() -> None:
    settings, _ = normalise(EVERY_TYPE, {
        "when": [{"condition": "state", "entity_id": "binary_sensor.door", "state": "on"}],
        "kinds": [{"pattern": "a"}, {"pattern": "b", "only_if": [{"condition": "sun", "after": "sunset"}]}],
    })
    found = dict(iter_conditions(EVERY_TYPE, settings))
    assert set(found) == {"when", "kinds[1].only_if"}
    assert value_at(settings, "kinds[1].only_if") == found["kinds[1].only_if"]
    assert value_at(settings, "kinds[7].only_if") is None


def test_condition_id_changes_with_the_condition() -> None:
    a = [{"condition": "state", "entity_id": "binary_sensor.door", "state": "on"}]
    b = [{"condition": "state", "entity_id": "binary_sensor.door", "state": "off"}]
    assert condition_id("latch_1", "set", a) == condition_id("latch_1", "set", list(a))
    assert condition_id("latch_1", "set", a) != condition_id("latch_1", "set", b)
    assert condition_id("latch_1", "set", a) != condition_id("latch_1", "clear", a)
    assert condition_id("latch_1", "set", a).startswith("latch_1:set:")


def test_an_empty_list_is_a_value_not_a_missing_key() -> None:
    """GG-02d: clearing a multi-select (no physical gestures) must not bring its default back."""
    schema = (
        Field("gestures", SELECT, multiple=True, default=["press"],
              options=(Option("press", "Press"), Option("long_press", "Long press"))),
        Field("lights", ENTITY, multiple=True, default=["light.indicator_1"]),
        Field("when", CONDITION),
        Field("then", ACTION),
        Field("rows", OBJECTS, fields=(Field("pattern", TEXT),)),
        Field("reason", TEXT, default="x"),
    )
    settings, errors = normalise(schema, {"gestures": [], "lights": [], "when": [], "then": [],
                                          "rows": [], "reason": ""})
    assert errors == []
    assert settings == {"gestures": [], "lights": [], "when": [], "then": [], "rows": [],
                        "reason": "x"}
    # A missing key still takes the default; a stored [] round-trips.
    assert normalise(schema, {})[0] == {"gestures": ["press"], "lights": ["light.indicator_1"],
                                        "reason": "x"}
    assert normalise(schema, settings)[0] == settings


def test_a_required_list_left_empty_is_still_required() -> None:
    _, errors = normalise((Field("lights", ENTITY, multiple=True, required=True),), {"lights": []})
    assert [e.message for e in errors] == ["required"]


# --- GG-26a1: attention on looks -------------------------------------------------------------


def test_normalise_look_keeps_attention_and_writes_flash() -> None:
    assert normalise_look({"color": [1, 2, 3], "attention": "brighten"}) == {
        "color": [1, 2, 3], "brightness": 100, "effect": None, "attention": "brighten",
        "flash": False}
    assert normalise_look({"color": [1, 2, 3], "attention": "flash"})["flash"] is True
    assert normalise_look({"color": [1, 2, 3], "attention": "default"})["attention"] == "default"
    # A look from 0.1 (or an old page): the flash flag says flash or none.
    assert normalise_look({"color": [1, 2, 3], "flash": True})["attention"] == "flash"
    assert normalise_look({"color": [1, 2, 3], "flash": False})["attention"] == "none"
    assert normalise_look({"color": [1, 2, 3]})["attention"] == "none"


@pytest.mark.parametrize("bad", [{"attention": "sparkle"}, {"attention": 1}, {"flash": "yes"}])
def test_normalise_look_refuses_a_bad_attention(bad) -> None:
    with pytest.raises((TypeError, ValueError)):
        normalise_look({"color": [1, 2, 3], **bad})


def test_the_look_editor_offers_the_four_attentions() -> None:
    names = [f.name for f in LOOK_FIELDS]
    assert "flash" not in names
    attention = next(f for f in LOOK_FIELDS if f.name == "attention")
    assert [o.value for o in attention.options] == ["default", "none", "flash", "brighten"]
    assert attention.default == "none"
