"""Names shared across the integration. Imports nothing from Home Assistant."""

from __future__ import annotations

DOMAIN = "glance_glow"
NAME = "Glance Glow"
VERSION = "0.0.1"  # must match manifest.json and the page's PANEL_VERSION (a test checks)

# Sent (dispatcher) whenever what the page shows may have changed: the options were saved, or the
# runtime evaluated the house. The page's subscription listens and sends a fresh snapshot.
SIGNAL_UPDATE = f"{DOMAIN}_update"
