"""The Light driver: sends the Light arbitration's decisions to Home Assistant lights.

- A claim's look → ``light.turn_on`` with ``rgb_color``, ``brightness_pct`` and ``effect`` (only
  if the light's ``effect_list`` has it, matched ignoring case and sent in the light's own
  spelling; otherwise without, with a warning once per light). No claim → ``light.turn_off``.
- **Leaving an effect**: when the light shows an effect (or we last sent one) and the new look has
  none, send the light's "no effect" entry (``off`` or ``None``, whichever its ``effect_list``
  has), else turn it off and on.
- **Attention** (a new flash token; the claim's ``attention`` says which):
  - ``flash``: ``flash: short`` with the look if the light supports ``LightEntityFeature.FLASH``
    (the look is sent again once the flash is over), else a quick off-on, then the look;
  - ``brighten``: the first look at the claim's ``brighten_pct``, then the resting look after
    its ``brighten_seconds`` (a newer token, or any other change, cancels the wait);
  - ``none``: the look only.
  **After a restart** the first decisions only prime the tokens: nothing plays.
- **Only changes are sent** (diff key: the looks and the flash token). The last-sent record, the
  token and the lit status change only after a call succeeds; a failed call is logged once per
  light per hour and retried on the next evaluation, or when the light returns.
- A light that is unavailable (or missing) isn't sent to; when it comes back from
  ``unavailable`` its current look is sent again.
- A LookSet of several looks alternates: one timer per light while needed. Alternation waits
  while a flash or a brighten settles, and starts again from the first look after it.
- **Press feedback** (``async_flash``) plays each light's own attention (House, Lights) on its
  current look: a brighten (to the light's brighten level, at most twice the alert's cap), or a
  flash for ``flash`` and ``none`` alike (a press always confirms). A light showing nothing gets
  a dim white look (resting level, then the cap) for it. ``async_try`` plays a light's attention
  once with its saved settings (the page's **Try**).
- Calls per light are awaited, a few at a time.
- **Room Routines guard**: a light a Room Routines room controls (power circuits included) is
  never sent to, nor flashed or tried; a repair issue names it and suggests the Room Routines
  light block. The rooms come from ``RoomRoutines.room_lights()`` (``get_rooms``, or Room
  Routines' private options before 0.18.0), the last known set while Room Routines reloads.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, ClassVar

from homeassistant.components.light import LightEntityFeature
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.util import dt as dt_util

from ..adapters.room_routines import room_routines_lights, update_issue
from ..core.arbitration import Decision
from ..core.model import (
    ATTENTION_BRIGHTEN,
    ATTENTION_FLASH,
    ATTENTION_NONE,
    NO_LIGHT_SETTINGS,
    Look,
    LookSet,
)
from . import OutputDriver

_LOGGER = logging.getLogger(__package__)

PARALLEL = 3  # calls in flight at once
FLASH_SETTLE = 2.5  # seconds: the look is sent again after a flash: short
BRIGHTEN_SECONDS = 3.0  # a brighten claim without its own time (never in practice)
OFF_ON_PAUSE = 0.3  # seconds between off and on (a flash without FLASH, leaving an effect)
FAIL_LOG_EVERY = timedelta(hours=1)
NO_EFFECT_NAMES = frozenset({"off", "none"})
FEEDBACK_LOOK = Look((255, 255, 255), 30)  # a press flash on a light that shows nothing


def _has_effect(value: Any) -> bool:
    return value is not None and str(value).lower() not in NO_EFFECT_NAMES


@dataclass
class _Light:
    desired: LookSet | None = None
    desired_token: str | None = None
    attention: str = ATTENTION_NONE  # what the desired claim plays on a new token
    brighten_pct: int | None = None
    brighten_seconds: float | None = None
    decided: bool = False  # the arbitration has decided this light at least once
    sent: tuple[LookSet | None, str | None] | None = None  # last successful send
    token: str | None = None  # last flash token flashed (or primed)
    effect: str | None = None  # the effect we last sent
    alternate: CALLBACK_TYPE | None = None
    alternate_index: int = 0
    settle: CALLBACK_TYPE | None = None
    failed_logged: datetime | None = None
    effect_warned: bool = False  # warned once that it lacks an effect a look asks for

    def cancel_timers(self) -> None:
        for name in ("alternate", "settle"):
            unsub = getattr(self, name)
            if unsub is not None:
                unsub()
                setattr(self, name, None)


class LightDriver(OutputDriver):
    output_kind: ClassVar[str] = "light"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(hass)
        self._lights: dict[str, _Light] = {}
        self._semaphore = asyncio.Semaphore(PARALLEL)
        self._watched: frozenset[str] = frozenset()
        self._state_unsub: CALLBACK_TYPE | None = None
        self._stopped = False

    # --- the driver interface ------------------------------------------------------------------

    async def async_apply(self, decision: Decision, lit: Collection[str], restart: bool,
                          claimed: Collection[str] = ()) -> Collection[str]:
        rr = self.room_routines
        if rr is not None and rr.present and not rr.refreshed:
            await rr.async_refresh()  # Room Routines' rooms before the first send
        guarded = self._guarded()
        update_issue(self.hass, guarded & (set(claimed) | set(decision)))
        jobs: list[tuple[str, Any]] = []  # (light, its send)
        for target, claim in decision.items():
            light = self._lights.setdefault(target, _Light())
            light.desired = claim.looks if claim is not None else None
            light.desired_token = claim.flash_token if claim is not None else None
            light.attention = claim.attention if claim is not None else ATTENTION_NONE
            light.brighten_pct = claim.brighten_pct if claim is not None else None
            light.brighten_seconds = claim.brighten_seconds if claim is not None else None
            light.decided = True
            if restart:
                light.token = light.desired_token  # prime: nothing plays after a restart
            if target in guarded:
                _LOGGER.debug("Not sending to %s: a Room Routines room controls it", target)
                light.cancel_timers()  # no flash settling or alternation on a room light
                continue
            if light.sent == (light.desired, light.desired_token):
                continue
            play = (not restart and light.desired is not None
                    and light.desired_token is not None and light.desired_token != light.token)
            jobs.append((target, self._async_send(target, light, play)))
        await asyncio.gather(*(job for _, job in jobs))
        # Lit = what the last successful send to each light left it showing (a light sent to
        # again on its return counts too); lights never sent to keep their stored status.
        now_lit = set(lit)
        for target, light in self._lights.items():
            if light.sent is not None:
                if light.sent[0] is None:
                    now_lit.discard(target)
                else:
                    now_lit.add(target)
        self._watch()
        return now_lit

    async def async_flash(self, targets: Iterable[str], cap: int | None = None) -> None:
        """Press feedback: each light's own attention on its current look (a dim white look on
        a dark one), capped by ``cap`` (the pressed alert's, e.g. Night's)."""
        guarded = self._guarded()
        await asyncio.gather(*(self._async_feedback(t, cap) for t in dict.fromkeys(targets)
                               if t not in guarded))

    async def async_try(self, target: str) -> bool:
        """The page's **Try**: play the light's attention once with its saved settings, on its
        current look (a dim white look on a dark one), then back to what it should show. False
        (nothing played) for a light whose attention is none, a Room Routines light, or one
        that is unavailable."""
        style = self.house_lights().get(target, NO_LIGHT_SETTINGS).attention
        if style == ATTENTION_NONE or target in self._guarded() \
                or self._available(target) is None:
            return False
        return await self._async_feedback(target, None, style)

    def _guarded(self) -> frozenset[str]:
        """Every light a Room Routines room controls: never written by this driver."""
        if self.room_routines is not None:
            return self.room_routines.room_lights()
        return room_routines_lights(self.hass)  # a driver used without a runtime

    async def async_stop(self) -> None:
        self._stopped = True
        if self._state_unsub is not None:
            self._state_unsub()
            self._state_unsub = None
        for light in self._lights.values():
            light.cancel_timers()

    # --- sending -------------------------------------------------------------------------------

    def _available(self, target: str) -> State | None:
        state = self.hass.states.get(target)
        if state is None or state.state == STATE_UNAVAILABLE:
            return None
        return state

    async def _async_send(self, target: str, light: _Light, play: bool) -> bool:
        """Send the light's desired look (playing its attention when ``play``: a new token).
        True when it went through."""
        state = self._available(target)
        if state is None:
            _LOGGER.debug("%s is unavailable: sent when it comes back", target)
            return False
        light.cancel_timers()
        looks, token = light.desired, light.desired_token
        try:
            async with self._semaphore:
                if looks is None:
                    await self._call("turn_off", {"entity_id": target})
                    light.effect = None
                else:
                    first = looks.looks[0]
                    style = light.attention if play else ATTENTION_NONE
                    if style == ATTENTION_BRIGHTEN:
                        bright = replace(first, brightness=light.brighten_pct or first.brightness)
                        await self._async_send_look(target, bright, state, light)
                        light.settle = async_call_later(
                            self.hass, light.brighten_seconds or BRIGHTEN_SECONDS,
                            self._settled(target))
                    elif style == ATTENTION_FLASH and self._supports_flash(state):
                        await self._call("turn_on", {**self._look_data(target, first, state,
                                                                        light), "flash": "short"})
                        light.settle = async_call_later(self.hass, FLASH_SETTLE,
                                                        self._settled(target))
                    else:
                        if style == ATTENTION_FLASH:
                            await self._call("turn_off", {"entity_id": target})
                            await asyncio.sleep(OFF_ON_PAUSE)
                        await self._async_send_look(target, first, state, light)
        except Exception as err:  # noqa: BLE001 - logged, retried on the next evaluation
            self._failed(target, light, err)
            return False
        light.sent = (looks, token)
        if token is not None and looks is not None:
            light.token = token
        light.failed_logged = None
        if looks is not None and len(looks.looks) > 1:
            light.alternate_index = 0
            if light.settle is None:  # else the settle starts it (after the flash or brighten)
                self._schedule_alternation(target, light, looks)
        return True

    def _look_data(self, target: str, look: Look, state: State, light: _Light) -> dict[str, Any]:
        data: dict[str, Any] = {"entity_id": target, "rgb_color": list(look.color),
                                "brightness_pct": look.brightness}
        if look.effect:
            effects = [str(e) for e in state.attributes.get("effect_list") or ()]
            wanted = look.effect.casefold()
            match = next((e for e in effects if e.casefold() == wanted), None)
            if match is not None:
                data["effect"] = match  # the light's own spelling
            elif not light.effect_warned:
                light.effect_warned = True
                _LOGGER.warning("%s has no effect %r (it offers: %s); showing the look without it",
                                target, look.effect, ", ".join(effects) or "none")
            else:
                _LOGGER.debug("%s has no effect %r; sending the look without it", target,
                              look.effect)
        return data

    async def _async_send_look(self, target: str, look: Look, state: State,
                               light: _Light) -> None:
        data = self._look_data(target, look, state, light)
        if "effect" not in data and (_has_effect(state.attributes.get("effect"))
                                     or light.effect is not None):
            no_effect = next((e for e in state.attributes.get("effect_list") or ()
                              if str(e).lower() in NO_EFFECT_NAMES), None)
            if no_effect is not None:
                data["effect"] = no_effect
            else:  # no way to say "no effect": off and on
                await self._call("turn_off", {"entity_id": target})
                await asyncio.sleep(OFF_ON_PAUSE)
        await self._call("turn_on", data)
        light.effect = data.get("effect") if _has_effect(data.get("effect")) else None

    @staticmethod
    def _supports_flash(state: State) -> bool:
        return bool(int(state.attributes.get("supported_features") or 0)
                    & LightEntityFeature.FLASH)

    async def _call(self, service: str, data: dict[str, Any]) -> None:
        await self.hass.services.async_call("light", service, data, blocking=True)

    def _failed(self, target: str, light: _Light, err: Exception) -> None:
        now = dt_util.utcnow()
        if light.failed_logged is None or now - light.failed_logged >= FAIL_LOG_EVERY:
            light.failed_logged = now
            _LOGGER.warning("Sending to %s failed (retried on the next change): %s", target,
                            err or type(err).__name__)
        else:
            _LOGGER.debug("Sending to %s failed again: %s", target, err)

    # --- flashes, alternation, settling --------------------------------------------------------

    async def _async_feedback(self, target: str, cap: int | None,
                              style: str | None = None) -> bool:
        """Play ``style`` (default: the light's own attention; ``none`` flashes, since a press
        always confirms) on the light's current look, then back to what it should show. True
        when it went through."""
        light = self._lights.setdefault(target, _Light())
        state = self._available(target)
        if state is None:
            return False
        settings = self.house_lights().get(target, NO_LIGHT_SETTINGS)
        style = style or settings.attention
        if light.desired is not None:
            look = light.desired.looks[0]
        else:
            look = FEEDBACK_LOOK.scaled(settings.resting_level / 100).capped(cap)
        light.cancel_timers()
        try:
            async with self._semaphore:
                if style == ATTENTION_BRIGHTEN:
                    bright = replace(look, brightness=settings.brighten_pct(look.brightness, cap))
                    await self._async_send_look(target, bright, state, light)
                elif self._supports_flash(state):
                    await self._call("turn_on", {**self._look_data(target, look, state, light),
                                                 "flash": "short"})
                else:
                    await self._call("turn_on", self._look_data(target, look, state, light))
                    await asyncio.sleep(OFF_ON_PAUSE)
                    await self._call("turn_off", {"entity_id": target})
                    await asyncio.sleep(OFF_ON_PAUSE)
        except Exception as err:  # noqa: BLE001
            self._failed(target, light, err)
            return False
        # Back to what it should show.
        if style == ATTENTION_BRIGHTEN:
            wait = float(settings.brighten_seconds)
        else:
            wait = FLASH_SETTLE if self._supports_flash(state) else 0
        light.settle = async_call_later(self.hass, wait, self._settled(target))
        return True

    def _settled(self, target: str) -> Callable[[datetime], None]:
        @callback
        def settled(_now: datetime) -> None:
            light = self._lights.get(target)
            if light is None or self._stopped:
                return
            light.settle = None
            if target in self._guarded():
                return
            self.hass.async_create_task(self._async_reassert(target, light),
                                        "glance_glow light settle")

        return settled

    async def _async_reassert(self, target: str, light: _Light) -> None:
        """Back to what the light should show (after a flash), and its alternation again."""
        if self._stopped or target in self._guarded():
            return
        state = self._available(target)
        if state is None:
            return
        # A light no decision has reached yet (a Try or a press before the first apply) was
        # dark as far as Glance Glow knows: it goes off again.
        looks = light.desired if light.decided else None
        try:
            async with self._semaphore:
                if looks is None:
                    await self._call("turn_off", {"entity_id": target})
                else:
                    look = looks.looks[light.alternate_index % len(looks.looks)]
                    await self._async_send_look(target, look, state, light)
        except Exception as err:  # noqa: BLE001
            self._failed(target, light, err)
        if looks is not None and len(looks.looks) > 1 and light.desired == looks \
                and light.alternate is None and not self._stopped:
            self._schedule_alternation(target, light, looks)

    def _schedule_alternation(self, target: str, light: _Light, looks: LookSet) -> None:
        @callback
        def step(_now: datetime) -> None:
            light.alternate = None
            if self._stopped or light.desired != looks or target in self._guarded():
                return
            light.alternate_index = (light.alternate_index + 1) % len(looks.looks)
            self.hass.async_create_task(self._async_alternate(target, light, looks),
                                        "glance_glow light alternation")

        light.alternate = async_call_later(self.hass, looks.period, step)

    async def _async_alternate(self, target: str, light: _Light, looks: LookSet) -> None:
        if target in self._guarded():
            return
        state = self._available(target)
        if state is not None and light.desired == looks:
            try:
                async with self._semaphore:
                    await self._async_send_look(
                        target, looks.looks[light.alternate_index], state, light)
            except Exception as err:  # noqa: BLE001
                self._failed(target, light, err)
        if light.desired == looks and light.alternate is None and not self._stopped:
            self._schedule_alternation(target, light, looks)

    # --- lights coming back --------------------------------------------------------------------

    def _watch(self) -> None:
        targets = frozenset(self._lights)
        if targets == self._watched:
            return
        if self._state_unsub is not None:
            self._state_unsub()
        self._watched = targets
        self._state_unsub = async_track_state_change_event(
            self.hass, list(targets), self._light_changed) if targets else None

    @callback
    def _light_changed(self, event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        if new is None or new.state == STATE_UNAVAILABLE:
            return
        if old is not None and old.state != STATE_UNAVAILABLE:
            return
        target = event.data["entity_id"]
        light = self._lights.get(target)
        if light is None or not light.decided:
            return
        light.sent = None  # whatever it shows now, send the look again (no flash)
        light.token = light.desired_token
        self.hass.async_create_task(self._async_resend(target, light),
                                    "glance_glow light returned")

    async def _async_resend(self, target: str, light: _Light) -> None:
        if self._stopped or target in self._guarded():
            return
        if await self._async_send(target, light, play=False):
            self.request_evaluation()  # the runtime records what is lit now
