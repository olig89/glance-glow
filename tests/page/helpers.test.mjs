// The page's pure helpers: the error-path mapper and the schema it hands ha-form.
// Run with: node --test tests/page/
import assert from "node:assert/strict";
import test from "node:test";

import {
  defaultSettings,
  formSchema,
  mapErrors,
  parsePath,
} from "../../custom_components/glance_glow/www/glance-glow-panel.js";

const LOOK = {
  object: {
    fields: {
      color: { label: "Colour", selector: { color_rgb: {} } },
      brightness: { label: "Brightness", selector: { number: { min: 1, max: 100 } } },
      effect: { label: "Effect", selector: { select: { options: [{ value: "none", label: "None" }], custom_value: true } } },
      flash: { label: "Flash when it starts", selector: { boolean: {} } },
    },
  },
};
const CALENDAR = [
  { name: "calendar", label: "Calendar", selector: { entity: { domain: ["calendar"] } } },
  {
    name: "kinds",
    label: "Kinds",
    field_type: "objects",
    selector: {
      object: {
        multiple: true,
        fields: {
          pattern: { label: "Title pattern", selector: { text: {} } },
          look: { label: "Look", selector: LOOK },
        },
      },
    },
  },
  { name: "when", label: "When", selector: { condition: {} } },
];

test("parsePath splits names and indexes", () => {
  assert.deepEqual(parsePath("blocks[2].kinds[1].pattern"), ["blocks", 2, "kinds", 1, "pattern"]);
  assert.deepEqual(parsePath("looks.needs_you.color"), ["looks", "needs_you", "color"]);
  assert.deepEqual(parsePath("when[0]"), ["when", 0]);
  assert.deepEqual(parsePath(""), []);
});

test("a row error lands on its top-level field, said in words", () => {
  const out = mapErrors(
    [
      { path: "blocks[1].kinds[1].pattern", message: "invalid regex" },
      { path: "blocks[1].kinds[0].look.color", message: "must be a colour" },
      { path: "blocks[1].when", message: "entity not found" },
      { path: "blocks[1].calendar", message: "required" },
      { path: "blocks[1].calendar", message: "not a calendar" },
    ],
    "blocks",
    (i) => (i === 1 ? CALENDAR : null)
  );
  assert.deepEqual(out.rows[1], {
    kinds: "row 2, title pattern: invalid regex; row 1, look, colour: must be a colour",
    when: "entity not found",
    calendar: "required; not a calendar",
  });
});

test("block-level, unknown-field, top-level and pathless errors", () => {
  const out = mapErrors(
    [
      { path: "blocks[0]", message: "duplicate block id" },
      { path: "blocks[0].gone", message: "unexpected" },
      { path: "name", message: "required" },
      { path: "looks.needs_you", message: "brightness must be 1-100" },
      { path: "", message: "something else" },
      { path: "house_blocks[0].when", message: "only in the house" },
    ],
    "blocks",
    () => CALENDAR
  );
  assert.deepEqual(out.rows[0], { base: "duplicate block id; gone: unexpected" });
  assert.deepEqual(out.fields, {
    name: "required",
    "looks.needs_you": "brightness must be 1-100",
    "house_blocks[0].when": "only in the house",
  });
  assert.deepEqual(out.base, ["something else"]);
});

test("house block errors use their own list name", () => {
  const out = mapErrors([{ path: "house_blocks[0].start", message: "required" }], "house_blocks", () => [
    { name: "start", label: "Start", selector: { time: {} } },
  ]);
  assert.deepEqual(out.rows, { 0: { start: "required" } });
});

test("looks get the outputs' effects, nested ones too", () => {
  const schema = formSchema([{ name: "look", selector: LOOK }, ...CALENDAR], ["pulse", "none", "rainbow"]);
  const options = (sel) => sel.object.fields.effect.selector.select.options.map((o) => o.value);
  assert.deepEqual(options(schema[0].selector), ["none", "pulse", "rainbow"]);
  assert.deepEqual(options(schema[2].selector.object.fields.look.selector), ["none", "pulse", "rainbow"]);
  // Everything else is passed through untouched.
  assert.deepEqual(schema[1], CALENDAR[0]);
  assert.equal(schema[2].selector.object.multiple, true);
  assert.equal(schema[2].selector.object.fields.look.selector.object.fields.effect.selector.select.custom_value, true);
});

test("a new block starts from its fields' defaults", () => {
  assert.deepEqual(
    defaultSettings([
      { name: "state", default: "needs_you" },
      { name: "when" },
      { name: "gestures", default: ["press"] },
    ]),
    { state: "needs_you", gestures: ["press"] }
  );
});

test("the look editor offers the outputs' effects and stores no effect as null", async () => {
  const { lookSchema, fromLookForm } = await import("../../custom_components/glance_glow/www/glance-glow-panel.js");
  const effect = lookSchema(["pulse", "none", "rainbow"]).find((f) => f.name === "effect");
  assert.deepEqual(effect.selector.select.options.map((o) => o.value), ["none", "pulse", "rainbow"]);
  assert.equal(effect.selector.select.custom_value, true);
  assert.deepEqual(fromLookForm({ color: [1, 2, 3], brightness: 40, effect: "none" }), { color: [1, 2, 3], brightness: 40, effect: null, flash: false });
  assert.deepEqual(fromLookForm({ color: [1, 2, 3], effect: "pulse", flash: true }), { color: [1, 2, 3], brightness: 100, effect: "pulse", flash: true });
});
