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
| `provides_gestures` | reactions: the gestures it reacts to (`press`, `long_press`, `acknowledge`, `snooze`); the HA layer builds buttons and actions from these |
| `house` | may also be a house block (used by every alert without one of its kind) |
| `runs_last` | whole-alert modifiers that must see everything else's result (Night) |
| `output_kind` | outputs: which arbitration its claims go to (`light`) |
| `example` | valid settings for the catalogue-wide test, when the generated ones aren't (a `validate` that needs more) |

A block can have several stages: Acknowledge is a per-proposal modifier *and* a reaction, one
instance with one slice.

### 2. Settings

The schema's field types are in `core/schema.py` (entity, state, text, number, boolean, select,
time, duration, color, action, condition, look, objects). The sidebar page draws them with Home
Assistant's `ha-form`, so a new block needs no page code. Checks the schema can't express go in
`validate(settings)`, returning `FieldError`s with paths like `kinds[1].pattern`.

A condition field holds a list of Home Assistant conditions. Read its answer with
`ctx.condition("when")`: `.value` is True, False or None (unknown). **Unknown never counts as a
change.** The default `needs()` already asks the HA layer for every condition field.

### 3. Hooks

Implement the hooks of your stages. Each returns its new runtime slice (a JSON-able dict, stored
per alert under the block's id); read the current one from `ctx.slice`.

| Stage | Hook | Returns |
|---|---|---|
| input | `propose(ctx)` | `Proposed(proposal or None, slice)` |
| input | `consume(ctx, proposal)` (optional) | the slice after an acknowledge reached this input |
| modifier (proposal) | `modify(ctx, proposal)` | `Modified(proposal, changed, or None to hide, slice)` |
| modifier (alert) | `modify(ctx, shown)` | `Modified(shown, slice)` |
| reaction | `react(ctx, gesture)` | `ReactResult(slice, effects, handled, consume)` |
| output | `render(ctx, shown)` | claims (`self.claim(ctx, target, looks)`) |
| any | `next_run(ctx)` | when the engine must run again, or None |
| any | `needs()` | conditions and calendars to fetch (from settings only) |

Rules the engine relies on:
- A `Proposal`'s `key` names the occurrence. Acknowledging hides it until the key changes; keep
  the key (and `since`) in your slice so a restart keeps them.
- Build local times with `ctx.local(day, time)` (DST-safe), never `timedelta(days=N)` on an aware
  time.
- `ctx.previous` is what the alert showed last time: reactions decide with it (the state at press
  time).
- A reaction that wants the shown input told (Acknowledge) returns `consume=True`.
- Raising is allowed but costs: a failed input proposes nothing, a failed modifier holds the
  alert's previous look, a failed reaction does nothing, a failed output is skipped. The error is
  logged and named in the alert's reason.

### 4. Test it

- Put tests in `tests/core/`; build a `Catalogue` with your kind and run the `Engine` with frozen
  times and condition answers (see `tests/core/test_engine.py` for the pattern).
- The catalogue-wide test in `tests/core/test_catalogue.py` picks your kind up by itself: its
  schema must be valid and drawable, and its example settings must validate and round-trip.
- Add the title, description and field labels to `strings.json` (and `translations/en.json`).
