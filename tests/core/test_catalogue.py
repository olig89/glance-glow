"""The catalogue: registration rules, the page's listing, building and validating blocks, unknown
kinds kept, and a catalogue-wide check of every kind."""

import pytest

from custom_components.glance_glow.core.blocks.base import BlockKind, Scope, Stage, UnknownBlock
from custom_components.glance_glow.core.catalogue import Catalogue, default_catalogue, discover_kinds
from custom_components.glance_glow.core.model import Alert, BlockConfig, House
from custom_components.glance_glow.core.schema import (
    DRAWABLE_SELECTORS,
    check_schema,
    selectors_used,
    to_ha_form,
)

from .stubs import STUB_KINDS, StubAcknowledge, StubCalendar, StubInput, StubLight, StubNight

ALL_KINDS = [*default_catalogue().kinds(), *STUB_KINDS]


@pytest.fixture
def catalogue() -> Catalogue:
    return Catalogue(STUB_KINDS)


def test_registration_rules() -> None:
    class NoKind(BlockKind):
        stages = frozenset({Stage.INPUT})

    class NoStages(BlockKind):
        kind = "no_stages"

    class NoScope(BlockKind):
        kind = "no_scope"
        stages = frozenset({Stage.MODIFIER})

    class NoOutputKind(BlockKind):
        kind = "no_output_kind"
        stages = frozenset({Stage.OUTPUT})

    class Twin(BlockKind):
        kind = "stub_input"
        stages = frozenset({Stage.INPUT})

    for bad in (NoKind, NoStages, NoScope, NoOutputKind):
        with pytest.raises(ValueError):
            Catalogue([bad])
    with pytest.raises(ValueError):
        Catalogue([StubInput, Twin])


def test_listing_for_the_page(catalogue: Catalogue) -> None:
    listing = {item["kind"]: item for item in catalogue.listing()}
    assert list(listing) == ["stub_calendar", "stub_input", "stub_acknowledge", "stub_night", "stub_light"]
    ack = listing["stub_acknowledge"]
    assert ack["stages"] == ["modifier", "reaction"]
    assert ack["scope"] == "proposal"
    assert ack["provides_gestures"] == ["acknowledge", "press"]
    assert ack["title_key"] == "blocks.stub_acknowledge.title"
    assert listing["stub_night"]["house"] is True
    assert listing["stub_light"]["output_kind"] == "light"
    assert listing["stub_input"]["schema"][0]["selector"] == {"condition": {}}
    assert catalogue.gestures() == {"press", "acknowledge"}


@pytest.mark.parametrize("kind", ALL_KINDS, ids=lambda k: k.kind)
def test_every_kind(kind: type[BlockKind]) -> None:
    """Every registered kind: a valid schema the page can draw, example settings that validate
    and round-trip through a stored block."""
    assert check_schema(kind.schema) == []
    assert selectors_used(to_ha_form(kind.schema)) <= DRAWABLE_SELECTORS
    if Stage.MODIFIER in kind.stages:
        assert isinstance(kind.scope, Scope)
    settings, errors = kind.parse_settings(kind.example_settings())
    assert errors == []
    stored = BlockConfig("b1", kind.kind, settings).to_dict()
    again = BlockConfig.from_dict(stored)
    assert kind.parse_settings(again.settings) == (settings, [])
    block = Catalogue([kind]).build(again)
    assert type(block) is kind and block.settings == settings
    assert kind.slice_from_dict(kind.slice_to_dict({})) == {}


def test_default_catalogue_finds_kinds_in_blocks_package() -> None:
    assert all(k.kind and k.__module__.startswith("custom_components.glance_glow.core.blocks.")
               for k in discover_kinds())


def test_unknown_kind_survives_a_save(catalogue: Catalogue) -> None:
    raw = {"id": "bins_1", "name": "Bins", "blocks": [
        {"id": "future_1", "kind": "from_a_newer_version", "settings": {"x": [1, {"y": 2}]}},
        {"id": "input_1", "kind": "stub_input",
         "settings": {"when": [{"condition": "state", "entity_id": "binary_sensor.door", "state": "on"}]}},
    ]}
    alert, errors = catalogue.parse_alert(raw)
    assert errors == []
    assert alert.to_dict()["blocks"][0] == raw["blocks"][0]
    block = catalogue.build(alert.blocks[0])
    assert isinstance(block, UnknownBlock) and block.unknown_kind == "from_a_newer_version"
    assert block.needs().conditions == ()


def test_parse_alert_errors_have_paths(catalogue: Catalogue) -> None:
    raw = {"id": "bins_1", "name": "", "looks": {"needs_you": {"color": [1, 2]}, "boiling": {}},
           "button": 5,
           "blocks": [{"id": "cal_1", "kind": "stub_calendar",
                       "settings": {"calendar": "calendar.waste_collection",
                                    "kinds": [{"pattern": "Paper"}, {"pattern": "!x"}, {}]}},
                      {"id": "cal_1", "kind": "stub_input", "settings": {}}]}
    _, errors = catalogue.parse_alert(raw)
    paths = sorted(e.path for e in errors)
    assert paths == ["blocks[0].kinds[2].pattern", "blocks[1]", "blocks[1].when", "button",
                     "looks.boiling", "looks.needs_you", "name"]
    # the kind's own validation runs once the schema passes
    raw["blocks"][0]["settings"]["kinds"].pop()
    _, errors = catalogue.parse_alert({**raw, "blocks": raw["blocks"][:1], "name": "Bins",
                                       "looks": {}, "button": None})
    assert [e.path for e in errors] == ["blocks[0].kinds[1].pattern"]


def test_effective_blocks_override_house_blocks_by_kind(catalogue: Catalogue) -> None:
    house_night = BlockConfig("house_night", "stub_night", {})
    plain = Alert("a", "A", blocks=(BlockConfig("ack", "stub_acknowledge", {}),))
    own_night = Alert("b", "B", blocks=(BlockConfig("my_night", "stub_night", {}),))
    house = House(alerts=(plain, own_night), house_blocks=(house_night,))
    assert [b.id for b in catalogue.effective_blocks(plain, house)] == ["ack", "house_night"]
    assert [b.id for b in catalogue.effective_blocks(own_night, house)] == ["my_night"]


def test_house_blocks_must_be_house_kinds(catalogue: Catalogue) -> None:
    _, errors = catalogue.parse_house_blocks([
        {"id": "n", "kind": "stub_night", "settings": {}},
        {"id": "l", "kind": "stub_light", "settings": {"lights": ["light.indicator_1"]}},
    ])
    assert [e.path for e in errors] == ["house_blocks[1]"]


def test_needs_lists_condition_fields(catalogue: Catalogue) -> None:
    conditions = [{"condition": "state", "entity_id": "binary_sensor.door", "state": "on"}]
    block = catalogue.build(BlockConfig("input_1", "stub_input", {"when": conditions}))
    [need] = block.needs().conditions
    assert need.block_id == "input_1" and need.path == "when" and need.conditions == conditions
    assert need.id.startswith("input_1:when:")


def test_build_keeps_stored_settings_that_no_longer_validate(catalogue: Catalogue) -> None:
    block = catalogue.build(BlockConfig("l", "stub_light", {"lights": "switch.not_a_light"}))
    assert block.settings == {"lights": "switch.not_a_light"}
    assert isinstance(block, StubLight)


def test_stubs_are_what_they_say() -> None:
    assert StubAcknowledge.stages == {Stage.MODIFIER, Stage.REACTION}
    assert StubNight.runs_last and StubCalendar.example


def test_block_kinds_are_found_once(monkeypatch) -> None:
    """Finding the kinds lists a folder and imports modules: Home Assistant does it once in an
    executor at setup; later calls (on the event loop) must not touch the disk."""
    import pkgutil

    from custom_components.glance_glow.core.catalogue import discover_kinds

    first = discover_kinds()

    def no_disk(*args, **kwargs):
        raise AssertionError("listed the blocks folder again")

    monkeypatch.setattr(pkgutil, "iter_modules", no_disk)
    again = discover_kinds()
    assert again == first and again is not first  # a fresh list each time
