"""The engine: a pure function from (house, condition answers, calendar events, a press, Test
overrides, runtime state, now) to what every alert shows, the runtime state to store, effects,
claims per output kind and their arbitration, and the next time to run.

Per alert, with its effective blocks (its own, then house blocks of kinds it lacks):

1. a press, if it is for this alert: reactions in block order, decided with the state at press
   time (the alert's previous ``Shown``); the first that handles the gesture wins; its slice change
   applies at once (``live`` only: in ``log_only`` the result is reported as "would" and nothing
   changes); ``consume`` reaches the winning input. None handles it: a log effect.
2. inputs propose; per-proposal modifiers may hide or change each proposal; the most urgent
   visible proposal wins (equal urgency keeps block order);
3. whole-alert modifiers (``runs_last`` kinds after the others) hold or cap what it shows;
4. outputs turn it into claims; each output kind arbitrates its claims (with the targets its
   driver has lit, ``RuntimeState.lit``).

A Test override (``EngineInput.tests``) also renders that alert's outputs with a synthetic
``Shown``, in any mode; its claims are live, ``test=True``, priority -1. Never stored.

Failures: a block that raises is reported in ``AlertResult.errors`` (and logged), never in the
``Shown`` (its reason is a sensor attribute others see). A failed input proposes nothing; a failed
modifier holds the alert's previous ``Shown`` (fail closed) for at most ``HOLD_CAP``, after which
the alert is evaluated as if that modifier were absent (the error stays); a failed reaction does
nothing; a failed output is skipped. Blocks whose stored settings no longer validate are skipped
(a modifier's value passes through) and reported. Unknown kinds are skipped.

Modes: ``off`` shows off and **forgets what the inputs remember**: its input blocks' slices are
dropped, so no stale latch fires when it's turned back on; the other blocks' slices (an
Acknowledge's set) are kept; its outputs still render (unlit, not live). ``log_only`` computes
everything; its claims are not live and its effects are dry runs.

No block kind is named here: what a block does is its own business.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, tzinfo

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
    TestOverride,
)
from .state import AlertRuntime, RuntimeState, Slice

HOLD_CAP = timedelta(hours=1)  # a failing modifier holds the previous Shown at most this long


@dataclass(frozen=True)
class EngineInput:
    now: datetime
    tz: tzinfo
    runtime: RuntimeState = field(default_factory=RuntimeState)
    conditions: Mapping[str, ConditionAnswer] = field(default_factory=dict)
    calendars: Mapping[str, tuple[CalendarEvent, ...]] = field(default_factory=dict)
    calendar_status: Mapping[str, str] = field(default_factory=dict)  # block id -> problem
    press: Press | None = None
    tests: Mapping[str, TestOverride] = field(default_factory=dict)  # alert id -> override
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
    # The whole Shown differs from the previous one (state, since, looks, cap, holds, reason...):
    # the sensor and its attributes need an update. Compare ``shown.state`` for state changes.
    changed: bool
    claims: tuple[Claim, ...] = ()
    test_claims: tuple[Claim, ...] = ()
    errors: tuple[BlockError, ...] = ()
    notes: tuple[str, ...] = ()
    next_run: datetime | None = None
    held: bool = False  # a failing modifier is holding the previous Shown


@dataclass(frozen=True)
class EngineResult:
    alerts: Mapping[str, AlertResult]
    runtime: RuntimeState
    effects: tuple[Effect, ...]
    claims: Mapping[str, tuple[Claim, ...]]  # by output kind (Test claims included)
    decisions: Mapping[str, Decision]  # by output kind: target -> winning claim or None
    next_run: datetime | None
    press_handled: bool | None = None  # None when there was no press
    # The first evaluation after a start: drivers prime their last-sent cache (flash tokens)
    # from these decisions without flashing.
    restart: bool = False

    @property
    def errors(self) -> tuple[BlockError, ...]:
        return tuple(e for result in self.alerts.values() for e in result.errors)


class _ModifierFailed(Exception):
    def __init__(self, block: BlockKind) -> None:
        self.block = block


def _earliest(*times: datetime | None) -> datetime | None:
    present = [t for t in times if t is not None]
    return min(present) if present else None


class Engine:
    def __init__(self, catalogue: Catalogue) -> None:
        self.catalogue = catalogue

    def needs(self, house: House) -> Needs:
        """What every alert needs (conditions to evaluate, calendars to fetch), from settings
        alone, so the HA layer can subscribe before the first evaluation. Deduplicated: a house
        block used by several alerts is one condition."""
        conditions: dict[str, object] = {}
        calendars: dict[tuple[str, str, int], object] = {}
        for alert in house.alerts:
            for block in self.catalogue.effective_blocks(alert, house):
                if block.errors:
                    continue
                needs = block.needs()
                for need in needs.conditions:
                    conditions.setdefault(need.id, need)
                for cal in needs.calendars:
                    calendars.setdefault((cal.block_id, cal.entity_id, cal.days_ahead), cal)
        return Needs(tuple(conditions.values()), tuple(calendars.values()))  # type: ignore[arg-type]

    def evaluate(self, house: House, inp: EngineInput) -> EngineResult:
        runtime = inp.runtime
        results: dict[str, AlertResult] = {}
        effects: list[Effect] = []
        claims: dict[str, list[Claim]] = {}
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
            for claim in (*result.claims, *result.test_claims):
                claims.setdefault(claim.output_kind, []).append(claim)
        decisions = {
            kind: self.catalogue.arbiter(kind)(claims.get(kind, ()), runtime.lit_targets(kind),
                                               inp.restart)
            for kind in sorted(set(claims) | set(runtime.lit))
        }
        return EngineResult(
            alerts=results, runtime=runtime, effects=tuple(effects),
            claims={kind: tuple(c) for kind, c in claims.items()}, decisions=decisions,
            next_run=_earliest(*(r.next_run for r in results.values())),
            press_handled=press_handled, restart=inp.restart,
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
        effective = [b for b in catalogue.effective_blocks(alert, house)
                     if not isinstance(b, UnknownBlock)]
        self.invalid = [b for b in effective if b.errors]
        self.blocks = [b for b in effective if not b.errors]
        self.all_ids = {b.id for b in alert.blocks} | {b.id for b in house.house_blocks}
        self.slices: dict[str, Slice] = dict(runtime.blocks)
        self.effects: list[Effect] = []
        self.errors: list[BlockError] = []
        self.notes: list[str] = []
        self.skip: set[str] = set()  # modifiers skipped after a hold ran out
        self.inputs = {b.id for b in effective if Stage.INPUT in b.stages}
        self.proposed: tuple[Proposal, ...] = ()  # this evaluation's input proposals
        self.held_since = runtime.held_since

    # --- helpers -----------------------------------------------------------------------------

    def ctx(self, block: BlockKind, shown: Shown | None = None, priority: int | None = None,
            mode: Mode | None = None) -> EvalContext:
        stored = self.slices.get(block.id, {})
        return EvalContext(
            now=self.inp.now, tz=self.inp.tz, alert=self.alert, block_id=block.id,
            settings=block.settings, slice=type(block).slice_from_dict(stored),
            mode=mode or self.mode, priority=self.index if priority is None else priority,
            previous=self.previous, restart=self.inp.restart,
            press=self.inp.press if self._pressed else None,
            default_snooze_minutes=self.house.default_snooze_minutes,
            conditions=self.inp.conditions, calendars=self.inp.calendars,
            calendar_statuses=self.inp.calendar_status, shown=shown, proposals=self.proposed,
            lights=self.house.lights,
        )

    def store(self, block: BlockKind, data: Slice) -> None:
        self.slices[block.id] = type(block).slice_to_dict(data)

    def fail(self, block: BlockKind, stage: str, message: str) -> BlockError:
        error = BlockError(self.alert.id, block.id, block.kind, stage, message)
        self.errors.append(error)
        self.effects.append(Log(alert_id=self.alert.id, block_id=block.id, level="error",
                                message=error.describe()))
        return error

    def raised(self, block: BlockKind, stage: str, err: Exception) -> BlockError:
        return self.fail(block, stage, f"{type(err).__name__}: {err}")

    def effect(self, block: BlockKind, effect: Effect) -> Effect:
        return replace(effect, alert_id=self.alert.id, block_id=effect.block_id or block.id,
                       dry_run=effect.dry_run or self.mode is not Mode.LIVE)

    def collect(self, block: BlockKind, notes: tuple[str, ...], effects: tuple[Effect, ...],
                into_effects: list[Effect]) -> None:
        for note in notes:
            self.notes.append(f"{block.kind} ({block.id}): {note}")
            into_effects.append(Log(alert_id=self.alert.id, block_id=block.id, level="debug",
                                    message=f"{block.kind}: {note}"))
        into_effects.extend(self.effect(block, e) for e in effects)

    def staged(self, stage: Stage, scope: Scope | None = None) -> list[BlockKind]:
        blocks = [b for b in self.blocks if stage in b.stages and (scope is None or b.scope is scope)
                  and b.id not in self.skip]
        if stage is Stage.MODIFIER and scope is Scope.ALERT:
            blocks.sort(key=lambda b: b.runs_last)  # stable: block order otherwise
        return blocks

    @property
    def _pressed(self) -> bool:
        return self.inp.press is not None and self.inp.press.alert_id == self.alert.id

    # --- the run -----------------------------------------------------------------------------

    def evaluate(self) -> tuple[AlertRuntime, AlertResult, bool | None]:
        for block in self.invalid:
            self.fail(block, "settings", "; ".join(
                f"{e.path}: {e.message}" if e.path else e.message for e in block.errors))
        handled: bool | None = None
        held = False
        if self.mode is Mode.OFF:
            shown = Shown.off(self._off_since(), "Mode is off")
            # Off forgets what the inputs remember (a latch, a held occurrence), so nothing stale
            # fires when it's turned back on; other blocks (an acknowledged set) keep theirs.
            self.slices = {k: v for k, v in self.slices.items() if k not in self.inputs}
            self.held_since = None
            if self._pressed:
                handled = False
                self.effects.append(Log(alert_id=self.alert.id, dry_run=True,
                                        message=f"{self.inp.press.gesture}: the alert is off"))
        else:
            if self._pressed:
                handled = self.press()
            shown, held = self.show_or_hold()
        claims = self.render(shown)
        test_claims = self.render_test()
        next_run = self.next_run(shown)
        runtime = AlertRuntime(
            mode=self.mode, state=shown.state, since=shown.since, shown=shown,
            held_since=self.held_since,
            blocks={k: v for k, v in self.slices.items() if k in self.all_ids},
        )
        return runtime, AlertResult(
            shown, self.previous, self.previous != shown, tuple(claims), tuple(test_claims),
            tuple(self.errors), tuple(self.notes), next_run, held), handled

    def show_or_hold(self) -> tuple[Shown, bool]:
        """Evaluate; if a modifier fails, hold the previous Shown (fail closed) until the hold is
        ``HOLD_CAP`` old, then evaluate without the failing modifier(s)."""
        before = dict(self.slices)
        errors_before, effects_before, notes_before = (
            list(self.errors), list(self.effects), list(self.notes))
        kept_errors: list[BlockError] = []  # the failing modifiers', kept across a retry
        kept_logs: list[Effect] = []
        while True:
            self.slices = dict(before)
            self.errors = errors_before + kept_errors
            self.effects = effects_before + kept_logs
            self.notes = list(notes_before)
            show_effects: list[Effect] = []
            try:
                shown = self.show(show_effects)
            except _ModifierFailed as failed:
                kept_errors.append(self.errors[-1])
                kept_logs.append(self.effects[-1])
                if self.held_since is None:
                    self.held_since = self.inp.now
                if self.inp.now - self.held_since < HOLD_CAP:
                    self.slices = before
                    return self.previous or Shown.off(self.inp.now), True
                self.skip.add(failed.block.id)  # the hold ran out: carry on without it
                continue
            self.effects.extend(show_effects)
            if not self.skip:
                self.held_since = None
            return shown, False

    def press(self) -> bool:
        press = self.inp.press
        assert press is not None
        state = self.previous.state if self.previous else AlertState.OFF
        would = self.mode is not Mode.LIVE
        for block in self.staged(Stage.REACTION):
            try:
                result = block.react(self.ctx(block), press.gesture)
            except Exception as err:  # noqa: BLE001 - a failed reaction does nothing
                self.raised(block, Stage.REACTION, err)
                continue
            if not result.handled:
                continue
            self.effects.extend(self.effect(block, e) for e in result.effects)
            if would:
                # log_only: report what would have happened; change nothing.
                self.effects.append(Log(alert_id=self.alert.id, block_id=block.id, dry_run=True,
                                        message=f"{press.gesture} in {state.label}: "
                                                f"would be handled by {block.title or block.kind}"))
                return True
            self.store(block, result.slice)
            if result.consume:
                self.consume()
            return True
        self.effects.append(Log(alert_id=self.alert.id, dry_run=would,
                                message=f"{press.gesture} in {state.label}: nothing to do here"))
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
            self.raised(block, "consume", err)

    def show(self, effects: list[Effect]) -> Shown:
        self.proposed = ()
        proposals: list[Proposal | None] = []
        for block in self.staged(Stage.INPUT):
            try:
                proposed = block.propose(self.ctx(block))
            except Exception as err:  # noqa: BLE001 - a failed input proposes nothing
                self.raised(block, Stage.INPUT, err)
                continue
            self.store(block, proposed.slice)
            self.collect(block, proposed.notes, proposed.effects, effects)
            if proposed.proposal is not None and proposed.proposal.state is not AlertState.OFF:
                proposals.append(proposed.proposal)
        self.proposed = tuple(p for p in proposals if p is not None)

        for block in self.staged(Stage.MODIFIER, Scope.PROPOSAL):
            kept: list[Proposal | None] = []
            for proposal in proposals:
                try:
                    modified = block.modify(self.ctx(block), proposal)
                except Exception as err:  # noqa: BLE001
                    self.raised(block, Stage.MODIFIER, err)
                    raise _ModifierFailed(block) from err
                self.store(block, modified.slice)
                self.collect(block, modified.notes, modified.effects, effects)
                kept.append(modified.value)
            proposals = [p for p in kept if p is not None and p.state is not AlertState.OFF]

        shown = self.pick(proposals)
        for block in self.staged(Stage.MODIFIER, Scope.ALERT):
            try:
                modified = block.modify(self.ctx(block), shown)
            except Exception as err:  # noqa: BLE001
                self.raised(block, Stage.MODIFIER, err)
                raise _ModifierFailed(block) from err
            self.store(block, modified.slice)
            self.collect(block, modified.notes, modified.effects, effects)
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
        return Shown(winner.state, since, visible=True,
                     looks=winner.looks or self._alert_looks(winner.state), reason=winner.reason,
                     key=winner.key, source_block_id=winner.source_block_id)

    def render(self, shown: Shown) -> list[Claim]:
        claims: list[Claim] = []
        for block in self.staged(Stage.OUTPUT):
            try:
                rendered = block.render(self.ctx(block, shown), shown)
            except Exception as err:  # noqa: BLE001 - a failed output is skipped
                self.raised(block, Stage.OUTPUT, err)
                continue
            claims.extend(replace(c, alert_id=self.alert.id, priority=self.index,
                                  output_kind=block.output_kind or c.output_kind,
                                  live=self.mode is Mode.LIVE, test=False) for c in rendered)
        return claims

    def render_test(self) -> list[Claim]:
        """The page's Test: this alert's outputs with a synthetic Shown, in any mode."""
        test = self.inp.tests.get(self.alert.id)
        if test is None or test.expires_at <= self.inp.now:
            return []
        looks = test.looks or self._alert_looks(test.state)
        # since None, key "test:<token>": stable for the whole Test, so an output that derives its
        # flash token from the key flashes once per Test, not on every evaluation.
        shown = Shown(test.state, None, visible=looks is not None, looks=looks,
                      reason="Test", key=f"test:{test.token}")
        claims: list[Claim] = []
        for block in self.staged(Stage.OUTPUT):
            try:
                rendered = block.render(self.ctx(block, shown, priority=-1, mode=Mode.LIVE), shown)
            except Exception as err:  # noqa: BLE001
                self.raised(block, "test", err)
                continue
            claims.extend(replace(c, alert_id=self.alert.id, priority=-1,
                                  output_kind=block.output_kind or c.output_kind,
                                  live=True, test=True) for c in rendered)
        return claims

    def next_run(self, shown: Shown) -> datetime | None:
        test = self.inp.tests.get(self.alert.id)
        test_end = test.expires_at if test and test.expires_at > self.inp.now else None
        if self.mode is Mode.OFF:
            return test_end
        times = [test_end]
        if self.held_since is not None and not self.skip:
            times.append(self.held_since + HOLD_CAP)
        for block in self.blocks:
            try:
                times.append(block.next_run(self.ctx(block, shown)))
            except Exception as err:  # noqa: BLE001
                self.raised(block, "next_run", err)
        return _earliest(*times)

    def _alert_looks(self, state: AlertState) -> LookSet | None:
        look = self.alert.look_for(state)
        return LookSet.single(look) if look else None

    def _off_since(self) -> datetime:
        if self.previous is not None and self.previous.state is AlertState.OFF \
                and self.previous.since is not None:
            return self.previous.since
        return self.inp.now
