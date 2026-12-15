# Contributing

## How to add a block

A block kind is one module in `custom_components/glance_glow/core/blocks/`. Adding behaviour means
adding a block; the engine never learns a kind's name, and no shared list needs editing: the
catalogue finds every `BlockKind` subclass with a `kind` in that package.

`core/` is pure Python and never imports Home Assistant (a test and CI check this). Blocks never
call Home Assistant either: they return effects and claims, and the HA layer carries them out.

### 1. Declare the kind

```python
from ..schema import CONDITION, SELECT, Field, Option
from .base import BlockKind, EvalContext, Proposed, Stage


class Example(BlockKind):
    kind = "example"                    # stable id, stored in the options: never rename it
    stages = frozenset({Stage.INPUT})   # one or more of INPUT, MODIFIER, REACTION, OUTPUT
    title = "Example"                   # English; translated under blocks.example.title
    description = "Proposes a state while a condition holds."
    schema = (
        Field("when", CONDITION, "When", required=True),
        Field("state", SELECT, "State", default="needs_you",
              options=(Option("heads_up", "Heads up"), Option("needs_you", "Needs you"))),
    )
```

Other class attributes, when they apply:

| Attribute | For |
|---|---|
| `scope` | modifiers: `Scope.PROPOSAL` (before the pick, per proposal) or `Scope.ALERT` (after) |
| `provides_gestures` | reactions: the gestures it reacts to (`press`, `long_press`, `acknowledge`, `snooze`); the HA layer builds buttons and actions from these (`Catalogue.alert_gestures`). **Acknowledge and Snooze always react to `acknowledge` / `snooze`** (the acknowledge button and the actions send those) in addition to the physical gestures configured on them, so list both kinds of gesture |
| `house` | may also be a house block (used by every alert without one of its kind) |
| `runs_last` | whole-alert modifiers that must see everything else's result (Night) |
| `output_kind` | outputs: which arbitration its claims go to (`light`) |
| `example` | valid settings for the catalogue-wide test, when the generated ones aren't (a `validate` that needs more) |
| `listed` | False keeps the kind off the page's catalogue (a stored one still builds and runs): for an output whose driver hasn't landed yet |

A block can have several stages: Acknowledge is a per-proposal modifier *and* a reaction, one
instance with one slice.

### 2. Settings

The schema's field types are in `core/schema.py` (entity, state, text, number, boolean, select,
time, duration, color, action, condition, look, objects). The sidebar page draws them with Home
Assistant's `ha-form`, so a new block needs no page code. Checks the schema can't express go in
`validate(settings)`, returning `FieldError`s with paths like `kinds[1].pattern`.

Condition and action fields are validated by Home Assistant itself when the page saves
(`cv.CONDITIONS_SCHEMA` / `cv.SCRIPT_SCHEMA` and their `async_validate_*` helpers), with errors on
the field's path; `iter_conditions` / `iter_actions` find them in any schema.

A condition field holds a list of Home Assistant conditions. Read its answer with
`ctx.condition("when")`: `.value` is True, False or None (unknown). **Unknown never counts as a
change.** The default `needs()` already asks the HA layer for every condition field.

### 3. Hooks

Implement the hooks of your stages. Each returns its new runtime slice (a JSON-able dict, stored
per alert under the block's id); read the current one from `ctx.slice`.

| Stage | Hook | Returns |
|---|---|---|
| input | `propose(ctx)` | `Proposed(proposal or None, slice, notes, effects)` |
| input | `consume(ctx, proposal)` (optional) | the slice after an acknowledge reached this input |
| modifier (proposal) | `modify(ctx, proposal)` | `Modified(proposal, changed, or None to hide, slice, notes, effects)` |
| modifier (alert) | `modify(ctx, shown)` | `Modified(shown, slice, notes, effects)` |
| reaction | `react(ctx, gesture)` | `ReactResult(slice, effects, handled, consume)` |
| output | `render(ctx, shown)` | claims (`self.claim(ctx, target, looks)`) |
| any | `next_run(ctx)` | when the engine must run again, or None |
| any | `needs()` | conditions and calendars to fetch (from settings only) |

`notes` are short diagnostics ("no kind matched: Glass"): the engine collects them into
`AlertResult.notes` and logs them. `effects` are carried out like a reaction's (dry runs unless the
alert is live).

Context worth knowing: `ctx.shown` is what the alert shows now (set for `render` and `next_run`
only: a Timeout needs the current `since`); `ctx.previous` is what it showed last time;
`ctx.calendar_status()` says why this block's calendar events may be stale (None when fresh; also
set before the first successful fetch since the start, so an input can hold what it showed);
`ctx.restart` is True on the first evaluation after a start, which runs once Home Assistant has
started.

Rules the engine relies on:
- A `Proposal`'s `key` names the occurrence. Acknowledging hides it until the key changes; keep
  the key (and `since`) in your slice so a restart keeps them.
- Build local times with `ctx.local(day, time)` (DST-safe), never `timedelta(days=N)` on an aware
  time.
- `ctx.previous` is what the alert showed last time: reactions decide with it (the state at press
  time).
- A reaction that wants the shown input told (Acknowledge) returns `consume=True`.
- A per-proposal modifier is called once per proposal, so **not at all when nothing is
  proposed**: prune its slice (an acknowledged set) on the next call.
- In `log_only` a press changes nothing: the engine reports what would have happened.
- **Off forgets what the inputs remember**: while an alert is off, the slices of its input blocks
  are dropped (no stale latch fires when it's turned back on); every other block keeps its slice
  (an Acknowledge's set survives). Keep what must outlive Off out of an input.
- An acknowledged set lasts as long as its occurrence: keep an entry while its source still
  proposes that key (`ctx.proposals`, every input's proposal this evaluation), and prune it once
  it hasn't for a while (`prune_acknowledged` in `core/blocks/_common.py`).
- Never put errors in a `Shown`'s reason (it is a sensor attribute and on the shelf everyone
  sees); raise, and the engine reports it in `AlertResult.errors`.
- Raising is allowed but costs: a failed input proposes nothing, a failed modifier holds the
  alert's previous `Shown` for up to an hour (then the alert runs without it), a failed reaction
  does nothing, a failed output is skipped. Stored settings that no longer validate skip the
  block (a modifier's value passes through). Each is logged and listed in `AlertResult.errors`.

### Outputs and their drivers

An output's claims go to its kind's `arbitrate(claims, lit, restart)` (default:
`first_live_claim_wins`). `lit` is `RuntimeState.lit[output_kind]`: **the driver (HA layer)
writes it back with `RuntimeState.with_lit` after its sends succeed.** Arbitration turns off every
lit target no live alert claims (an alert that left live, went off or was deleted); on the first
evaluation after a start (`EngineResult.restart`) it turns off only lit targets and leaves unlit
ones alone. A Test override's claims (`test=True`, priority -1) win their targets in any mode.
Outputs always emit their flash token; after a restart the driver primes its cache from the first
decisions without flashing.

### 4. Test it

- Put tests in `tests/core/`; build a `Catalogue` with your kind and run the `Engine` with frozen
  times and condition answers (see `tests/core/test_engine.py` for the pattern).
- The catalogue-wide test in `tests/core/test_catalogue.py` picks your kind up by itself: its
  schema must be valid and drawable, and its example settings must validate and round-trip.
- Title, description and field labels are English, in the kind itself (the catalogue listing
  carries them to the page). Not in `strings.json`: hassfest refuses keys outside Home
  Assistant's own sections there (a top-level `blocks` fails validation), so block
  translations, if they come, need their own file for the page.
