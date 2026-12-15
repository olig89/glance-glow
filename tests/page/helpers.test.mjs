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
      attention: { label: "Attention when it starts", selector: { select: { options: [{ value: "default", label: "Default" }, { value: "none", label: "None" }, { value: "flash", label: "Flash" }, { value: "brighten", label: "Brighten" }] } } },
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
  assert.deepEqual(fromLookForm({ color: [1, 2, 3], brightness: 40, effect: "none" }), { color: [1, 2, 3], brightness: 40, effect: null, attention: "none", flash: false });
  assert.deepEqual(fromLookForm({ color: [1, 2, 3], effect: "pulse", attention: "flash" }), { color: [1, 2, 3], brightness: 100, effect: "pulse", attention: "flash", flash: true });
  assert.deepEqual(fromLookForm({ color: [1, 2, 3], attention: "brighten", flash: true }), { color: [1, 2, 3], brightness: 100, effect: null, attention: "brighten", flash: false });
});

test("the look editor's attention: four choices; a look from 0.1 reads its flash", async () => {
  const { lookSchema, attentionOf } = await import("../../custom_components/glance_glow/www/glance-glow-panel.js");
  const attention = lookSchema([]).find((f) => f.name === "attention");
  assert.deepEqual(attention.selector.select.options.map((o) => o.value), ["default", "none", "flash", "brighten"]);
  assert.equal(lookSchema([]).some((f) => f.name === "flash"), false);
  assert.equal(attentionOf({ flash: true }), "flash");
  assert.equal(attentionOf({ flash: false }), "none");
  assert.equal(attentionOf({}), "none");
  assert.equal(attentionOf({ attention: "default", flash: false }), "default");
});

const KINDS = {
  latch: { stages: ["input"] },
  entity_state: { stages: ["input"] },
  acknowledge: { stages: ["modifier", "reaction"] },
  run_action: { stages: ["reaction"] },
  light: { stages: ["output"] },
};
const kindOf = (k) => KINDS[k] || null;

test("blocks group by first stage for display; the stored order is untouched", async () => {
  const { groupBlocks } = await import("../../custom_components/glance_glow/www/glance-glow-panel.js");
  const blocks = [{ kind: "light" }, { kind: "run_action" }, { kind: "latch" }, { kind: "acknowledge" }, { kind: "from_the_future" }];
  const before = JSON.stringify(blocks);
  const g = groupBlocks(blocks, kindOf);
  assert.deepEqual(Object.fromEntries(Object.entries(g).map(([s, items]) => [s, items.map((i) => i.index)])), {
    output: [0],
    reaction: [1],
    input: [2],
    modifier: [3], // dual-stage: shown once, under its first stage
    unknown: [4],
  });
  assert.equal(JSON.stringify(blocks), before);
});

test("moving a block swaps it with the next one of its group, nothing else moves", async () => {
  const { moveInStage } = await import("../../custom_components/glance_glow/www/glance-glow-panel.js");
  const blocks = [{ kind: "latch", id: "a" }, { kind: "light", id: "o" }, { kind: "entity_state", id: "b" }, { kind: "run_action", id: "r" }];
  assert.deepEqual(moveInStage(blocks, 2, -1, kindOf).map((b) => b.id), ["b", "o", "a", "r"]);
  assert.deepEqual(moveInStage(blocks, 0, -1, kindOf).map((b) => b.id), ["a", "o", "b", "r"]);
  assert.deepEqual(moveInStage(blocks, 3, 1, kindOf).map((b) => b.id), ["a", "o", "b", "r"]);
});

test("press order moves among the reacting blocks only", async () => {
  const { moveAmong } = await import("../../custom_components/glance_glow/www/glance-glow-panel.js");
  const reacts = (b) => ["acknowledge", "run_action"].includes(b.kind);
  const blocks = [{ kind: "latch", id: "in" }, { kind: "run_action", id: "run" }, { kind: "acknowledge", id: "ack" }, { kind: "light", id: "out" }];
  assert.deepEqual(moveAmong(blocks, 2, -1, reacts).map((b) => b.id), ["in", "ack", "run", "out"]);
});

test("a cleared multi-select is sent as [] (a missing key would bring its default back)", async () => {
  const { keepEmptyLists } = await import("../../custom_components/glance_glow/www/glance-glow-panel.js");
  const schema = [
    { name: "gestures", selector: { select: { multiple: true, options: [] } } },
    { name: "lights", selector: { entity: { multiple: true } } },
    { name: "when", selector: { condition: {} } },
    { name: "kinds", selector: { object: { multiple: true, fields: {} } } },
    { name: "look", selector: { object: { fields: {} } } },
    { name: "state", selector: { select: { options: [] } } },
  ];
  const before = { state: "needs_you", gestures: ["press"], when: [{ condition: "state" }], kinds: [{}], lights: ["light.indicator_1"] };
  assert.deepEqual(keepEmptyLists(schema, { state: "needs_you", lights: ["light.indicator_1"] }, before), {
    state: "needs_you",
    lights: ["light.indicator_1"],
    gestures: [],
    when: [],
    kinds: [],
  });
  // Never set: left out, so the field's default applies on save.
  assert.deepEqual(keepEmptyLists(schema, { state: "needs_you" }, { state: "running" }), { state: "needs_you" });
});

test("the house's lights: the list, the form, errors and what Default means", async () => {
  const { houseLights, lightSchema, fromLightForm, lightErrors, defaultsLine, LIGHT_DEFAULTS } = await import("../../custom_components/glance_glow/www/glance-glow-panel.js");
  // Every light an alert uses (house order), then entries no alert uses.
  assert.deepEqual(houseLights(["light.b", "light.a"], { "light.z": {}, "light.a": {}, "light.c": {} }), [
    { entity_id: "light.b", used: true },
    { entity_id: "light.a", used: true },
    { entity_id: "light.c", used: false },
    { entity_id: "light.z", used: false },
  ]);
  // The brighten fields only for brighten; a light's attention has no Default.
  assert.deepEqual(lightSchema("flash").map((f) => f.name), ["resting_level", "attention"]);
  assert.deepEqual(lightSchema("brighten").map((f) => f.name), ["resting_level", "attention", "brighten_seconds", "brighten_level"]);
  assert.deepEqual(lightSchema().find((f) => f.name === "attention").selector.select.options.map((o) => o.value), ["none", "flash", "brighten"]);
  assert.deepEqual(fromLightForm({}), LIGHT_DEFAULTS);
  assert.deepEqual(fromLightForm({ resting_level: "40", attention: "brighten", brighten_seconds: 5 }), { resting_level: 40, attention: "brighten", brighten_seconds: 5, brighten_level: 100 });
  assert.equal(fromLightForm({ attention: "default" }).attention, "none");
  assert.deepEqual(lightErrors([
    { path: "lights[light.a].resting_level", message: "must be a whole number 1-100" },
    { path: "lights[light.a]", message: "not a light" },
    { path: "lights[light.ab].attention", message: "other light" },
  ], "light.a"), { fields: { resting_level: "must be a whole number 1-100" }, base: "not a light" });
  assert.equal(defaultsLine({}), "");
  assert.equal(defaultsLine({ "light.a": { attention: "brighten" }, "light.b": { attention: "none" } }, (id) => id.toUpperCase()),
    '<p class="meta">Default here: LIGHT.A: Brighten, LIGHT.B: None.</p>');
});
