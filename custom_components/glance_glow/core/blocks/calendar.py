"""Calendar (input): an event whose title matches a kind, shown from a lead time until a backstop.

Settings: a calendar entity; **kinds** (a list: pattern, name, look); how patterns match (title
prefix, or a regular expression searched in the title; case-sensitive); show from *N days
before* at a time; an optional backstop (a time on the event's first day; without one it shows
until that day ends); the state (heads up by default).

Events arrive normalised from the HA layer (GG-07b), keyed by block id: all-day ones with dates
and an exclusive end, timed ones as aware datetimes (naive = local). An event matches the first
kind whose pattern matches its title; unmatched titles go to the notes. An event's day is its
first local day. Two events of one kind on a day count once; two kinds on a day alternate their
looks (kind order, 3 s). A kind without a look uses the alert's look for the state.

The **occurrence** is (day, kinds, titles): that is the key, so a moved event (another day) or a
kind joining is a new occurrence. ``since`` is when it started showing. ``consume`` (an
acknowledge) adds the key to the block's own acknowledged set. An acknowledgement lasts as long as
its occurrence: an entry is pruned only once its occurrence hasn't been in its window for 7 days.
Days are looked at in order; an acknowledged day lets a later one show.

**Stale calendars.** The block keeps the occurrence it last proposed (``held``: key, state, since,
reason, looks and the end of its window) in its slice. While its events may be stale
(``ctx.calendar_status()`` is set: a failed fetch, an unavailable calendar, or no successful fetch
since the start) and the events it has propose nothing, it goes on proposing that occurrence until
its window ends. So a restart while the calendar integration is still loading neither turns the
light off nor flashes it when the events arrive (the same occurrence keeps its ``since``).
"""

from __future__ import annotations

import re
from dataclasses import replace
from collections.abc import Collection, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any, ClassVar

from ..clock import start_of_day
from ..model import AlertState, CalendarEvent, Look, LookSet, Proposal
from ..schema import (
    ENTITY,
    LOOK,
    NUMBER,
    OBJECTS,
    SELECT,
    TEXT,
    TIME,
    Field,
    FieldError,
    Option,
    parse_time,
)
from ._common import STATE_OPTIONS, iso, parse_dt
from .base import BlockKind, CalendarNeed, EvalContext, Needs, Proposed, Slice, Stage

ACK_KEEP = timedelta(days=7)
SEEN_EVERY = timedelta(hours=1)  # "last seen" is refreshed at most this often (fewer saves)
MATCH_PREFIX = "prefix"
MATCH_REGEX = "regex"
STALE = " (calendar not refreshed)"


def event_day(event: CalendarEvent, ctx_tz) -> date:
    """The event's first local day."""
    start = event.start
    if isinstance(start, datetime):
        if start.tzinfo is None:
            start = start.replace(tzinfo=ctx_tz)
        return start.astimezone(ctx_tz).date()
    return start


class Calendar(BlockKind):
    kind = "calendar"
    stages = frozenset({Stage.INPUT})
    order = 30
    title = "Calendar"
    description = ("Shows a calendar event ahead of its day (the bins the evening before), one "
                   "look per kind of event.")
    schema = (
        Field("calendar", ENTITY, "Calendar", required=True, domains=("calendar",)),
        Field("kinds", OBJECTS, "Kinds of event", required=True, label_field="pattern",
              description_field="name", fields=(
                  Field("pattern", TEXT, "Title starts with (or regular expression)",
                        required=True),
                  Field("name", TEXT, "Name", description="Shown in the reason, e.g. Paper."),
                  Field("look", LOOK, "Look", description="Else the alert's look for the state."),
              )),
        Field("match", SELECT, "Patterns are", default=MATCH_PREFIX,
              options=(Option(MATCH_PREFIX, "Title starts with"),
                       Option(MATCH_REGEX, "Regular expression (searched in the title)"))),
        Field("days_before", NUMBER, "Days before", minimum=0, maximum=14, integer=True,
              default=1),
        Field("show_at", TIME, "Show from", default="18:00:00",
              description="On the day that many days before the event."),
        Field("backstop", TIME, "Clear at",
              description="On the event's day. Without it, it shows until the day ends."),
        Field("state", SELECT, "State", default=AlertState.HEADS_UP.value,
              options=STATE_OPTIONS),
    )
    example: ClassVar[dict[str, Any]] = {
        "calendar": "calendar.waste_collection",
        "kinds": [{"pattern": "Paper", "name": "Paper",
                   "look": {"color": [0, 90, 255], "brightness": 60}}],
        "days_before": 1, "show_at": "18:00:00", "backstop": "10:00:00",
    }

    @classmethod
    def validate(cls, settings: Mapping[str, Any]) -> list[FieldError]:
        errors = []
        if settings.get("match") == MATCH_REGEX:
            for index, kind in enumerate(settings.get("kinds") or ()):
                try:
                    re.compile(kind["pattern"])
                except re.error as err:
                    errors.append(FieldError(f"kinds[{index}].pattern",
                                             f"not a valid regular expression: {err}"))
        backstop = settings.get("backstop")
        if backstop and settings.get("days_before", 1) == 0 \
                and parse_time(backstop) <= parse_time(settings.get("show_at", "18:00:00")):
            errors.append(FieldError("backstop", "with 0 days before, it must be after the "
                                                 "show time, or it never shows"))
        return errors

    # --- matching ------------------------------------------------------------------------------

    def match(self, title: str) -> int | None:
        regex = self.settings.get("match") == MATCH_REGEX
        for index, kind in enumerate(self.settings["kinds"]):
            pattern = kind["pattern"]
            if (re.search(pattern, title) if regex else title.startswith(pattern)):
                return index
        return None

    def _days(self, ctx: EvalContext) -> tuple[dict[date, list[tuple[int, str]]], list[str]]:
        days: dict[date, list[tuple[int, str]]] = {}
        unmatched: list[str] = []
        for event in ctx.events():
            index = self.match(event.summary)
            if index is None:
                if event.summary not in unmatched:
                    unmatched.append(event.summary)
                continue
            days.setdefault(event_day(event, ctx.tz), []).append((index, event.summary))
        return days, unmatched

    def window(self, ctx: EvalContext, day: date) -> tuple[datetime, datetime]:
        show_at = parse_time(self.settings.get("show_at", "18:00:00"))
        start = ctx.local(day - timedelta(days=self.settings.get("days_before", 1)), show_at)
        backstop = self.settings.get("backstop")
        end = ctx.local(day, parse_time(backstop)) if backstop else \
            start_of_day(day + timedelta(days=1), ctx.tz)
        return start, end

    # --- hooks -----------------------------------------------------------------------------------

    def _occurrences(self, ctx: EvalContext) -> tuple[list[tuple[str, Proposal, datetime]],
                                                      list[str]]:
        """Every occurrence whose window holds now, in day order: (key, proposal, window end).
        Reasons without the stale note."""
        days, unmatched = self._days(ctx)
        found_now: list[tuple[str, Proposal, datetime]] = []
        state = AlertState(self.settings.get("state", AlertState.HEADS_UP.value))
        for day in sorted(days):
            start, end = self.window(ctx, day)
            if not start <= ctx.now < end:
                continue
            found = days[day]
            indexes = sorted({index for index, _ in found})
            titles = sorted({title for _, title in found})
            kinds = [self.settings["kinds"][i] for i in indexes]
            key = f"{day.isoformat()}|{'+'.join(k['pattern'] for k in kinds)}|{'+'.join(titles)}"
            proposal = Proposal(self.id, state, key, start, self._reason(kinds, day, ctx.today),
                                self._looks(ctx, kinds, state))
            found_now.append((key, proposal, end))
        return found_now, unmatched

    def propose(self, ctx: EvalContext) -> Proposed:
        occurrences, unmatched = self._occurrences(ctx)
        acked = _pruned(ctx.slice.get("acked"), ctx.now, {key for key, _, _ in occurrences})
        notes = [f"no kind matched: {title}" for title in unmatched]
        status = ctx.calendar_status()
        if status:
            notes.append(f"calendar: {status}")
        acked_keys = {entry[0] for entry in acked}
        held = _held(ctx.slice.get("held"), ctx.now, self.id)
        for key, proposal, end in occurrences:
            if key in acked_keys:
                continue
            data = {"acked": acked, "held": _hold(proposal, end)}
            if status:
                proposal = replace(proposal, reason=proposal.reason + STALE)
            return Proposed(proposal, data, tuple(notes))
        if status and held is not None and held.key not in acked_keys:
            # The events may be stale (or not fetched yet since the start): keep showing what
            # was shown until its window ends, rather than turning the light off.
            notes.append("holding the last occurrence until the calendar is back")
            return Proposed(replace(held, reason=held.reason + STALE),
                            {"acked": acked, "held": ctx.slice.get("held")}, tuple(notes))
        return Proposed(None, {"acked": acked}, tuple(notes))

    def consume(self, ctx: EvalContext, proposal: Proposal) -> Slice:
        acked = _pruned(ctx.slice.get("acked"), ctx.now, {proposal.key})
        if proposal.key not in {entry[0] for entry in acked}:
            stamp = iso(ctx.now)
            acked.append([proposal.key, stamp, stamp])
        return {**ctx.slice, "acked": acked}

    def needs(self) -> Needs:
        return super().needs() + Needs(calendars=(CalendarNeed(
            self.id, self.settings["calendar"], int(self.settings.get("days_before", 1))),))

    def next_run(self, ctx: EvalContext) -> datetime | None:
        """The next show or clear time of the events we have."""
        days, _ = self._days(ctx)
        times = [t for day in days for t in self.window(ctx, day) if t > ctx.now]
        return min(times) if times else None

    # --- helpers ---------------------------------------------------------------------------------

    @staticmethod
    def _reason(kinds: Sequence[Mapping[str, Any]], day: date, today: date) -> str:
        names = [k.get("name") or k["pattern"] for k in kinds]
        what = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        ahead = (day - today).days
        when = "today" if ahead == 0 else "tomorrow" if ahead == 1 else f"in {ahead} days"
        return f"{what} {when}"

    @staticmethod
    def _looks(ctx: EvalContext, kinds: Sequence[Mapping[str, Any]],
               state: AlertState) -> LookSet | None:
        if not any(k.get("look") for k in kinds):
            return None  # the alert's look for the state applies
        fallback = ctx.look_for(state)
        looks: list[Look] = []
        for kind in kinds:
            if kind.get("look"):
                looks.append(Look.from_dict(kind["look"]))
            elif fallback is not None:
                looks.append(fallback.looks[0])
        return LookSet(tuple(looks))


def _pruned(acked: Any, now: datetime, current: Collection[str]) -> list[list[str]]:
    """The acknowledged set, ``[key, acknowledged at, last seen]`` each. An entry whose
    occurrence is in its window now (``current``) is kept and seen now (refreshed every
    ``SEEN_EVERY``); one that hasn't been seen for ``ACK_KEEP`` is dropped. An acknowledgement
    lasts as long as its occurrence."""
    out = []
    for item in acked or ():
        try:
            key, at, *rest = item
            seen_text = rest[0] if rest else at
            seen = parse_dt(seen_text)
            parse_dt(at)
        except (TypeError, ValueError):
            continue
        if seen is None:
            continue
        if key in current:
            out.append([key, at, iso(now) if now - seen >= SEEN_EVERY else seen_text])
        elif now - seen < ACK_KEEP:
            out.append([key, at, seen_text])
    return out


def _hold(proposal: Proposal, until: datetime) -> dict[str, Any]:
    """The occurrence as kept in the slice (``held``), to show while the calendar is stale."""
    return {"key": proposal.key, "state": proposal.state.value, "since": iso(proposal.since),
            "reason": proposal.reason,
            "looks": proposal.looks.to_dict() if proposal.looks else None, "until": iso(until)}


def _held(data: Any, now: datetime, block_id: str) -> Proposal | None:
    """The kept occurrence, if its window hasn't ended (None if unreadable)."""
    if not isinstance(data, Mapping):
        return None
    try:
        until = parse_dt(data["until"])
        if until is None or now >= until:
            return None
        looks = data.get("looks")
        return Proposal(block_id, AlertState(data["state"]), data["key"],
                        parse_dt(data["since"]) or now, data.get("reason") or "",
                        LookSet.from_dict(looks) if looks else None)
    except (KeyError, TypeError, ValueError):
        return None
