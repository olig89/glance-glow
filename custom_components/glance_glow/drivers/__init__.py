"""Output drivers: carry out an output kind's arbitration decisions in Home Assistant.

One driver per output kind (``Light`` → ``drivers/light.py``), created once per config entry and
kept across options changes, so its record of what it last sent survives an edit (saving alert B
never re-sends or flashes alert A).

The runtime hands a driver each evaluation's decision for its kind (target → winning claim, or
None for off; a missing target is left alone) and writes the targets the driver reports lit back
into ``RuntimeState.lit``.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, ClassVar

from ..core.arbitration import Decision

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


class OutputDriver:
    output_kind: ClassVar[str] = ""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def async_apply(self, decision: Decision, lit: Collection[str],
                          restart: bool) -> Collection[str]:
        """Send what changed. ``lit`` is what the runtime state says is lit now; return the
        targets lit after the sends (a failed send keeps that target's previous status).

        ``restart`` is True for the first decisions after a start: prime the last-sent cache
        with their flash tokens without flashing.
        """
        return lit

    async def async_flash(self, targets: Iterable[str]) -> None:
        """A flash as feedback (a press) on these targets, then back to their look."""

    async def async_stop(self) -> None:
        """Unload: cancel timers. Lights are left as they are (a restart takes over from the
        stored ``lit``)."""


def driver_classes() -> dict[str, type[OutputDriver]]:
    """The drivers this version has, by output kind."""
    return {}
