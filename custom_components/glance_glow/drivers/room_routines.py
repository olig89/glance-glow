"""The Room Routines light driver: shows alerts on room lights through Room Routines' holds.

Glance Glow never writes a room light itself: each alert's lights go to Room Routines as one hold
(source ``glance_glow.<alert id>``, named after the alert), and Room Routines shows them like one
of its own Informs, in any room mode, and hands them back when the hold ends.

- **Grouping.** The arbitration (first live claim wins, per light) decides each light; the
  winning claims are grouped by alert: one hold per alert with only the lights it won. A light
  that isn't holdable (in no room, or a power circuit) is left out, with a repair issue for its
  alert.
- **One look per light**: the first look of the claim's LookSet (alternation is the Light
  block's). **Showing nothing hands the light back**: a light decided None, or left out of the
  decision, is in no hold; ``on: false`` is never sent.
- **Effect** per hold: the first look's effect when every light of the hold offers it (matched
  ignoring case, sent in the first light's spelling), else none, warned once per alert.
- **Attention** (a claim's ``attention``, played once per new flash token; never after a restart,
  when the tokens are primed): ``flash`` is Room Routines' one flash, asked for only when the
  hold's lights or looks change (never on a shrink); a hold sent with ``flash`` keeps it on
  unchanged re-sends (Room Routines compares the whole call: dropping it would re-send the
  looks). ``brighten`` is two replaces, neither with ``flash``: the light at ``brighten_pct``,
  then, after ``brighten_seconds`` (a timer per light, cancelled by a newer token), its resting
  look on the evaluation the timer asks for.
- **Every apply re-sends every wanted hold** (Room Routines does nothing for an unchanged repeat),
  so a hold ended on Room Routines' page comes back on the next evaluation. Starts and replaces
  go first, then the ends, so a light moving between alerts never falls back to the room between.
- **Refused** (Room Routines' own refusal, which also refreshes the rooms): the hold is sent again
  with only the lights Room Routines can hold now, or ended when none are left; the old hold is
  never left in place.
- ``lit`` for this kind: the lights held after successful calls.
- **Press feedback** isn't sent to room lights: only Room Routines writes them.
- **Reconcile.** Room Routines' events only refresh the adapter's cache, mark this driver dirty
  and ask for an evaluation. On the first apply after a start (holds survive Glance Glow's
  restarts and reloads) and after each such change, every ``glance_glow.*`` hold the decision
  doesn't want is ended (a deleted alert, a changed config).
- **Room Routines unavailable** (missing, older than 0.18.0, or not answering): nothing is sent,
  the alerts' reasons don't change, what was sent is remembered, and each alert gets the repair
  issue ``room_routines_needed_<alert id>``; it all goes again once Room Routines is back.
- ``async_stop`` (a reload) leaves the holds; disabling or removing the entry ends them all
  (``async_end_all_holds``, in ``__init__.py``).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_call_later

from ..adapters.room_routines import (
    SOURCE_PREFIX,
    Outcome,
    RoomRoutines,
    delete_stale_issues,
    source_for,
)
from ..const import DOMAIN
from ..core.arbitration import Decision
from ..core.model import ATTENTION_BRIGHTEN, ATTENTION_FLASH, Claim, Look
from . import OutputDriver

_LOGGER = logging.getLogger(__package__)

ISSUE_NOT_HOLDABLE = "room_routines_not_holdable"
ISSUE_NEEDED = "room_routines_needed"


def hold_look(look: Look) -> dict[str, Any]:
    """A look as Room Routines takes it for one light."""
    return {"rgb_color": list(look.color), "brightness_pct": look.brightness}


@dataclass
class _Hold:
    """What was last sent (successfully) for one alert."""

    lights: dict[str, dict[str, Any]]
    flash: bool = False
    effect: str | None = None


@dataclass
class _Brighten:
    token: str
    brightness: int
    timer: CALLBACK_TYPE | None = None


@dataclass
class _Wanted:
    lights: dict[str, dict[str, Any]] = field(default_factory=dict)
    looks: dict[str, Look] = field(default_factory=dict)
    flash: bool = False  # some light has a new flash token
    # Seen only once the hold is sent: light → its new token; and the brightens to start then.
    tokens: dict[str, str | None] = field(default_factory=dict)
    brightens: dict[str, tuple[str, int, float]] = field(default_factory=dict)


@dataclass(frozen=True)
class _Refusal:
    """Room Routines refused these lights of a request; not asked again until the request or
    Room Routines changes."""

    request: str
    generation: int
    lights: frozenset[str]


class RoomRoutinesDriver(OutputDriver):
    output_kind: ClassVar[str] = "room_routines"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(hass)
        self._sent: dict[str, _Hold] = {}  # alert id → its hold as last sent
        self._tokens: dict[str, str | None] = {}  # light → last flash token seen
        self._effect_warned: set[str] = set()
        self._issues: dict[str, tuple[str, ...]] = {}  # alert id → lights it can't hold
        self._brighten: dict[str, _Brighten] = {}  # light → its brighten while it lasts
        self._needed: set[str] = set()  # alerts with the "Room Routines is needed" issue
        self._refusals: dict[str, _Refusal] = {}  # alert id → what Room Routines refused
        self._generation = 0  # counts Room Routines' changes
        self._first = True  # the first apply clears repair issues a previous run left
        self._down = False  # Room Routines didn't answer during this apply: no more calls
        # Room Routines changed (or this is the first apply since a start): end every
        # glance_glow.* hold the decision doesn't want (a deleted alert, a light left a room).
        self._dirty = True
        self._stopped = False

    def attach(self, room_routines: RoomRoutines) -> None:
        super().attach(room_routines)
        room_routines.async_add_listener(self._room_routines_changed)

    def _room_routines_changed(self) -> None:
        """Only marks: the runtime's evaluation (requested too) does the work."""
        self._dirty = True
        self._generation += 1

    @property
    def _rr(self) -> RoomRoutines:
        assert self.room_routines is not None, "attach() before the first apply"
        return self.room_routines

    # --- the driver interface ------------------------------------------------------------------

    async def async_apply(self, decision: Decision, lit: Collection[str], restart: bool,
                          claimed: Collection[str] = ()) -> Collection[str]:
        rr = self._rr
        now_lit = set(lit)
        wanted, not_holdable = self._wanted(decision, rr, restart)
        if not rr.available:
            # Nothing is sent and what was sent is remembered; retried once Room Routines is
            # back (it marks the driver dirty and asks for an evaluation).
            self._update_needed(set(wanted) | set(self._sent))
            self._clear_stale_issues()
            return now_lit
        self._update_needed(set())
        self._down = False
        all_ok = True
        if self._dirty:
            all_ok = await self._async_reconcile(wanted)
        # Holds that only start or grow first, then those that shrink, then the ends: a light
        # moving between alerts is always in some hold.
        for alert_id, group in sorted(wanted.items(), key=lambda item: self._shrinks(*item)):
            refused, ok = await self._async_send(alert_id, group, now_lit)
            all_ok = all_ok and ok
            if refused:
                not_holdable.setdefault(alert_id, set()).update(refused)
        for alert_id in [a for a in self._sent if a not in wanted]:
            all_ok = await self._async_end(alert_id, now_lit) and all_ok
        self._update_issues(not_holdable)
        self._clear_stale_issues()
        if all_ok:  # every hold is as sent: lit is exactly what they hold
            now_lit = {light for hold in self._sent.values() for light in hold.lights}
        return now_lit

    async def async_flash(self, targets: Iterable[str], cap: int | None = None) -> None:
        """Press feedback isn't sent to room lights: only Room Routines writes them."""

    async def async_stop(self) -> None:
        """Holds stay as they are (the next start takes them over); timers stop."""
        self._stopped = True
        for light in list(self._brighten):
            self._end_brighten(light)

    # --- deciding -----------------------------------------------------------------------------

    def _wanted(self, decision: Decision, rr: RoomRoutines,
                restart: bool) -> tuple[dict[str, _Wanted], dict[str, set[str]]]:
        """Each alert's hold: the lights it won (holdable ones), a look each, and whether a
        flash is due. Lights it can't hold, by alert."""
        holdable = rr.holdable() if rr.answered else None
        wanted: dict[str, _Wanted] = {}
        not_holdable: dict[str, set[str]] = {}
        claims: list[Claim] = sorted((c for c in decision.values()
                                      if c is not None and c.looks is not None),
                                     key=lambda c: (c.priority, c.alert_id))
        for claim in claims:
            light = claim.target
            if holdable is not None and light not in holdable:
                not_holdable.setdefault(claim.alert_id, set()).add(light)
                continue
            group = wanted.setdefault(claim.alert_id, _Wanted())
            look = claim.looks.looks[0]  # one look per light
            token = claim.flash_token
            new = token is not None and token != self._tokens.get(light)
            if restart:
                self._tokens[light] = token  # primed: nothing plays after a restart
                new = False
            elif token != self._tokens.get(light):
                group.tokens[light] = token  # seen once its hold is sent
            brighten = self._brighten.get(light)
            if brighten is not None and (new or brighten.token != token):
                self._end_brighten(light)  # a newer occurrence (or none) ends it
            group.looks[light] = look
            group.lights[light] = hold_look(look)
            if new and claim.attention == ATTENTION_FLASH:
                group.flash = True
            elif new and claim.attention == ATTENTION_BRIGHTEN and claim.brighten_pct \
                    and claim.brighten_pct > look.brightness:
                group.brightens[light] = (token, claim.brighten_pct,
                                          claim.brighten_seconds or 0)
                group.lights[light]["brightness_pct"] = claim.brighten_pct
            if light in self._brighten:
                group.lights[light]["brightness_pct"] = self._brighten[light].brightness
        # A light no alert shows any more: its brighten is over.
        held = {light for group in wanted.values() for light in group.lights}
        for light in [x for x in self._brighten if x not in held]:
            self._end_brighten(light)
        return wanted, not_holdable

    # --- brighten -----------------------------------------------------------------------------

    def _start_brighten(self, light: str, token: str, brightness: int, seconds: float) -> None:
        @callback
        def over(_now) -> None:
            if self._brighten.get(light) is state:
                state.timer = None
                del self._brighten[light]
                if not self._stopped:
                    self.request_evaluation()  # the resting look, as a replace

        state = _Brighten(token, brightness)
        self._brighten[light] = state
        state.timer = async_call_later(self.hass, seconds, over)

    def _end_brighten(self, light: str) -> None:
        state = self._brighten.pop(light, None)
        if state is not None and state.timer is not None:
            state.timer()
            state.timer = None

    def _effect(self, alert_id: str, looks: Mapping[str, Look]) -> str | None:
        """The hold's effect: the first look's, if every light offers it (ignoring case). A
        light that is unavailable doesn't count against it (no flapping while it's away)."""
        first = next(iter(looks.values()))
        if not first.effect:
            return None
        wanted = first.effect.casefold()
        spelling: str | None = None
        for light in looks:
            state = self.hass.states.get(light)
            if state is None or state.state == STATE_UNAVAILABLE:
                continue
            effects = [str(e) for e in (state.attributes.get("effect_list") or ())]
            match = next((e for e in effects if e.casefold() == wanted), None)
            if match is None:
                if alert_id not in self._effect_warned:
                    self._effect_warned.add(alert_id)
                    _LOGGER.warning("Alert %s: %s has no effect %r; its room lights show the "
                                    "look without it", alert_id, light, first.effect)
                return None
            spelling = spelling or match
        if spelling is None:  # every light away: keep what was sent
            old = self._sent.get(alert_id)
            if old is not None and old.effect and old.effect.casefold() == wanted:
                return old.effect
        return spelling

    def _shrinks(self, alert_id: str, group: _Wanted) -> bool:
        old = self._sent.get(alert_id)
        return old is not None and not set(old.lights) <= set(group.lights)

    # --- sending ------------------------------------------------------------------------------

    async def _async_reconcile(self, wanted: Mapping[str, _Wanted]) -> bool:
        """End Glance Glow's holds that nothing wants and this driver doesn't know (it ends the
        ones it knows itself). True when every one was ended. Stays marked until then, and while
        Room Routines hasn't listed its holds."""
        if not self._rr.answered:
            return False
        self._dirty = False  # a change during the calls marks it again
        ok = True
        for source in list(self._rr.holds()):
            alert_id = source.removeprefix(SOURCE_PREFIX)
            if not source.startswith(SOURCE_PREFIX) or alert_id in wanted \
                    or alert_id in self._sent:
                continue
            if self._down:
                ok = False
                break
            result = await self._rr.async_end(source)
            if result.ok:
                _LOGGER.debug("Ended %s: no alert shows on it any more", source)
            elif result.outcome is Outcome.UNAVAILABLE:
                self._down = True
            ok = ok and result.ok
        if not ok:
            self._dirty = True
        return ok

    async def _async_send(self, alert_id: str, group: _Wanted,
                          now_lit: set[str]) -> tuple[set[str], bool]:
        """Start or replace the alert's hold. Returns the lights Room Routines refused, and
        whether the hold is now as sent."""
        if self._down:
            return set(), False
        rr = self._rr
        source = source_for(alert_id)
        lights, looks = dict(group.lights), dict(group.looks)
        request = repr(sorted(lights.items()))
        refused: set[str] = set()
        known = self._refusals.get(alert_id)
        if known is not None and (known.request, known.generation) == (request,
                                                                       self._generation):
            # Refused before, nothing changed since: don't ask again.
            refused = set(known.lights)
            lights = {k: v for k, v in lights.items() if k not in refused}
            looks = {k: v for k, v in looks.items() if k not in refused}
        else:
            self._refusals.pop(alert_id, None)
        while lights:
            old = self._sent.get(alert_id)
            changed = old is None or old.lights != lights
            flash = (group.flash and changed) or (not changed and old is not None and old.flash)
            effect = self._effect(alert_id, looks)
            result = await rr.async_start(source, lights, name=self.alert_name(alert_id),
                                          flash=flash, effect=effect)
            if result.ok:
                self._record(alert_id, _Hold(lights, flash, effect), now_lit)
                self._played(group, lights)
                return refused, True
            if result.outcome is Outcome.UNAVAILABLE:
                _LOGGER.debug("Room Routines is unavailable: %s not sent (%s)", source,
                              result.reason)
                self._down = True
                return refused, False
            # Refused: Room Routines' rooms were just read again. Keep what it can hold now.
            holdable = rr.holdable()
            keep = {light: look for light, look in lights.items() if light in holdable}
            if keep == lights:  # refused for some other reason: nothing can be kept
                keep = {}
            _LOGGER.warning("Alert %s: Room Routines refused its room lights (%s)%s; not asked "
                            "again until they or Room Routines change", alert_id, result.reason,
                            "; sending the others" if keep else "")
            refused |= set(lights) - set(keep)
            self._refusals[alert_id] = _Refusal(request, self._generation, frozenset(refused))
            lights = keep
            looks = {light: looks[light] for light in keep}
        if alert_id not in self._sent:
            return refused, True  # nothing held: nothing to end
        return refused, await self._async_end(alert_id, now_lit)

    def _played(self, group: _Wanted, sent: Mapping[str, Any]) -> None:
        """The hold went through: its new tokens are seen, its brightens start."""
        for light, token in group.tokens.items():
            if light in sent:
                self._tokens[light] = token
        for light, (token, brightness, seconds) in group.brightens.items():
            if light in sent:
                self._start_brighten(light, token, brightness, seconds)

    async def _async_end(self, alert_id: str, now_lit: set[str]) -> bool:
        if self._down:
            return False
        result = await self._rr.async_end(source_for(alert_id))
        if result.ok:
            self._record(alert_id, None, now_lit)
            self._refusals.pop(alert_id, None)
        else:
            _LOGGER.debug("Ending %s failed: %s", source_for(alert_id), result.reason)
            if result.outcome is Outcome.UNAVAILABLE:
                self._down = True
        return result.ok

    def _record(self, alert_id: str, hold: _Hold | None, now_lit: set[str]) -> None:
        old = self._sent.pop(alert_id, None)
        if old is not None:
            now_lit.difference_update(old.lights)
        if hold is not None:
            self._sent[alert_id] = hold
        # A light another alert holds now stays lit.
        for other in self._sent.values():
            now_lit.update(other.lights)

    # --- repair issues ------------------------------------------------------------------------

    def _clear_stale_issues(self) -> None:
        """Once per start: this driver's issues a previous run left (a deleted alert's) go."""
        if not self._first:
            return
        self._first = False
        keep = {f"{ISSUE_NEEDED}_{a}" for a in self._needed} \
            | {f"{ISSUE_NOT_HOLDABLE}_{a}" for a in self._issues}
        delete_stale_issues(self.hass, (f"{ISSUE_NEEDED}_", f"{ISSUE_NOT_HOLDABLE}_"), keep)

    def _update_needed(self, alert_ids: set[str]) -> None:
        """One issue per alert while Room Routines (0.18.1 or later) isn't there to hold its
        lights."""
        for alert_id in self._needed - alert_ids:
            ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_NEEDED}_{alert_id}")
        for alert_id in alert_ids - self._needed:
            ir.async_create_issue(
                self.hass, DOMAIN, f"{ISSUE_NEEDED}_{alert_id}", is_fixable=False,
                is_persistent=False, severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_NEEDED,
                translation_placeholders={"alert": self.alert_name(alert_id)})
        self._needed = set(alert_ids)

    def _update_issues(self, not_holdable: Mapping[str, set[str]]) -> None:
        current = {alert_id: tuple(sorted(lights))
                   for alert_id, lights in not_holdable.items() if lights}
        for alert_id in set(self._issues) - set(current):
            ir.async_delete_issue(self.hass, DOMAIN, f"{ISSUE_NOT_HOLDABLE}_{alert_id}")
        for alert_id, lights in current.items():
            if self._issues.get(alert_id) == lights:
                continue
            ir.async_create_issue(
                self.hass, DOMAIN, f"{ISSUE_NOT_HOLDABLE}_{alert_id}", is_fixable=False,
                is_persistent=False, severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_NOT_HOLDABLE,
                translation_placeholders={"alert": self.alert_name(alert_id),
                                          "lights": ", ".join(lights)})
        self._issues = current
