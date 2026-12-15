"""The version lives in manifest.json, const.py and the page; they must agree."""

import json
import re
from pathlib import Path

from custom_components.glance_glow.const import VERSION

ROOT = Path(__file__).resolve().parents[2] / "custom_components" / "glance_glow"


def test_versions_agree() -> None:
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))["version"]
    page = re.search(r'const PANEL_VERSION = "([^"]+)"',
                     (ROOT / "www" / "glance-glow-panel.js").read_text(encoding="utf-8"))
    assert page is not None
    assert manifest == VERSION == page.group(1)


def test_translations_match_strings() -> None:
    strings = json.loads((ROOT / "strings.json").read_text(encoding="utf-8"))
    english = json.loads((ROOT / "translations" / "en.json").read_text(encoding="utf-8"))
    assert english == strings
