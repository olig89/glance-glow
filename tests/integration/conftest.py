"""Fixtures for the Home Assistant layer tests."""

import pytest

from custom_components.glance_glow import runtime as runtime_module
from custom_components.glance_glow.core.catalogue import Catalogue, discover_kinds

from .helpers import TEST_KINDS, RecordingDriver


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def stub_runtime(monkeypatch):
    """The runtime with the real and the stub block kinds and a recording light driver."""
    RecordingDriver.instances.clear()
    monkeypatch.setattr(runtime_module, "default_catalogue",
                        lambda: Catalogue([*discover_kinds(), *TEST_KINDS]))
    monkeypatch.setattr(runtime_module, "driver_classes", lambda: {"light": RecordingDriver})
    yield
    RecordingDriver.instances.clear()
