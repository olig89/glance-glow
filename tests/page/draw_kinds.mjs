// Reads a glance_glow/catalogue result (JSON) on stdin and checks the page draws every kind's
// settings with no page code of its own: every field is kept, every selector is one ha-form
// draws, and looks get the outputs' effects. Prints "ok" or exits 1 with the problems.
// Used by tests/integration/test_page_draws_any_kind.py.
import { DRAWABLE, defaultSettings, formSchema } from "../../custom_components/glance_glow/www/glance-glow-panel.js";

const input = await new Promise((resolve) => {
  let data = "";
  process.stdin.on("data", (c) => (data += c));
  process.stdin.on("end", () => resolve(JSON.parse(data)));
});

const problems = [];
const walk = (kind, path, selector) => {
  for (const [type, config] of Object.entries(selector || {})) {
    if (!DRAWABLE.includes(type)) problems.push(`${kind}: ${path} uses ${type}, which the page can't draw`);
    if (type === "object") {
      for (const [name, f] of Object.entries(config?.fields || {})) {
        walk(kind, `${path}.${name}`, f.selector);
        if (name === "effect" && config.fields.color && !f.selector.select?.options?.some((o) => o.value === "test_effect")) {
          problems.push(`${kind}: ${path} is a look without the outputs' effects`);
        }
      }
    }
  }
};
for (const kind of input.kinds) {
  const form = formSchema(kind.schema, ["test_effect"]);
  if (form.length !== kind.schema.length || form.some((f, i) => f.name !== kind.schema[i].name)) {
    problems.push(`${kind.kind}: fields lost`);
  }
  for (const item of form) walk(kind.kind, item.name, item.selector);
  defaultSettings(kind.schema); // must not throw
}
if (problems.length) {
  console.log(problems.join("\n"));
  process.exit(1);
}
console.log("ok");
