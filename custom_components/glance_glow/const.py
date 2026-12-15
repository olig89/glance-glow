"""Names shared across the integration. Imports nothing from Home Assistant."""

from __future__ import annotations

DOMAIN = "glance_glow"
NAME = "Glance Glow"
VERSION = "0.2.0"  # must match manifest.json and the page's PANEL_VERSION (a test checks)

# Sent (dispatcher) whenever what the page shows may have changed: the options were saved, or the
# runtime evaluated the house. The page's subscription listens and sends a fresh snapshot.
SIGNAL_UPDATE = f"{DOMAIN}_update"

# Runtime state (latches, acknowledged, modes, lit lights...). The Store's own version stays 1
# for good: RuntimeState carries its own version and migrations, and an older Glance Glow must
# still be able to open a store a newer one wrote (it then runs from memory, never overwriting).
STORE_KEY = f"{DOMAIN}.runtime"
STORE_VERSION = 1
SAVE_DELAY = 1.0  # seconds: runtime state is saved after each change, debounced

BACKSTOP_INTERVAL_MINUTES = 15  # an evaluation at least this often, whatever else happens
TEST_SECONDS = 10  # the page's Test shows a look this long

# Fired for every logbook line (state changes, presses, action results, block errors).
# Data: alert_id, message, and optionally kind (state / press / action / error).
EVENT_LOGBOOK = f"{DOMAIN}_logbook"


def unique_id(alert_id: str, key: str) -> str:
    """An entity's unique id: the alert id, a colon, what the entity is (``state``, ``mode``...)."""
    return f"{alert_id}:{key}"


def alert_id_of(entity_unique_id: str) -> str:
    return entity_unique_id.split(":", 1)[0]
