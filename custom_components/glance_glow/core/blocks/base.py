"""What a block kind is: its stages, schema and hooks, and the context the engine hands it.

A kind is a subclass of ``BlockKind`` in its own module under ``core/blocks/``; the catalogue finds
it there (see ``core/catalogue.py``). One instance per configured block, holding its id and its
validated settings. Hooks are pure: they read the ``EvalContext`` (which carries the block's slice
of runtime state) and return new values and a new slice. Blocks never call Home Assistant: they
return effects (``RunAction``, ``Flash``, ``Log``) and claims, which the HA layer carries out.

Hooks per stage (a kind implements those of its ``stages``):

- input: ``propose(ctx) -> Proposed``; optional ``consume(ctx, proposal) -> slice`` (an
  acknowledge reached this input: a latch clears itself, a calendar remembers the occurrence).
- modifier, scope ``proposal`` (before the pick): ``modify(ctx, proposal) -> Modified`` whose
  value is the proposal, changed, or None to hide it. Called once per proposal, so not at all
  when nothing is proposed: prune your slice on the next call.
- modifier, scope ``alert`` (after the pick): ``modify(ctx, shown) -> Modified`` whose value is a
  ``Shown``.
- reaction: ``react(ctx, gesture) -> ReactResult``.
- output: ``render(ctx, shown) -> Claims``; ``look_capabilities(settings, states)``.
- any: ``next_run(ctx)`` (when to evaluate again), ``needs(settings)`` (what to subscribe to,
  from settings only, before the first evaluation).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, tzinfo
from enum import StrEnum
from typing import Any, ClassVar

from ..arbitration import Decision, first_live_claim_wins
from ..clock import local_datetime, start_of_day
from ..model import (
    UNKNOWN,
    Alert,
    AlertState,
    CalendarEvent,
    Claim,
    Claims,
    ConditionAnswer,
    Effect,
    LightSettings,
    LookSet,
    Mode,
    Press,
    Proposal,
    ReactResult,
    Shown,
)
from ..schema import (
    FieldError,
    Schema,
    condition_id,
    example_settings,
    iter_conditions,
    normalise,
    value_at,
)

Slice = Mapping[str, Any]


class Stage(StrEnum):
    INPUT = "input"
    MODIFIER = "modifier"
    REACTION = "reaction"
    OUTPUT = "output"


STAGE_ORDER = (Stage.INPUT, Stage.MODIFIER, Stage.REACTION, Stage.OUTPUT)


class Scope(StrEnum):
    PROPOSAL = "proposal"  # before the pick: may hide or change one proposal
    ALERT = "alert"  # after the pick: may hold or cap what the alert shows


@dataclass(frozen=True)
class ConditionNeed:
    """A condition the HA layer must evaluate (and watch) for this block."""

    id: str
    block_id: str
    path: str
    conditions: list[dict[str, Any]]


@dataclass(frozen=True)
class CalendarNeed:
    """Events of ``entity_id`` in the half-open window
    ``[start_of(today), start_of(today + days_ahead + 1))`` (local days; ``days_ahead`` is the
    block's largest "days before"). ``window`` computes it, DST-safe."""

    block_id: str
    entity_id: str
    days_ahead: int

    def window(self, today: date, tz: tzinfo) -> tuple[datetime, datetime]:
        return (start_of_day(today, tz),
                start_of_day(today + timedelta(days=self.days_ahead + 1), tz))


@dataclass(frozen=True)
class Needs:
    conditions: tuple[ConditionNeed, ...] = ()
    calendars: tuple[CalendarNeed, ...] = ()

    def __add__(self, other: Needs) -> Needs:
        return Needs(self.conditions + other.conditions, self.calendars + other.calendars)


@dataclass(frozen=True)
class Proposed:
    """An input's answer. ``notes`` go to diagnostics and the log ("no kind matched: ...");
    ``effects`` are carried out like a reaction's (dry runs unless live)."""

    proposal: Proposal | None
    slice: Slice
    notes: tuple[str, ...] = ()
    effects: tuple[Effect, ...] = ()


@dataclass(frozen=True)
class Modified:
    value: Any  # Proposal | None for scope proposal; Shown for scope alert
    slice: Slice
    notes: tuple[str, ...] = ()
    effects: tuple[Effect, ...] = ()


@dataclass(frozen=True)
class EvalContext:
    """Everything a hook may read. ``slice`` is this block's own runtime slice (for this alert).

    ``previous`` is what the alert showed after the last evaluation (the state at press time for a
    reaction). ``shown`` is what it shows now: set for ``render`` and ``next_run`` (None in the
    other hooks). ``proposals`` are every input's proposals in this evaluation (empty for inputs
    and reactions). ``restart`` is True on the first evaluation after Home Assistant started:
    catch-up rules apply and nothing flashes. ``priority`` is the alert's place in the house list
    (-1 for a Test override's render). ``lights`` are the house's per-light settings.
    """

    now: datetime
    tz: tzinfo
    alert: Alert
    block_id: str
    settings: Mapping[str, Any]
    slice: Slice = field(default_factory=dict)
    mode: Mode = Mode.LIVE
    priority: int = 0
    previous: Shown | None = None
    restart: bool = False
    press: Press | None = None
    default_snooze_minutes: int = 60
    conditions: Mapping[str, ConditionAnswer] = field(default_factory=dict)
    calendars: Mapping[str, tuple[CalendarEvent, ...]] = field(default_factory=dict)
    calendar_statuses: Mapping[str, str] = field(default_factory=dict)
    shown: Shown | None = None
    # Every input's proposal in this evaluation, before any modifier (set once inputs have
    # proposed: for modifiers, outputs and next_run). An acknowledged set keeps an entry while its
    # occurrence is still proposed.
    proposals: tuple[Proposal, ...] = ()
    # Each light's own settings (``House.lights``): resting level, default attention, brighten.
    lights: Mapping[str, LightSettings] = field(default_factory=dict)

    def condition(self, path: str) -> ConditionAnswer:
        """This block's answer for the condition field at ``path`` (unknown until evaluated)."""
        conditions = value_at(self.settings, path)
        if not conditions:
            return UNKNOWN
        return self.conditions.get(condition_id(self.block_id, path, conditions), UNKNOWN)

    def events(self) -> tuple[CalendarEvent, ...]:
        """This block's calendar events (as fetched for its ``CalendarNeed``)."""
        return self.calendars.get(self.block_id, ())

    def calendar_status(self) -> str | None:
        """Why this block's events may be stale (a failed fetch, an unavailable calendar: the
        last good events are kept), or None when they're fresh."""
        return self.calendar_statuses.get(self.block_id)

    def local(self, day: date, at: time) -> datetime:
        return local_datetime(day, at, self.tz)

    @property
    def today(self) -> date:
        return self.now.astimezone(self.tz).date()

    def look_for(self, state: AlertState) -> LookSet | None:
        look = self.alert.look_for(state)
        return LookSet.single(look) if look else None


class BlockKind:
    """Base for every block kind. Subclasses set the class attributes and implement the hooks of
    their stages."""

    kind: ClassVar[str] = ""  # stable id, stored in the options
    stages: ClassVar[frozenset[Stage]] = frozenset()
    scope: ClassVar[Scope | None] = None  # modifiers only
    title: ClassVar[str] = ""  # English; translated under blocks.<kind>.title
    description: ClassVar[str] = ""
    provides_gestures: ClassVar[frozenset[str]] = frozenset()
    schema: ClassVar[Schema] = ()
    house: ClassVar[bool] = False  # may also be a house block (used by alerts without one)
    runs_last: ClassVar[bool] = False  # among whole-alert modifiers (Night)
    output_kind: ClassVar[str | None] = None  # outputs: which arbitration its claims go to
    order: ClassVar[int] = 100  # position in the catalogue's list, within a stage
    example: ClassVar[dict[str, Any] | None] = None  # valid settings for tests (else generated)
    listed: ClassVar[bool] = True  # offered on the page (False: built and run, not offered)

    def __init__(self, block_id: str, settings: Mapping[str, Any]) -> None:
        self.id = block_id
        self.settings = settings
        # Set by Catalogue.build when stored settings no longer validate (a removed option):
        # the engine then skips the block and reports these errors on every evaluation.
        self.errors: tuple[FieldError, ...] = ()

    # --- settings ------------------------------------------------------------------------------

    @classmethod
    def parse_settings(cls, raw: Mapping[str, Any] | None) -> tuple[dict[str, Any], list[FieldError]]:
        """Settings as stored, and every error with its field path: the schema's checks, then the
        kind's own (``validate``)."""
        settings, errors = normalise(cls.schema, raw)
        if not errors:
            errors = list(cls.validate(settings))
        return settings, errors

    @classmethod
    def example_settings(cls) -> dict[str, Any]:
        return dict(cls.example) if cls.example is not None else example_settings(cls.schema)

    @classmethod
    def validate(cls, settings: Mapping[str, Any]) -> list[FieldError]:
        """Checks beyond the schema (a regex that must compile). Paths as in the schema."""
        return []

    @classmethod
    def settings_to_dict(cls, settings: Mapping[str, Any]) -> dict[str, Any]:
        return dict(settings)

    # --- runtime slice -------------------------------------------------------------------------

    @classmethod
    def slice_from_dict(cls, data: Mapping[str, Any]) -> Slice:
        return dict(data)

    @classmethod
    def slice_to_dict(cls, data: Slice) -> dict[str, Any]:
        return dict(data)

    # --- what it needs -------------------------------------------------------------------------

    def needs(self) -> Needs:
        """By default: every condition field in the settings. Calendar inputs add theirs."""
        return Needs(conditions=tuple(
            ConditionNeed(condition_id(self.id, path, conds), self.id, path, conds)
            for path, conds in iter_conditions(self.schema, self.settings)))

    def next_run(self, ctx: EvalContext) -> datetime | None:
        return None

    # --- hooks (each stage's kinds override theirs) ----------------------------------------------

    def propose(self, ctx: EvalContext) -> Proposed:
        raise NotImplementedError

    def consume(self, ctx: EvalContext, proposal: Proposal) -> Slice:
        """Default: nothing to clear; an Acknowledge's own set hides the proposal until its key
        changes."""
        return ctx.slice

    def modify(self, ctx: EvalContext, value: Any) -> Modified:
        raise NotImplementedError

    def react(self, ctx: EvalContext, gesture: str) -> ReactResult:
        return ReactResult(ctx.slice)

    def render(self, ctx: EvalContext, shown: Shown) -> Claims:
        raise NotImplementedError

    @classmethod
    def look_capabilities(cls, settings: Mapping[str, Any],
                          states: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
        """Outputs: what their targets offer for the look editor, e.g. ``{"effects": [...]}``.
        ``states`` holds the targets' current attributes, passed in by the HA layer."""
        return {}

    @classmethod
    def arbitrate(cls, claims: Iterable[Claim], lit: Collection[str] = (),
                  restart: bool = False) -> Decision:
        """Outputs: decide each target among every alert's claims of this ``output_kind``.

        ``lit`` is ``RuntimeState.lit[output_kind]``: the targets the driver has lit. The driver
        (HA layer) writes it back with ``RuntimeState.with_lit`` after its sends succeed, so a
        target whose alert left live or was deleted is turned off, and at start-up only those are.
        Flash tokens: outputs always emit theirs; after a restart the driver primes its cache from
        the first decisions (``EngineResult.restart``) without flashing.
        """
        return first_live_claim_wins(claims, lit, restart)

    def claim(self, ctx: EvalContext, target: str, looks: LookSet | None,
              flash_token: str | None = None) -> Claim:
        """A claim with the alert's priority and mode filled in."""
        return Claim(output_kind=self.output_kind or self.kind, target=target,
                     alert_id=ctx.alert.id, priority=ctx.priority, looks=looks,
                     live=ctx.mode is Mode.LIVE, flash_token=flash_token)


class UnknownBlock(BlockKind):
    """A stored block whose kind this version doesn't have (a newer version's, after a downgrade).
    Kept and saved as it is, shown as not supported, and skipped by the engine."""

    supported: ClassVar[bool] = False

    def __init__(self, block_id: str, settings: Mapping[str, Any], kind: str) -> None:
        super().__init__(block_id, settings)
        self.unknown_kind = kind

    def needs(self) -> Needs:
        return Needs()
