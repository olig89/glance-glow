"""The page draws any block kind from the catalogue with no page change (GG-11c).

A dummy kind with every field type is added to the catalogue; its listing goes to the page's
own form code (tests/page/draw_kinds.mjs, run with node), which must keep every field, use only
selectors ha-form draws and give its looks the outputs' effects.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant

from custom_components.glance_glow.const import DOMAIN
from custom_components.glance_glow.core.blocks.base import BlockKind, Stage
from custom_components.glance_glow.core.catalogue import Catalogue, discover_kinds
from custom_components.glance_glow.core.schema import (
    ACTION, BOOLEAN, COLOR, CONDITION, DRAWABLE_SELECTORS, DURATION, ENTITY, LOOK, NUMBER,
    OBJECTS, SELECT, STATE, TEXT, TIME, Field, Option,
)
from custom_components.glance_glow.websocket import CATALOGUE_KEY

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "custom_components" / "glance_glow" / "www" / "glance-glow-panel.js"


class EveryField(BlockKind):
    """A kind the page has never heard of, with one field of every type."""

    kind = "dummy_every_field"
    stages = frozenset({Stage.INPUT})
    title = "Dummy"
    schema = (
        Field("entity", ENTITY, domains=("sensor",)),
        Field("state", STATE, entity_field="entity"),
        Field("text", TEXT),
        Field("number", NUMBER, minimum=0, maximum=10),
        Field("boolean", BOOLEAN, default=False),
        Field("select", SELECT, multiple=True, options=(Option("a", "A"), Option("b", "B")),
              default=["a"]),
        Field("time", TIME),
        Field("duration", DURATION),
        Field("color", COLOR),
        Field("action", ACTION),
        Field("condition", CONDITION),
        Field("look", LOOK),
        Field("rows", OBJECTS, label_field="name", fields=(
            Field("name", TEXT), Field("look", LOOK), Field("when", CONDITION))),
    )

    def propose(self, ctx):  # pragma: no cover - never evaluated here
        raise NotImplementedError


def test_page_selectors_match_core() -> None:
    found = re.search(r"export const DRAWABLE = \[([^\]]*)\]", PAGE.read_text(encoding="utf-8"))
    assert found is not None
    assert set(re.findall(r'"([a-z_]+)"', found.group(1))) == set(DRAWABLE_SELECTORS)


@pytest.mark.skipif(shutil.which("node") is None, reason="node isn't installed")
async def test_the_page_draws_a_new_kind_with_no_page_change(
        hass: HomeAssistant, hass_ws_client) -> None:
    hass.data[CATALOGUE_KEY] = Catalogue([*discover_kinds(), EveryField])
    entry = MockConfigEntry(domain=DOMAIN, options={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": f"{DOMAIN}/catalogue"})
    listing = (await client.receive_json())["result"]
    assert "dummy_every_field" in {k["kind"] for k in listing["kinds"]}

    run = subprocess.run(
        ["node", str(ROOT / "tests" / "page" / "draw_kinds.mjs")], input=json.dumps(listing),
        capture_output=True, text=True, timeout=60, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.strip() == "ok"
