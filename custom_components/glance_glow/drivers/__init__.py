"""Output drivers: carry out an output kind's arbitration decisions in Home Assistant.

One driver per output kind (``Light`` → ``drivers/light.py``), created once per config entry and
kept across options changes, so its record of what it last sent survives an edit (saving alert B
never re-sends or flashes alert A).

The runtime hands a driver each evaluation's decision for its kind (target → winning claim, or
None for off; a missing target is left alone) and writes the targets the driver reports lit back
into ``RuntimeState.lit``. Every driver is handed the entry's ``RoomRoutines`` (``attach``): the
one place that talks to Room Routines.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from typing import TYPE_CHECKING, ClassVar

from ..core.arbitration import Decision
from ..core.model import LightSettings

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from ..adapters.room_routines import RoomRoutines


class OutputDriver:
    output_kind: ClassVar[str] = ""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        # Set by the runtime: ask for an evaluation (after the driver changed a target on its
        # own, e.g. a light that came back, so the runtime records what is lit).
        self.request_evaluation: Callable[[], None] = lambda: None
        self.room_routines: RoomRoutines | None = None
        # Set by the runtime: each light's own settings (``House.lights``), for press feedback
        # and Try.
        self.house_lights: Callable[[], Mapping[str, LightSettings]] = dict
        # Set by the runtime: an alert's name (Room Routines shows it on its page and logbook).
        self.alert_name: Callable[[str], str] = lambda alert_id: alert_id

    def attach(self, room_routines: RoomRoutines) -> None:
        """Set by the runtime before the first apply (tests may attach their own)."""
        self.room_routines = room_routines

    async def async_apply(self, decision: Decision, lit: Collection[str], restart: bool,
                          claimed: Collection[str] = ()) -> Collection[str]:
        """Send what changed. ``lit`` is what the runtime state says is lit now; return the
        targets lit after the sends (a failed send keeps that target's previous status).

        ``restart`` is True for the first decisions after a start: prime the last-sent cache
        with their flash tokens without flashing. ``claimed`` is every target some alert's
        output claims, in any mode (for checks such as the Room Routines guard).
        """
        return lit

    async def async_flash(self, targets: Iterable[str], cap: int | None = None) -> None:
        """Feedback for a press on these targets, then back to their look. ``cap`` is the
        pressed alert's brightness cap (Night's), if any."""

    async def async_try(self, target: str) -> bool:
        """The page's **Try**: play the target's own attention once. False: nothing played."""
        return False

    async def async_stop(self) -> None:
        """Unload: cancel timers. Lights are left as they are (a restart takes over from the
        stored ``lit``)."""


def driver_classes() -> dict[str, type[OutputDriver]]:
    """The drivers this version has, by output kind."""
    from .light import LightDriver
    from .room_routines import RoomRoutinesDriver

    return {LightDriver.output_kind: LightDriver,
            RoomRoutinesDriver.output_kind: RoomRoutinesDriver}
