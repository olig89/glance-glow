# Spike GG-00: `ha-form` in a custom panel

Status: done, 15 Dec 2026: source reading, then a visual check in a browser on the throwaway
instance. Every field type works as is; no custom fallback is needed beyond the three pieces the
plan already accepts (look editor with Test, block stack, error-path mapper).

Question: can the sidebar page draw every block's settings with Home Assistant's own `ha-form`
(plan, "Schema and editor"), and what does each field type need?

## Sources read

`home-assistant/frontend` at two releases:

- **20260826.7**: the frontend shipped with HA 2026.9.3, our minimum.
- **20261125.6**: the latest release (11 Dec 2026, HA 2026.12).

Files: `src/components/ha-form/ha-form.ts`, `src/components/ha-selector/ha-selector*.ts`,
`src/panels/config/automation/{condition,action}/`, `src/layouts/partial-panel-resolver.ts`,
`src/panels/custom/ha-panel-custom.ts`, `src/state/context-mixin.ts`,
`src/panels/lovelace/ha-panel-lovelace.ts`.

## Getting `ha-form` into a custom panel

- **`ha-form` is not in the app's start-up bundle.** It is defined only after something that
  imports it has loaded: the automation editor (config panel), a dashboard card editor, a
  config-flow dialog. A page opened straight from its URL (a reload on `/glance-glow`) cannot
  count on it. Same on both releases.
- **`window.loadCardHelpers` is not enough**: it is set by the dashboard panel's module, so it is
  missing until a dashboard has been opened in that tab.
- **What works in source:** load the config panel's automation route through the panel resolver,
  then wait for the element:
  ```js
  await customElements.whenDefined("partial-panel-resolver");
  const routes = document.createElement("partial-panel-resolver")
    ._getRoutes({ tmp: { url_path: "tmp", component_name: "config" } });
  await routes.routes.tmp.load();
  await customElements.whenDefined("ha-panel-config");
  await document.createElement("ha-panel-config").routerOptions.routes.automation.load();
  await customElements.whenDefined("ha-form");
  ```
  This defines `ha-form`, `ha-selector` and the automation condition and action editors. It uses
  a private method (`_getRoutes`), present with the same shape in both releases; property names
  are not mangled in production builds. Keep it in one `loadHaForm()` helper with a fallback
  (`loadCardHelpers` → an entities card's `getConfigElement()`), and if `ha-form` is still
  missing after a timeout, the page says "the editor couldn't load; open Settings > Automations
  once and come back" instead of a blank form. Loading the code chunks needs no admin rights.
- **Each selector lazy-loads itself.** `ha-selector` imports `ha-selector-<type>` on first use,
  so once `ha-form` is defined every selector type is reachable; nothing per type to preload.
- **Context**: newer selectors (`action`, `time`, and `object` in the latest release) read
  registries, states and translations from Lit context instead of `hass`. The providers live on
  the root `home-assistant` element, and a `panel_custom` page (not `embed_iframe`) sits inside
  that tree, so they resolve. Do **not** use `embed_iframe: true`: inside an iframe the contexts
  are not reachable.
- Still pass `.hass` and `.narrow` to every `ha-form`.

## Per field type

"Value" is what the selector emits in `value-changed` (and so what `core` must accept and
store). "Visual check" is filled in by the parent session.

| Field type (plan) | Selector | Source reading | Value |
|---|---|---|---|
| entity | `entity` (`domain`, `multiple`) | works as is | entity id (or list) |
| state | `state` with `context: {filter_entity: <field>}` | works as is (the context reads a sibling field of the same form) | string |
| text (patterns) | `text` | works as is | string |
| number | `number` (`min`, `max`, `step`, `mode: slider`) | works as is | number |
| boolean | `boolean` | works as is | bool |
| select | `select` (`options`, `multiple`, `custom_value`) | works as is | string (or list) |
| time | `time` (`no_second`) | works as is | **always `"HH:MM:SS"`**, even with `no_second` (seconds `00`); cleared = `undefined` |
| duration | `duration` (`enable_day`, `enable_second`) | works as is | **a dict** `{hours, minutes, seconds}` (+ `days` with `enable_day`); also *accepts* a number of seconds or `"HH:MM:SS"` |
| colour | `color_rgb` | works as is (a native colour input; no brightness) | `[r, g, b]` |
| action | `action` | works once the automation editor is loaded (it imports `ha-automation-action`); inline rows when `optionsInSidebar` is unset | a **list** of actions |
| condition | `condition` | same as action: imports `ha-automation-condition`; inline rows, drag to reorder, "Add condition" opens HA's own picker dialog | a **list** of conditions (implicit AND). Strings are migrated to `{condition: template}`. In 2026.9 the picker also offers target-based conditions (`{condition: "<domain>.<name>", target: …}`), so server-side validation must use HA's own (`cv.CONDITIONS_SCHEMA` / `async_validate_conditions_config`), not a list of known types |
| list of objects | `object` with `fields` + `multiple` | works: items as a list (label from `label_field`, sub-line from `description_field`), drag handle to reorder, **add and edit open a dialog** holding an `ha-form` of the fields, delete per row. A field whose selector is itself an `object` with `fields` (a look inside a calendar kind) opens a second dialog from the first: needs the visual check | list of dicts |
| look | `object` with `fields` (single) as the generic fallback; the plan's custom look editor replaces it on the page | works as a single item with edit / clear; clear emits `""` | dict |

Differences in the latest release (20261125.6), none breaking:
- `object`: per-field `default` (pre-fills the add dialog) and `reorder: false`; labels via
  context instead of `hass`. 2026.9 ignores `default`.
- `duration`: new `mode` (offsets: none / before / after); still emits the same dict.
- `condition` / `action`: take the field `name` as a path key (for HA's own editor); no change in
  value.
- `text`: prefix/suffix drawn differently.

## Errors

- `ha-form` shows `error[<name>]` above the field whose **top-level** `name` matches, and
  `error.base` at the top of the form. Nothing else: a key like `"kinds[1].pattern"` is ignored.
  Same in both releases.
- Rows of a list of objects are edited in a dialog that has no error input at all, and the
  `condition` / `action` editors take no error either.
- So the page's **error-path mapper** (plan) turns `kinds[1].pattern: invalid regex` into
  `error.kinds = "Kind 2, title pattern: invalid regex"` (and `when[0]…` into `error.when`), and
  anything without a field into `error.base`. `core` errors carry full paths; the page shortens
  them.

## What GG-02a follows from this

- Field types in `core/schema.py`: `entity`, `state`, `text`, `number`, `boolean`, `select`,
  `time`, `duration`, `color`, `action`, `condition`, `look`, `objects` (list of objects), each
  serialised to the selector above. `look` serialises as the generic `object` fallback, so a
  page without the look editor still draws it.
- Values `core` accepts and stores: time `"HH:MM:SS"` (also accepts `"HH:MM"`); duration the
  dict (also accepts seconds or `"HH:MM:SS"`; stored normalised as
  `{hours, minutes, seconds}`, plus `days` if non-zero); colour `[r, g, b]`; condition and action
  lists stored as given (HA validates them in the HA layer).
- Lists of objects use the `object` selector (no generic list editor needed), unless the visual
  check finds the nested look dialog broken; then a kind's look moves to flat fields
  (colour, brightness, effect) inside the kind.

## The throwaway page

Not in this repo. A tiny custom integration (`gg_spike`) registers a `panel_custom` page with
one `ha-form` per case: condition, action, object + multiple with a nested look, a single look,
the scalar types, and an error case (`base`, a top-level key, a nested key). Each form prints the
value it emits below it. The page's first box says how `ha-form` was loaded.

## Visual check (parent session)

HA 2026.9.3 with frontend 20260826.7, throwaway instance.

| Case | Visual check |
|---|---|
| Loader (`ha-form` defined on a direct page load) | Works: loading `/gg-spike` directly (straight after login) found `ha-form` already defined. |
| condition | Works: the condition list renders (collapsed rows, drag handle, add) and emits a list of conditions. |
| action | Works: renders like the automation editor's action list. |
| object + multiple, nested look dialog, reorder | Works: rows with drag handles, edit and delete; editing a row opens a dialog, and its nested look opens a second dialog. A change made there (flash on) saved back through both dialogs into the stored value. |
| object single (look) | Works: a summary row (`0, 200, 80 · 80% · pulse · true`) with edit and clear; the dialog has colour, a brightness slider, an effect select and a flash toggle. |
| color_rgb | Works: a colour bar that opens the picker; value `[r, g, b]`. |
| text | Works. |
| time | Works: hh:mm:ss, or hh:mm without seconds. |
| duration | Works: hh:mm:ss, optionally with days. |
| error display | As read in the source: a base error shows at the top and a top-level field's error under that field; a row error (`kinds[1].pattern`) only shows when the page maps it onto the top-level key, so the error-path mapper is needed. |

The latest release was checked in source only; no HA 2026.12 instance was started.
