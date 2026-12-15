"""The engine: a pure function from (house, condition answers, calendar events, a press, runtime
state, now) to what every alert shows, the runtime state to store, effects, claims per output kind
and their arbitration, and the next time to run.

Per alert, with its effective blocks (its own, then house blocks of kinds it lacks):

1. a press, if it is for this alert: reactions in block order, decided with the state at press
   time (the alert's previous ``Shown``); the first that handles the gesture wins; its slice change
   applies at once; ``consume`` reaches the winning input. None handles it: a log effect.
2. inputs propose; per-proposal modifiers may hide or change each proposal; the most urgent
   visible proposal wins (equal urgency keeps block order);
3. whole-alert modifiers (``runs_last`` kinds after the others) hold or cap what it shows;
4. outputs turn it into claims; each output kind arbitrates its claims.

Failures: a block that raises is logged and named in the alert's reason. A failed input proposes
nothing; a failed modifier holds the alert's previous ``Shown`` (fail closed); a failed reaction
does nothing; a failed output is skipped. Unknown kinds are skipped.

Modes: ``off`` shows off and holds nothing (its outputs still say which targets it owns, unlit);
``log_only`` computes everything, its claims are not live and its effects are dry runs.

No block kind is named here: what a block does is its own business.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, tzinfo
from typing import Any

from .arbitration import Decision
from .blocks.base import BlockKind, EvalContext, Needs, Scope, Stage, UnknownBlock
from .catalogue import Catalogue
from .model import (
    Alert,
    AlertState,
    CalendarEvent,
    Claim,
    ConditionAnswer,
    Effect,
    House,
    Log,
    LookSet,
    Mode,
    Press,
    Proposal,
    Shown,
)
from .state import AlertRuntime, RuntimeState, Slice


@dataclass(frozen=True)
class EngineInput:
    now: datetime
    tz: tzinfo
    runtime: RuntimeState = field(default_factory=RuntimeState)
    conditions: Mapping[str, ConditionAnswer] = field(default_factory=dict)
    calendars: Mapping[str, tuple[CalendarEvent, ...]] = field(default_factory=dict)
    press: Press | None = None
    restart: bool = False  # the first evaluation after a start: catch-up, no flashes


@dataclass(frozen=True)
class BlockError:
    alert_id: str
    block_id: str
    kind: str
    stage: str
    message: str

    def describe(self) -> str:
        return f"{self.kind} ({self.block_id}) failed in {self.stage}: {self.message}"


@dataclass(frozen=True)
class AlertResult:
    shown: Shown
    previous: Shown | None
    changed: bool  # state, visibility or occurrence differs from the previous evaluation
    claims: tuple[Claim, ...] = ()
    errors: tuple[BlockError, ...] = ()
    next_run: datetime | None = None


@dataclass(frozen=True)
class EngineResult:
    alerts: Mapping[str, AlertResult]
    runtime: RuntimeState
    effects: tuple[Effect, ...]
    claims: Mapping[str, tuple[Claim, ...]]  # by output kind
    decisions: Mapping[str, Decision]  # by output kind: target -> winning claim or None
    next_run: datetime | None
    press_handled: bool | None = None  # None when there was no press

    @property
    def errors(self) -> tuple[BlockError, ...]:
        return tuple(e for result in self.alerts.values() for e in result.errors)


class _ModifierFailed(Exception):
    def __init__(self, error: BlockError) -> None:
        self.error = error


def _earliest(*times: datetime | None) -> datetime | None:
    present = [t for t in times if t is not None]
    return min(present) if present else None


class Engine:
    def __init__(self, catalogue: Catalogue) -> None:
        self.catalogue = catalogue

    def needs(self, house: House) -> Needs:
        """What every alert needs (conditions to evaluate, calendars to fetch), from settings
        alone, so the HA layer can subscribe before the first evaluation."""
        needs = Needs()
        for alert in house.alerts:
            for block in self.catalogue.effective_blocks(alert, house):
                needs = needs + block.needs()
        return needs

    def evaluate(self, house: House, inp: EngineInput) -> EngineResult:
        runtime = inp.runtime
        results: dict[str, AlertResult] = {}
        effects: list[Effect] = []
        claims: dict[str, list[Claim]] = {}
        arbiters: dict[str, Callable[[Any], Decision]] = {}
        press_handled: bool | None = None
        if inp.press is not None and house.alert(inp.press.alert_id) is None:
            press_handled = False
            effects.append(Log(alert_id=inp.press.alert_id,
                               message=f"{inp.press.gesture}: no alert {inp.press.alert_id!r}"))
        for index, alert in enumerate(house.alerts):
            run = _AlertRun(self.catalogue, house, alert, index, inp, runtime.alert(alert.id))
            alert_runtime, result, handled = run.evaluate()
            runtime = runtime.with_alert(alert.id, alert_runtime)
            results[alert.id] = result
            effects.extend(run.effects)
            if handled is not None:
                press_handled = handled
            for claim in result.claims:
                claims.setdefault(claim.output_kind, []).append(claim)
            for block in run.blocks:
                if Stage.OUTPUT in block.stages and block.output_kind:
                    arbiters.setdefault(block.output_kind, type(block).arbitrate)
        decisions = {kind: arbiters[kind](kind_claims) for kind, kind_claims in claims.items()}
        return EngineResult(
            alerts=results, runtime=runtime, effects=tuple(effects),
            claims={kind: tuple(c) for kind, c in claims.items()}, decisions=decisions,
            next_run=_earliest(*(r.next_run for r in results.values())),
            press_handled=press_handled,
        )


class _AlertRun:
    """One alert's evaluation. Holds the slices as they change."""

    def __init__(self, catalogue: Catalogue, house: House, alert: Alert, index: int,
                 inp: EngineInput, runtime: AlertRuntime) -> None:
        self.house = house
        self.alert = alert
        self.index = index
        self.inp = inp
        self.runtime = runtime
        self.mode = runtime.mode
        self.previous = runtime.shown
        self.blocks = [b for b in catalogue.effective_blocks(alert, house)
                       if not isinstance(b, UnknownBlock)]
        self.all_ids = {b.id for b in alert.blocks} | {b.id for b in house.house_blocks}
        self.slices: dict[str, Slice] = dict(runtime.blocks)
        self.effects: list[Effect] = []
        self.errors: list[BlockError] = []

    # --- helpers -----------------------------------------------------------------------------

    def ctx(self, block: BlockKind) -> EvalContext:
        stored = self.slices.get(block.id, {})
        return EvalContext(
            now=self.inp.now, tz=self.inp.tz, alert=self.alert, block_id=block.id,
            settings=block.settings, slice=type(block).slice_from_dict(stored), mode=self.mode,
            priority=self.index, previous=self.previous, restart=self.inp.restart,
            press=self.inp.press if self._pressed else None,
            default_snooze_minutes=self.house.default_snooze_minutes,
            conditions=self.inp.conditions, calendars=self.inp.calendars,
        )

    def store(self, block: BlockKind, data: Slice) -> None:
        self.slices[block.id] = type(block).slice_to_dict(data)

    def fail(self, block: BlockKind, stage: str, err: Exception) -> BlockError:
        error = BlockError(self.alert.id, block.id, block.kind, stage,
                           f"{type(err).__name__}: {err}")
        self.errors.append(error)
        self.effects.append(Log(alert_id=self.alert.id, block_id=block.id, level="error",
                                message=error.describe()))
        return error

    def effect(self, block: BlockKind, effect: Effect) -> Effect:
        return replace(effect, alert_id=self.alert.id, block_id=effect.block_id or block.id,
                       dry_run=effect.dry_run or self.mode is not Mode.LIVE)

    def staged(self, stage: Stage, scope: Scope | None = None) -> list[BlockKind]:
        blocks = [b for b in self.blocks if stage in b.stages and (scope is None or b.scope is scope)]
        if stage is Stage.MODIFIER and scope is Scope.ALERT:
            blocks.sort(key=lambda b: b.runs_last)  # stable: block order otherwise
        return blocks

    @property
    def _pressed(self) -> bool:
        return self.inp.press is not None and self.inp.press.alert_id == self.alert.id

    # --- the run -----------------------------------------------------------------------------

    def evaluate(self) -> tuple[AlertRuntime, AlertResult, bool | None]:
        handled: bool | None = None
        if self.mode is Mode.OFF:
            shown = Shown.off(self._off_since(), "Mode is off")
            if self._pressed:
                handled = False
                self.effects.append(Log(alert_id=self.alert.id, dry_run=True,
                                        message=f"{self.inp.press.gesture}: the alert is off"))
        else:
            if self._pressed:
                handled = self.press()
            try:
                shown = self.show()
            except _ModifierFailed:
                # Fail closed: show what it showed before, never something wrong.
                shown = replace(self.previous or Shown.off(self.inp.now), reason="Held")
                self.slices = dict(self._slices_before_show)
        claims = self.render(shown)
        next_run = self.next_run()
        if self.errors:
            notes = "; ".join(e.describe() for e in self.errors)
            shown = replace(shown, reason=f"{shown.reason}; {notes}" if shown.reason else notes)
        runtime = AlertRuntime(
            mode=self.mode, state=shown.state, since=shown.since, shown=shown,
            lit=self.runtime.lit,
            blocks={k: v for k, v in self.slices.items() if k in self.all_ids},
        )
        previous = self.previous
        changed = previous is None or (previous.state, previous.visible, previous.key) != (
            shown.state, shown.visible, shown.key)
        return runtime, AlertResult(shown, previous, changed, tuple(claims), tuple(self.errors),
                                    next_run), handled

    def press(self) -> bool:
        press = self.inp.press
        assert press is not None
        state = self.previous.state if self.previous else AlertState.OFF
        for block in self.staged(Stage.REACTION):
            try:
                result = block.react(self.ctx(block), press.gesture)
            except Exception as err:  # noqa: BLE001 - a failed reaction does nothing
                self.fail(block, Stage.REACTION, err)
                continue
            if not result.handled:
                continue
            self.store(block, result.slice)
            self.effects.extend(self.effect(block, e) for e in result.effects)
            if result.consume:
                self.consume()
            return True
        self.effects.append(Log(alert_id=self.alert.id, dry_run=self.mode is not Mode.LIVE,
                                message=f"{press.gesture} in {state.value}: nothing to do here"))
        return False

    def consume(self) -> None:
        """Tell the input whose proposal the alert was showing that it was acknowledged."""
        shown = self.previous
        if shown is None or shown.source_block_id is None or shown.key is None:
            return
        block = next((b for b in self.blocks
                      if b.id == shown.source_block_id and Stage.INPUT in b.stages), None)
        if block is None:
            return
        proposal = Proposal(shown.source_block_id, shown.state, shown.key,
                            shown.since or self.inp.now, shown.reason, shown.looks)
        try:
            self.store(block, block.consume(self.ctx(block), proposal))
        except Exception as err:  # noqa: BLE001
            self.fail(block, "consume", err)

    def show(self) -> Shown:
        self._slices_before_show = dict(self.slices)
        proposals: list[Proposal | None] = []
        for block in self.staged(Stage.INPUT):
            try:
                proposed = block.propose(self.ctx(block))
            except Exception as err:  # noqa: BLE001 - a failed input proposes nothing
                self.fail(block, Stage.INPUT, err)
                continue
            self.store(block, proposed.slice)
            if proposed.proposal is not None and proposed.proposal.state is not AlertState.OFF:
                proposals.append(proposed.proposal)

        for block in self.staged(Stage.MODIFIER, Scope.PROPOSAL):
            kept: list[Proposal | None] = []
            for proposal in proposals:
                try:
                    modified = block.modify(self.ctx(block), proposal)
                except Exception as err:  # noqa: BLE001
                    raise _ModifierFailed(self.fail(block, Stage.MODIFIER, err)) from err
                self.store(block, modified.slice)
                kept.append(modified.value)
            proposals = [p for p in kept if p is not None and p.state is not AlertState.OFF]

        shown = self.pick(proposals)
        for block in self.staged(Stage.MODIFIER, Scope.ALERT):
            try:
                modified = block.modify(self.ctx(block), shown)
            except Exception as err:  # noqa: BLE001
                raise _ModifierFailed(self.fail(block, Stage.MODIFIER, err)) from err
            self.store(block, modified.slice)
            shown = modified.value
        return shown

    def pick(self, proposals: list[Proposal]) -> Shown:
        if not proposals:
            return Shown.off(self._off_since(), "Nothing to show")
        winner = max(proposals, key=lambda p: p.state.urgency)  # first of equals: block order
        since = winner.since
        previous = self.previous
        if previous is not None and (previous.state, previous.key, previous.source_block_id) == (
                winner.state, winner.key, winner.source_block_id) and previous.since is not None:
            since = previous.since  # the same occurrence keeps its since (also over a restart)
        looks = winner.looks
        if looks is None:
            look = self.alert.look_for(winner.state)
            looks = LookSet.single(look) if look else None
        return Shown(winner.state, since, visible=True, looks=looks, reason=winner.reason,
                     key=winner.key, source_block_id=winner.source_block_id)

    def render(self, shown: Shown) -> list[Claim]:
        claims: list[Claim] = []
        for block in self.staged(Stage.OUTPUT):
            try:
                rendered = block.render(self.ctx(block), shown)
            except Exception as err:  # noqa: BLE001 - a failed output is skipped
                self.fail(block, Stage.OUTPUT, err)
                continue
            claims.extend(replace(c, alert_id=self.alert.id, priority=self.index,
                                  output_kind=block.output_kind or c.output_kind,
                                  live=self.mode is Mode.LIVE) for c in rendered)
        return claims

    def next_run(self) -> datetime | None:
        if self.mode is Mode.OFF:
            return None
        times = []
        for block in self.blocks:
            try:
                times.append(block.next_run(self.ctx(block)))
            except Exception as err:  # noqa: BLE001
                self.fail(block, "next_run", err)
        return _earliest(*times)

    def _off_since(self) -> datetime:
        if self.previous is not None and self.previous.state is AlertState.OFF \
                and self.previous.since is not None:
            return self.previous.since
        return self.inp.now
