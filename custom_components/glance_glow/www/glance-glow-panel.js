// Glance Glow sidebar page. Plain web component: no build step, no dependencies.
//
// Live data comes from one websocket subscription (glance_glow/subscribe): everyone gets the
// shelf (each alert's name, state and colours); admins also get every alert's settings and the
// house. Changes go through glance_glow/save_alert, remove_alert, reorder, save_house and
// set_mode; the websocket refuses them to non-admins.
//
// Block settings are drawn with Home Assistant's own ha-form from each block kind's schema
// (glance_glow/catalogue), so a new block needs no code here. The only custom pieces are the
// look editor (with Test), the block stack and the error-path mapper (mapErrors), which puts a
// row's error (blocks[2].kinds[1].pattern) on the field ha-form can show it on.
//
// The pure helpers at the bottom are exported for tests (tests/page/); the element is defined
// only where there is a browser.

// Must match manifest.json and const.py VERSION (a test checks). Compared with the running
// integration so a tab still holding old page code after an update says so.
const PANEL_VERSION = "0.3.0";

const STATES = ["off", "scheduled", "running", "heads_up", "needs_you"];
const STATE_LABEL = { off: "Off", scheduled: "Scheduled", running: "Running", heads_up: "Heads up", needs_you: "Needs you" };
const MODE_LABEL = { off: "Off", log_only: "Log only", live: "Live" };
const MODE_HELP = {
  off: "Off forgets what the inputs remember (a latch, a calendar day it was holding): it shows nothing and runs nothing. Acknowledgements are kept.",
  log_only: "Works out its state and writes it in the logbook, but touches no light and runs no action. New alerts start here.",
  live: "Shows on its lights and runs its actions.",
};
const HOLD_LABEL = { snooze: "Snoozed", night: "Night" };
const LOOK_STATES = ["needs_you", "heads_up", "running", "scheduled"];
const STAGES = ["input", "modifier", "reaction", "output"];
const STAGE_LABEL = { input: "Inputs", modifier: "Modifiers", reaction: "Reactions", output: "Outputs", unknown: "Not supported by this version" };
const STAGE_HELP = {
  input: "What makes the alert true. Each input proposes a state; the most urgent one shows (equal ones: the first in this list).",
  modifier: "Hide, hold or change what the inputs propose: only when, acknowledged, snoozed, timed out, night.",
  reaction: "What a press does, by state. The first reaction in this list that handles a press wins.",
  output: "Where the alert shows.",
  unknown: "Kept as they are and skipped, so a newer version can use them again.",
};
const STATE_HELP = {
  scheduled: "Something will happen on its own; nothing to do.",
  running: "It's happening now.",
  heads_up: "Soon: the bins go out tonight, the plants are due today.",
  needs_you: "Act now.",
};
const ERRORS = {
  not_set_up: "Glance Glow isn't set up. Add it under Settings → Devices & services.",
  unknown_alert: "That alert no longer exists. The page has been refreshed.",
  invalid_order: "The list of alerts changed meanwhile. Try again.",
  unreadable: "The stored settings can't be read, so nothing is saved over them.",
  not_available: "Glance Glow isn't running.",
  unauthorized: "Only an administrator can change this.",
  room_routines: "A Room Routines room controls this light: Glance Glow never writes to it.",
};
const ATTENTION_LABEL = { none: "None", flash: "Flash", brighten: "Brighten", default: "Default" };
const EDITOR_HELP =
  "The editor couldn't load. Open Settings → Automations & scenes once, then come back to this page.";

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function loadPref(key, fallback) {
  try {
    const v = localStorage.getItem("glance-glow:" + key);
    return v === null ? fallback : JSON.parse(v);
  } catch (e) {
    return fallback;
  }
}
function savePref(key, value) {
  try {
    localStorage.setItem("glance-glow:" + key, JSON.stringify(value));
  } catch (e) {
    /* private window or storage blocked: the view just won't be remembered */
  }
}

// Times come as ISO strings, or (logbook entries) as seconds since the epoch.
const toDate = (t) => new Date(typeof t === "number" ? t * 1000 : t);
const hhmm = (t) => (t ? toDate(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");
function when(iso) {
  if (!iso) return "";
  const d = toDate(iso);
  const today = d.toDateString() === new Date().toDateString();
  return today ? hhmm(iso) : `${d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" })} ${hhmm(iso)}`;
}

// ---- ha-form ------------------------------------------------------------------------------------

// ha-form isn't in the app's start-up bundle (docs/spike-ha-form.md): load the config panel's
// automation editor, which defines ha-form, every selector and the condition and action editors.
let haFormLoading = null;
function loadHaForm() {
  if (haFormLoading) return haFormLoading;
  haFormLoading = (async () => {
    if (customElements.get("ha-form")) return true;
    try {
      await customElements.whenDefined("partial-panel-resolver");
      const routes = document.createElement("partial-panel-resolver")._getRoutes({
        tmp: { url_path: "tmp", component_name: "config" },
      });
      await routes.routes.tmp.load();
      await customElements.whenDefined("ha-panel-config");
      await document.createElement("ha-panel-config").routerOptions.routes.automation.load();
    } catch (err) {
      /* fall through to the card helpers */
    }
    if (!customElements.get("ha-form") && window.loadCardHelpers) {
      try {
        const helpers = await window.loadCardHelpers();
        const card = await helpers.createCardElement({ type: "entities", entities: [] });
        await card.constructor.getConfigElement();
      } catch (err) {
        /* reported below */
      }
    }
    await Promise.race([customElements.whenDefined("ha-form"), new Promise((r) => setTimeout(r, 8000))]);
    return !!customElements.get("ha-form");
  })();
  return haFormLoading;
}

// ---- the page -----------------------------------------------------------------------------------

const Base = globalThis.HTMLElement ?? class {};

class GlanceGlowPanel extends Base {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._tab = loadPref("tab", "shelf");
    this._data = null; // the snapshot
    this._error = null; // the subscription failed
    this._catalogue = null; // block kinds (admins)
    this._formsReady = null; // null: not tried; true / false: ha-form loaded or not
    this._open = null; // alert id whose detail is open
    this._history = {}; // alert id -> {loading, entries, error}
    this._houseDraft = null; // {house_blocks, default_snooze_minutes, lights, errors}
    this._editor = null; // {id (null: new), draft: alert config, errors, effects}
    this._choosing = false; // picking how a new alert starts
    this._dragging = null; // alert id being dragged on the shelf
    this._notice = null; // {text, bad}
    this._busy = false;
    this._forms = []; // mounted ha-form elements
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    for (const f of this._forms) f.hass = hass;
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) mb.hass = hass;
    if (first) {
      this._subscribe();
      this._render();
    }
  }

  set narrow(v) {
    this._narrow = v;
    for (const f of this._forms) f.narrow = v;
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) mb.narrow = v;
  }

  connectedCallback() {
    if (this._hass && !this._unsub) this._subscribe();
  }

  disconnectedCallback() {
    if (this._unsub) {
      this._unsub.then((u) => u()).catch(() => {});
      this._unsub = null;
    }
  }

  get _admin() {
    return !!this._hass?.user?.is_admin;
  }

  _subscribe() {
    if (this._unsub) return;
    this._unsub = this._hass.connection
      .subscribeMessage(
        (data) => {
          this._data = data;
          this._error = null;
          if (data.admin) this._loadCatalogue();
          if (!this._editing()) this._render();
        },
        { type: "glance_glow/subscribe" }
      )
      .catch((err) => {
        this._error = err.message || String(err);
        this._unsub = null;
        this._render();
      });
  }

  async _loadCatalogue() {
    if (this._catalogue || this._catalogueLoading) return;
    this._catalogueLoading = true;
    try {
      this._catalogue = await this._hass.callWS({ type: "glance_glow/catalogue" });
    } catch (err) {
      this._notice = { text: `Couldn't load the block catalogue: ${err.message || err}`, bad: true };
    }
    this._formsReady = await loadHaForm();
    this._catalogueLoading = false;
    if (!this._editing()) this._render();
  }

  _editing() {
    return !!(this._houseDraft || this._dragging || this._editor || this._choosing);
  }

  _kind(name) {
    return this._catalogue?.kinds.find((k) => k.kind === name) || null;
  }

  async _call(msg, done) {
    if (this._busy) return null;
    this._busy = true;
    try {
      const result = await this._hass.callWS(msg);
      if (done) this._notice = { text: done };
      return result;
    } catch (err) {
      this._notice = { text: ERRORS[err.code] || err.message || String(err), bad: true };
      return null;
    } finally {
      this._busy = false;
    }
  }

  // ---- rendering ----

  _render() {
    if (!this._hass) return;
    const d = this._data;
    const admin = this._admin;
    if (this._tab === "house" && !admin) this._tab = "shelf";
    this.shadowRoot.innerHTML = `
      <style>${STYLES}</style>
      <div class="toolbar">
        <ha-menu-button></ha-menu-button>
        <div class="title">Glance Glow</div>
      </div>
      ${admin ? `<div class="tabs">
        <button class="tab ${this._tab === "shelf" ? "on" : ""}" data-tab="shelf">Alerts</button>
        <button class="tab ${this._tab === "house" ? "on" : ""}" data-tab="house">House</button>
      </div>` : ""}
      <div class="content">
        ${d && d.version && d.version !== PANEL_VERSION ? `<div class="card warn">Glance Glow was updated to ${esc(d.version)}, but this page is still the old version (${PANEL_VERSION}). <button class="btn small" data-action="reload">Reload the page</button></div>` : ""}
        ${this._error ? `<div class="card warn">Couldn't load Glance Glow: ${esc(this._error)}</div>` : ""}
        ${!d && !this._error ? `<div class="card">Loading…</div>` : ""}
        ${d && !d.set_up ? `<div class="card">${esc(ERRORS.not_set_up)}</div>` : ""}
        ${d?.error ? `<div class="card warn">${esc(d.error)}</div>` : ""}
        ${this._notice ? `<div class="card notice ${this._notice.bad ? "warn" : ""}" role="status">${esc(this._notice.text)} <button class="iconbtn" data-action="dismiss" aria-label="Dismiss"><ha-icon icon="mdi:close"></ha-icon></button></div>` : ""}
        ${d?.set_up ? this._body(d) : ""}
      </div>`;
    const mb = this.shadowRoot.querySelector("ha-menu-button");
    if (mb) {
      mb.hass = this._hass;
      mb.narrow = this._narrow;
    }
    this._mountForms();
    this._bind();
  }

  _body(d) {
    if (this._tab === "house") return this._house(d);
    if (this._editor) return this._alertEditor(d);
    if (this._choosing) return this._chooser();
    const alert = this._open && d.alerts.find((a) => a.id === this._open);
    if (alert) return this._detail(d, alert);
    return this._shelf(d); // (a just-saved alert opens when the next snapshot brings it)
  }

  // ---- the shelf ----

  _lamp(a, big = false) {
    const looks = a.looks || [];
    const rgb = (l) => `rgb(${l.color.map(Number).join(",")})`;
    const cls = ["lamp"];
    if (big) cls.push("big");
    if (!a.state || a.state === "off" || !looks.length) cls.push("dark");
    else if (!a.visible) cls.push("hidden");
    if (a.visible && a.state === "needs_you") cls.push("pulse");
    if (looks.length > 1) cls.push("alternate");
    const style = looks.length
      ? `--c1:${rgb(looks[0])};--c2:${rgb(looks[1] || looks[0])};--glow:${0.35 + (0.65 * (looks[0].brightness ?? 100)) / 100};--period:${(a.period || 3) * looks.length}s`
      : "";
    const label = a.state ? STATE_LABEL[a.state] || a.state : "Not running";
    return `<span class="${cls.join(" ")}" style="${style}" role="img" aria-label="${esc(label)}"></span>`;
  }

  _stateLine(a, d) {
    if (!d.running) return `<span class="muted">Not running yet</span>`;
    const bits = [`<b>${esc(STATE_LABEL[a.state] || a.state || "—")}</b>`];
    if (a.since && a.state !== "off") bits.push(`since ${esc(when(a.since))}`);
    for (const h of a.holds || []) {
      bits.push(`${esc(HOLD_LABEL[h.kind] || h.kind)}${h.until ? ` until ${esc(when(h.until))}` : ""}`);
    }
    return bits.join(" · ");
  }

  _modePill(a) {
    if (!a.mode) return "";
    return `<span class="pill mode-${esc(a.mode)}" title="${esc(MODE_HELP[a.mode] || "")}">${esc(MODE_LABEL[a.mode] || a.mode)}</span>`;
  }

  _shelf(d) {
    const admin = this._admin;
    const add = admin && this._catalogue ? `<div class="addrow"><button class="btn primary" data-action="new-alert"><ha-icon icon="mdi:plus"></ha-icon> New alert</button></div>` : "";
    if (!d.alerts.length) {
      return `<div class="card empty">No alerts yet.${admin ? " Alerts are made of blocks: an input that makes the alert true, the lights it shows on, and what a press does." : ""}</div>${add}`;
    }
    const n = d.alerts.length;
    return `
      ${!d.running ? `<div class="card notice">The alerts below are saved but not running: this version can't run them yet.</div>` : ""}
      <div class="shelf" role="list">
        ${d.alerts
          .map(
            (a, i) => `
          <div class="alert card ${this._dragging === a.id ? "dragging" : ""}" role="listitem" data-alert="${esc(a.id)}">
            ${admin && n > 1 ? `<span class="handle" draggable="true" title="Drag to reorder" aria-hidden="true"><ha-icon icon="mdi:drag-vertical"></ha-icon></span>` : ""}
            <button class="open" data-open="${esc(a.id)}" aria-label="${esc(a.name)}: details">
              ${this._lamp(a)}
              <span class="grow">
                <span class="name">${esc(a.name)}</span>
                <span class="state">${this._stateLine(a, d)}</span>
                ${a.reason ? `<span class="meta reason">${esc(a.reason)}</span>` : ""}
              </span>
            </button>
            ${this._modePill(a)}
            ${admin && n > 1 ? `<span class="moves">
              <button class="iconbtn" data-move="${i}" data-dir="-1" ${i === 0 ? "disabled" : ""} aria-label="Move ${esc(a.name)} up"><ha-icon icon="mdi:chevron-up"></ha-icon></button>
              <button class="iconbtn" data-move="${i}" data-dir="1" ${i === n - 1 ? "disabled" : ""} aria-label="Move ${esc(a.name)} down"><ha-icon icon="mdi:chevron-down"></ha-icon></button>
            </span>` : ""}
          </div>`
          )
          .join("")}
      </div>
      ${admin && n > 1 ? `<p class="explain">When two alerts share a light, the one higher in this list shows.</p>` : ""}
      ${add}`;
  }

  // ---- one alert ----

  _detail(d, a) {
    const admin = this._admin;
    const h = this._history[a.id];
    return `
      <button class="btn text back" data-action="back"><ha-icon icon="mdi:arrow-left"></ha-icon> All alerts</button>
      <div class="card detail">
        <div class="detailhead">
          ${this._lamp(a, true)}
          <div class="grow">
            <div class="name big">${esc(a.name)}</div>
            <div class="state">${this._stateLine(a, d)}</div>
            ${a.reason ? `<div class="meta reason">${esc(a.reason)}</div>` : ""}
          </div>
        </div>
        ${this._modeRow(d, a)}
        ${admin ? this._blockProblems(a) : ""}
        ${admin && a.config ? `<div class="row"><button class="btn" data-edit="${esc(a.id)}"><ha-icon icon="mdi:pencil"></ha-icon> Edit</button></div>` : ""}
      </div>
      ${admin ? `<h2>History</h2>
      <div class="card history">
        ${!h || h.loading ? `<div class="muted">Loading…</div>` : ""}
        ${h?.error ? `<div class="muted">${esc(h.error)}</div>` : ""}
        ${h?.entries && !h.entries.length ? `<div class="muted">Nothing in the last 24 hours.</div>` : ""}
        ${(h?.entries || [])
          .map((e) => `<div class="logrow"><span class="when">${esc(when(e.when))}</span> ${esc(e.message || `${e.name ? `${e.name}: ` : ""}${STATE_LABEL[e.state] || MODE_LABEL[e.state] || e.state || ""}`)}</div>`)
          .join("")}
      </div>` : ""}`;
  }

  _modeRow(d, a) {
    if (!this._admin || !d.running) {
      return a.mode ? `<div class="row"><span class="label">Mode</span> ${this._modePill(a)} <span class="meta">${esc(MODE_HELP[a.mode] || "")}</span></div>` : "";
    }
    return `<div class="row">
        <span class="label" id="mode-label">Mode</span>
        <span class="segmented" role="radiogroup" aria-labelledby="mode-label">
          ${Object.keys(MODE_LABEL)
            .map((m) => `<button role="radio" aria-checked="${a.mode === m}" class="seg ${a.mode === m ? "on" : ""}" data-mode="${m}" data-alert="${esc(a.id)}">${MODE_LABEL[m]}</button>`)
            .join("")}
        </span>
      </div>
      <div class="meta">${esc(MODE_HELP[a.mode] || "")}</div>`;
  }

  _blockProblems(a) {
    const rows = (a.errors || []).map(esc);
    if (a.last_action_error) rows.push(`Last action failed: ${esc(a.last_action_error)}`);
    for (const b of a.config?.blocks || []) {
      const status = a.blocks?.[b.id];
      const title = this._kind(b.kind)?.title || b.kind;
      if (status && !status.supported) rows.push(`${esc(b.kind)}: not supported by this version (kept, skipped)`);
      for (const e of status?.errors || []) rows.push(`${esc(title)}: ${esc(e.path)} ${esc(e.message)}`);
    }
    return rows.length ? `<div class="problems"><ha-icon icon="mdi:alert-outline"></ha-icon><div>${rows.map((r) => `<div>${r}</div>`).join("")}</div></div>` : "";
  }

  async _openAlert(id) {
    this._open = id;
    this._render();
    if (!this._admin) return;
    this._history[id] = { loading: true };
    try {
      const result = await this._hass.callWS({ type: "glance_glow/history", alert_id: id });
      this._history[id] = { entries: result.entries };
    } catch (err) {
      this._history[id] = { error: err.message || String(err) };
    }
    if (this._open === id && !this._editing()) this._render();
  }

  // ---- the alert editor ----

  async _openEditor(id) {
    const a = this._data.alerts.find((x) => x.id === id);
    if (!a?.config) return;
    const draft = JSON.parse(JSON.stringify(a.config));
    draft.blocks = this._withDefaults(draft.blocks);
    this._editor = { id, draft, errors: [], effects: [] };
    this._render();
    this._loadEffects();
  }

  _effectsSoon() {
    clearTimeout(this._effectsTimer);
    this._effectsTimer = setTimeout(() => this._loadEffects(), 800);
  }

  // The effects the alert's outputs offer, for the look editor (asked again when outputs change).
  async _loadEffects() {
    const ed = this._editor;
    if (!ed) return;
    try {
      const caps = await this._hass.callWS({ type: "glance_glow/look_capabilities", blocks: ed.draft.blocks || [] });
      if (this._editor !== ed) return;
      const before = JSON.stringify([ed.effects, ed.lights]);
      ed.effects = caps.effects || [];
      ed.lights = caps.lights || {};
      if (JSON.stringify([ed.effects, ed.lights]) !== before) this._render();
    } catch (err) {
      /* the effect list just stays as it was */
    }
  }

  _lookOf(state) {
    const own = this._editor?.draft.looks?.[state];
    return own || this._catalogue?.default_looks?.[state] || { color: [255, 255, 255], brightness: 100, effect: null, attention: "none", flash: false };
  }

  _lookPreview(state) {
    const l = this._lookOf(state);
    const c = `rgb(${l.color.map(Number).join(",")})`;
    const pulse = state === "needs_you" ? " pulse" : "";
    return `<span class="lamp${pulse}" data-preview="${state}" style="--c1:${c};--c2:${c};--glow:${0.35 + (0.65 * (l.brightness ?? 100)) / 100}"></span>`;
  }

  _alertEditor(d) {
    const ed = this._editor;
    const a = ed.id && d.alerts.find((x) => x.id === ed.id);
    const errors = mapErrors(ed.errors, "blocks", (i) => this._kind(ed.draft.blocks?.[i]?.kind)?.schema);
    const lookErrors = (state) =>
      Object.entries(errors.fields)
        .filter(([path]) => path === `looks.${state}` || path.startsWith(`looks.${state}.`))
        .map(([, m]) => m);
    const canTest = !!(ed.id && d.running);
    return `
      <button class="btn text back" data-action="close-editor"><ha-icon icon="mdi:arrow-left"></ha-icon> ${a ? esc(a.name) : "All alerts"}</button>
      ${!ed.id ? `<h2>New alert</h2>` : ""}
      ${this._formsWarning()}
      ${errors.base.length ? `<div class="card warn">${errors.base.map(esc).join("<br>")}</div>` : ""}
      <div class="card"><div data-form="alert-info"></div></div>
      ${this._blockStack(d, errors)}
      <h2>Looks</h2>
      <p class="explain">How each state shows on the alert's lights. A state the alert never reaches can stay as it is; a calendar kind's own look replaces these.${canTest ? " <b>Test</b> shows a look on the real lights for ten seconds, in any mode." : ""} <b>Attention when it starts</b> draws the eye when the state begins: a flash, or a brighten (full brightness for a few seconds, then the look). Default uses each light's own setting (House, Lights).</p>
      ${defaultsLine(ed.lights, (id) => this._lightName(id))}
      <div class="looks">
        ${LOOK_STATES.map((state) => {
          const own = !!ed.draft.looks?.[state];
          const errs = lookErrors(state);
          return `<div class="card look" data-look="${state}">
            <div class="lookhead">
              ${this._lookPreview(state)}
              <div class="grow">
                <div class="blocktitle">${esc(STATE_LABEL[state])}${own ? "" : ` <span class="tag">Default</span>`}</div>
                <div class="meta">${esc(STATE_HELP[state])}</div>
              </div>
              ${canTest ? `<button class="btn small" data-test="${state}" aria-label="Test ${esc(STATE_LABEL[state])} on the lights"><ha-icon icon="mdi:lightbulb-on-outline"></ha-icon> Test</button>` : ""}
              ${own ? `<button class="iconbtn" data-reset-look="${state}" aria-label="Back to the default ${esc(STATE_LABEL[state])} look" title="Back to the default"><ha-icon icon="mdi:restore"></ha-icon></button>` : ""}
            </div>
            <div data-form="look:${state}"></div>
            ${errs.length ? `<div class="bad">${errs.map(esc).join("<br>")}</div>` : ""}
          </div>`;
        }).join("")}
      </div>
      ${ed.id && !canTest ? `<p class="meta">Test works while Glance Glow is running.</p>` : ""}
      <div class="savebar">
        <button class="btn primary" data-action="save-alert" ${this._busy ? "disabled" : ""}>Save</button>
        <button class="btn" data-action="close-editor">Cancel</button>
        <span class="grow"></span>
        ${ed.id ? `<button class="btn danger" data-action="delete-alert"><ha-icon icon="mdi:delete-outline"></ha-icon> Delete</button>` : ""}
      </div>`;
  }

  // ---- a new alert: blank or from a starting point ----

  _chooser() {
    const points = this._catalogue?.starting_points || [];
    return `
      <button class="btn text back" data-action="close-chooser"><ha-icon icon="mdi:arrow-left"></ha-icon> All alerts</button>
      <h2>New alert</h2>
      <p class="explain">Start from a ready-made stack and change what you need, or from nothing. Every new alert starts in <b>Log only</b>: it writes what it would do in the logbook and touches no light until you make it live.</p>
      <div class="points">
        ${points
          .map((p) => `<button class="card point" data-point="${esc(p.id)}">
            <span class="blocktitle">${esc(p.title)}</span>
            <span class="meta">${esc(p.description)}</span>
            <span class="chips">${p.blocks.map((b) => `<span class="chip">${esc(this._kind(b.kind)?.title || b.kind)}</span>`).join("")}</span>
          </button>`)
          .join("")}
        <button class="card point" data-point="">
          <span class="blocktitle">Blank</span>
          <span class="meta">No blocks yet: add them yourself.</span>
        </button>
      </div>`;
  }

  _newAlert(pointId) {
    const p = (this._catalogue?.starting_points || []).find((x) => x.id === pointId);
    const draft = p
      ? { name: p.name, looks: JSON.parse(JSON.stringify(p.looks || {})), blocks: JSON.parse(JSON.stringify(p.blocks)), button: null }
      : { name: "", looks: {}, blocks: [], button: null };
    draft.blocks = this._withDefaults(draft.blocks);
    this._choosing = false;
    this._editor = { id: null, draft, errors: [], effects: [] };
    this._render();
    this._loadEffects();
  }

  // Blocks as the editor shows them: a field left at its default shows that default (ha-form
  // shows a missing value as empty). Saving stores the same settings the server would fill in.
  _withDefaults(blocks) {
    return (blocks || []).map((b) => {
      const kind = this._kind(b.kind);
      return kind ? { ...b, settings: { ...defaultSettings(kind.schema), ...(b.settings || {}) } } : b;
    });
  }

  // ---- the block stack ----

  _blockStack(d, errors) {
    const ed = this._editor;
    const status = d.alerts.find((x) => x.id === ed.id)?.blocks || {};
    const groups = groupBlocks(ed.draft.blocks || [], (k) => this._kind(k));
    const kinds = this._catalogue?.kinds || [];
    return `
      <h2>Blocks</h2>
      <p class="explain">If this (inputs), and this (modifiers), then that (reactions and outputs). Conditions are Home Assistant's own.</p>
      ${[...STAGES, "unknown"]
        .map((stage) => {
          const items = groups[stage] || [];
          const addable = kinds.filter((k) => k.stages[0] === stage);
          if (stage === "unknown" && !items.length) return "";
          return `<section class="stage" aria-label="${esc(STAGE_LABEL[stage])}">
            <h3>${esc(STAGE_LABEL[stage])}</h3>
            <p class="meta">${esc(STAGE_HELP[stage])}</p>
            ${items
              .map((it, pos) =>
                this._blockCard(it.block, it.index, status[it.block.id], errors.rows[it.index], "alert", {
                  up: pos > 0,
                  down: pos < items.length - 1,
                  unknown: stage === "unknown",
                })
              )
              .join("")}
            ${stage === "reaction" ? this._pressOrder() : ""}
            ${addable.length ? `<div class="addrow">${addable
              .map((k) => `<button class="btn small" data-add-block="${esc(k.kind)}" title="${esc(k.description || "")}"><ha-icon icon="mdi:plus"></ha-icon> ${esc(k.title)}</button>`)
              .join("")}</div>` : ""}
          </section>`;
        })
        .join("")}`;
  }

  // Blocks that react to presses, in the order that decides which one gets a press. Shown when
  // one of them sits in another group (Acknowledge and Snooze are modifiers too), so the order
  // between them can still be set.
  _pressOrder() {
    const blocks = this._editor.draft.blocks || [];
    const reacting = blocks.map((b, index) => ({ b, index, kind: this._kind(b.kind) })).filter((x) => x.kind?.stages.includes("reaction"));
    if (reacting.length < 2 || reacting.every((x) => x.kind.stages[0] === "reaction")) return "";
    return `<div class="card pressorder">
      <div class="blocktitle">Who gets a press</div>
      <div class="meta">The first block in this order that handles a press in the alert's state wins.</div>
      <ol>${reacting
        .map((x, pos) => {
          const gestures = (x.b.settings?.gestures || []).join(", ");
          return `<li><span class="grow">${esc(x.kind.title)}${gestures ? ` <span class="meta inline">(${esc(gestures)})</span>` : ""}</span>
            <button class="iconbtn" data-pmove="${x.index}" data-dir="-1" ${pos ? "" : "disabled"} aria-label="Move ${esc(x.kind.title)} earlier"><ha-icon icon="mdi:chevron-up"></ha-icon></button>
            <button class="iconbtn" data-pmove="${x.index}" data-dir="1" ${pos < reacting.length - 1 ? "" : "disabled"} aria-label="Move ${esc(x.kind.title)} later"><ha-icon icon="mdi:chevron-down"></ha-icon></button></li>`;
        })
        .join("")}</ol>
    </div>`;
  }

  async _saveAlert() {
    const ed = this._editor;
    const result = await this._call({ type: "glance_glow/save_alert", alert: ed.draft });
    if (!result) return this._render();
    if (!result.ok) {
      ed.errors = result.errors;
      this._notice = { text: "Not saved: see the marked fields.", bad: true };
      return this._render();
    }
    this._editor = null;
    const warnings = (result.warnings || []).map((w) => w.message);
    this._notice = { text: [`${result.alert.name} saved.`, ...warnings].join(" ") };
    this._openAlert(result.alert.id);
  }

  async _deleteAlert() {
    const ed = this._editor;
    if (!confirm(`Delete ${ed.draft.name || "this alert"}? Its lights go off and its history stays in the logbook.`)) return;
    const result = await this._call({ type: "glance_glow/remove_alert", alert_id: ed.id }, `${ed.draft.name} deleted.`);
    if (!result) return this._render();
    this._editor = null;
    this._open = null;
    this._render();
  }

  async _test(state) {
    const ed = this._editor;
    const result = await this._call({ type: "glance_glow/test", alert_id: ed.id, state, look: this._lookOf(state) });
    if (result && !result.ok) this._notice = { text: result.errors.map((e) => e.message).join("; "), bad: true };
    else if (result) this._notice = { text: `Showing ${STATE_LABEL[state]} on the lights for ten seconds.` };
    this._render();
  }

  // ---- the house ----

  _house(d) {
    const draft = this._houseDraft;
    const house = draft || d.house || { house_blocks: [], default_snooze_minutes: 60 };
    // One house block per kind: an alert's own block of a kind replaces the house's.
    const houseKinds = (this._catalogue?.kinds || []).filter((k) => k.house && !house.house_blocks.some((b) => b.kind === k.kind));
    const errors = mapErrors(draft?.errors || [], "house_blocks", (i) => this._kind(house.house_blocks[i]?.kind)?.schema);
    const blocks = house.house_blocks
      .map((b, i) => this._blockCard(b, i, d.house?.blocks?.[b.id], errors.rows[i], "house"))
      .join("");
    return `
      <p class="explain">House blocks apply to every alert that has no block of the same kind: an alert's own block replaces the house's.</p>
      ${this._formsWarning()}
      <h2>Default snooze</h2>
      <div class="card"><div data-form="snooze"></div></div>
      ${this._lightsSection(d, house)}
      <h2>House blocks</h2>
      ${errors.base.length ? `<div class="card warn">${errors.base.map(esc).join("<br>")}</div>` : ""}
      ${blocks || `<div class="card muted">No house blocks.</div>`}
      ${houseKinds.length
        ? `<div class="addrow">${houseKinds
            .map((k) => `<button class="btn" data-add-house="${esc(k.kind)}"><ha-icon icon="mdi:plus"></ha-icon> ${esc(k.title)}</button>`)
            .join("")}</div>`
        : (this._catalogue?.kinds || []).some((k) => k.house) ? "" : `<p class="meta">This version has no block that can be a house block.</p>`}
      <div class="savebar">
        <button class="btn primary" data-action="save-house" ${draft ? "" : "disabled"}>Save</button>
        <button class="btn" data-action="cancel-house" ${draft ? "" : "disabled"}>Cancel</button>
      </div>`;
  }

  _lightName(id) {
    return this._hass?.states?.[id]?.attributes?.friendly_name || id;
  }

  // The Lights list: every light an alert's Light block uses, then entries no alert uses.
  _lightsSection(d, house) {
    const saved = d.house?.lights || {};
    const rows = houseLights(d.house?.light_targets || [], house.lights || saved);
    const errors = this._houseDraft?.errors || [];
    const running = !!d.running;
    const cards = rows
      .map((row) => {
        const id = row.entity_id;
        const known = !!this._hass?.states?.[id];
        const marks = [
          !row.used ? "No alert uses it" : "",
          !known ? "Not in Home Assistant" : "",
        ].filter(Boolean);
        const base = lightErrors(errors, id).base;
        const tryable = running && known && (saved[id]?.attention || "none") !== "none";
        return `<div class="card light" data-light="${esc(id)}">
          <div class="blockhead">
            <div class="grow">
              <div class="blocktitle">${esc(this._lightName(id))}</div>
              <div class="meta">${esc(id)}${marks.map((m) => ` <span class="tag">${esc(m)}</span>`).join("")}</div>
            </div>
            <button class="btn small" data-try="${esc(id)}" ${tryable && !this._lightChanged(id) ? "" : "disabled"} title="Plays the saved attention once on the light" aria-label="Try ${esc(this._lightName(id))}"><ha-icon icon="mdi:play-outline"></ha-icon> Try</button>
            ${!row.used ? `<button class="iconbtn" data-forget="${esc(id)}" aria-label="Forget ${esc(id)}" title="Forget its settings"><ha-icon icon="mdi:delete-outline"></ha-icon></button>` : ""}
          </div>
          <div data-form="light:${esc(id)}"></div>
          ${base ? `<div class="bad">${esc(base)}</div>` : ""}
        </div>`;
      })
      .join("");
    return `
      <h2>Lights</h2>
      <p class="explain">Each light's own settings. The <b>resting level</b> scales every look's brightness on it (a bright bulb next to small LEDs). The <b>attention</b> is what a look's Default does when its state starts; <b>brighten</b> shows the brighten level for a few seconds, then the look (at night, at most twice the night brightness). <b>Try</b> plays the saved attention on the light${running ? "" : " (while Glance Glow is running)"}.</p>
      ${cards || `<div class="card muted">No alert shows on a light yet: add a Light output to an alert.</div>`}`;
  }

  _lightChanged(id) {
    const draft = this._houseDraft;
    if (!draft) return false;
    return JSON.stringify(draft.lights?.[id] ?? null) !== JSON.stringify(this._data?.house?.lights?.[id] ?? null);
  }

  _updateTry(id) {
    const btn = this.shadowRoot.querySelector(`[data-try="${CSS.escape(id)}"]`);
    if (!btn) return;
    const saved = this._data?.house?.lights?.[id];
    btn.disabled = !(this._data?.running && this._hass?.states?.[id] && (saved?.attention || "none") !== "none" && !this._lightChanged(id));
  }

  async _tryLight(id) {
    const result = await this._call({ type: "glance_glow/try_light", light: id });
    if (result) {
      const attention = this._data?.house?.lights?.[id]?.attention || "none";
      this._notice = result.played
        ? { text: `${ATTENTION_LABEL[attention]} on ${this._lightName(id)}.` }
        : { text: `Nothing played on ${this._lightName(id)}: it is unavailable or its attention is None.`, bad: true };
    }
    this._render();
  }

  _formsWarning() {
    if (this._formsReady === false) return `<div class="card warn">${esc(EDITOR_HELP)}</div>`;
    if (this._formsReady === null) return `<div class="card muted">Loading the editor…</div>`;
    return "";
  }

  // One block: its title, description, ha-form and remove. ``where`` says whose list it is in.
  _blockCard(b, i, status, rowErrors, where, move = null) {
    const kind = this._kind(b.kind);
    const unknown = !kind || (status && !status.supported) || move?.unknown;
    return `
      <div class="card block ${unknown ? "unknown" : ""}" data-block="${i}">
        <div class="blockhead">
          <div class="grow">
            <div class="blocktitle">${esc(kind?.title || b.kind)}</div>
            ${unknown ? `<div class="meta">Not supported by this version: kept as it is and skipped.</div>` : kind.description ? `<div class="meta">${esc(kind.description)}</div>` : ""}
          </div>
          ${move ? `<button class="iconbtn" data-bmove="${i}" data-dir="-1" ${move.up ? "" : "disabled"} aria-label="Move ${esc(kind?.title || b.kind)} up"><ha-icon icon="mdi:chevron-up"></ha-icon></button>
          <button class="iconbtn" data-bmove="${i}" data-dir="1" ${move.down ? "" : "disabled"} aria-label="Move ${esc(kind?.title || b.kind)} down"><ha-icon icon="mdi:chevron-down"></ha-icon></button>` : ""}
          <button class="iconbtn" data-remove="${where}:${i}" aria-label="Remove ${esc(kind?.title || b.kind)}"><ha-icon icon="mdi:delete-outline"></ha-icon></button>
        </div>
        ${!unknown && kind.schema.length ? `<div data-form="${where}:${i}"></div>` : ""}
        ${rowErrors?.base && (unknown || !kind?.schema.length) ? `<div class="bad">${esc(rowErrors.base)}</div>` : ""}
      </div>`;
  }

  _houseDraftStart() {
    if (!this._houseDraft) {
      // Enable Save and Cancel without drawing the page again (that would drop the field's focus).
      this.shadowRoot.querySelectorAll('[data-action="save-house"], [data-action="cancel-house"]').forEach((b) => (b.disabled = false));
      const h = this._data.house;
      this._houseDraft = {
        house_blocks: JSON.parse(JSON.stringify(h.house_blocks)),
        default_snooze_minutes: h.default_snooze_minutes,
        lights: JSON.parse(JSON.stringify(h.lights || {})),
        errors: [],
      };
    }
    return this._houseDraft;
  }

  async _saveHouse() {
    const draft = this._houseDraft;
    const result = await this._call({
      type: "glance_glow/save_house",
      house_blocks: draft.house_blocks,
      default_snooze_minutes: draft.default_snooze_minutes,
      lights: draft.lights,
    });
    if (!result) return this._render();
    if (!result.ok) {
      draft.errors = result.errors;
      this._notice = { text: "Not saved: see the marked fields.", bad: true };
      return this._render();
    }
    this._houseDraft = null;
    const missing = (result.warnings || []).length;
    this._notice = { text: missing ? `House saved. ${missing === 1 ? "One light is" : `${missing} lights are`} not in Home Assistant; ${missing === 1 ? "its settings are" : "their settings are"} kept.` : "House saved." };
    this._render();
  }

  // ---- forms ----

  // ha-form elements are made after each render and put into their placeholders. Their values
  // live in the drafts; a change updates the draft and the form, never the whole page.
  _mountForms() {
    this._forms = [];
    if (!this._formsReady) return;
    for (const holder of this.shadowRoot.querySelectorAll("[data-form]")) {
      const spec = this._formSpec(holder.dataset.form);
      if (!spec) continue;
      const form = document.createElement("ha-form");
      form.hass = this._hass;
      form.narrow = !!this._narrow;
      form.schema = spec.schema;
      form.data = spec.data;
      form.error = spec.error || {};
      form.computeLabel = (s) => s.label || s.name;
      form.computeHelper = (s) => s.description || "";
      form.addEventListener("value-changed", (ev) => {
        ev.stopPropagation();
        const value = ev.detail.value;
        const changed = spec.set(value);
        form.data = value;
        if (changed) this._render();
      });
      holder.replaceChildren(form);
      this._forms.push(form);
    }
  }

  // Returns {schema, data, error, set(value)} for a placeholder; set returns true to draw the page
  // again (most changes don't: the form shows them already).
  _formSpec(key) {
    const [where, index] = key.split(":");
    if (where === "alert-info" && this._editor) {
      const ed = this._editor;
      return {
        schema: [
          { name: "name", label: "Name", required: true, selector: { text: {} } },
          { name: "button", label: "Button", description: "A push button (an event entity) whose presses reach this alert. Its reactions decide what a press does.", selector: { entity: { domain: ["event"] } } },
        ],
        data: { name: ed.draft.name || "", button: ed.draft.button || undefined },
        error: { ...fieldError(ed.errors, "name"), ...fieldError(ed.errors, "button") },
        set: (v) => {
          ed.draft.name = v.name || "";
          ed.draft.button = v.button || null;
        },
      };
    }
    if (where === "look" && this._editor) {
      const ed = this._editor;
      const state = index;
      const look = this._lookOf(state);
      return {
        schema: lookSchema(ed.effects),
        data: { ...look, effect: look.effect || "none", attention: attentionOf(look) },
        error: {},
        set: (v) => {
          ed.draft.looks = ed.draft.looks || {};
          const first = !ed.draft.looks[state];
          ed.draft.looks[state] = fromLookForm(v);
          if (first) return true; // the Default tag and the reset button
          const el = this.shadowRoot.querySelector(`[data-preview="${state}"]`);
          if (el) el.outerHTML = this._lookPreview(state);
          return false;
        },
      };
    }
    if (where === "snooze") {
      const house = this._houseDraft || this._data.house;
      return {
        schema: [{ name: "default_snooze_minutes", label: "Snooze for", required: true, description: "How long a long press (or glance_glow.snooze) hides an alert, unless its Snooze block says otherwise.", selector: { number: { min: 1, max: 1440, step: 1, mode: "box", unit_of_measurement: "min" } } }],
        data: { default_snooze_minutes: house.default_snooze_minutes },
        error: fieldError(this._houseDraft?.errors, "default_snooze_minutes"),
        set: (v) => {
          this._houseDraftStart().default_snooze_minutes = v.default_snooze_minutes;
        },
      };
    }
    if (where === "light") {
      const id = index;
      const house = this._houseDraft || this._data.house;
      const current = { ...LIGHT_DEFAULTS, ...(house.lights?.[id] || {}) };
      const errors = lightErrors(this._houseDraft?.errors || [], id);
      return {
        schema: lightSchema(current.attention),
        data: current,
        error: errors.fields,
        set: (v) => {
          const draft = this._houseDraftStart();
          const before = draft.lights[id]?.attention ?? current.attention;
          draft.lights = { ...draft.lights, [id]: fromLightForm(v) };
          this._updateTry(id);
          return draft.lights[id].attention !== before && (before === "brighten" || draft.lights[id].attention === "brighten");
        },
      };
    }
    if (where === "alert" && this._editor) {
      const ed = this._editor;
      const i = Number(index);
      const b = ed.draft.blocks[i];
      const kind = this._kind(b?.kind);
      if (!kind) return null;
      const schema = formSchema(kind.schema, ed.effects);
      const errors = mapErrors(ed.errors, "blocks", (j) => this._kind(ed.draft.blocks[j]?.kind)?.schema);
      return {
        schema,
        data: b.settings || {},
        error: errors.rows[i] || {},
        set: (v) => {
          b.settings = keepEmptyLists(schema, v, b.settings);
          if (kind.stages.includes("output")) this._effectsSoon();
        },
      };
    }
    if (where === "house") {
      const house = this._houseDraft || this._data.house;
      const b = house.house_blocks[Number(index)];
      const kind = this._kind(b?.kind);
      if (!kind) return null;
      const errors = mapErrors(this._houseDraft?.errors || [], "house_blocks", (i) => this._kind(house.house_blocks[i]?.kind)?.schema);
      return {
        schema: formSchema(kind.schema),
        data: b.settings || {},
        error: errors.rows[Number(index)] || {},
        set: (v) => {
          const hb = this._houseDraftStart().house_blocks[Number(index)];
          hb.settings = keepEmptyLists(formSchema(kind.schema), v, hb.settings);
        },
      };
    }
    return null;
  }

  // ---- events ----

  _bind() {
    const root = this.shadowRoot;
    root.querySelectorAll("[data-tab]").forEach((el) =>
      el.addEventListener("click", () => {
        this._tab = el.dataset.tab;
        savePref("tab", this._tab);
        this._open = null;
        this._render();
      })
    );
    root.querySelectorAll("[data-action]").forEach((el) =>
      el.addEventListener("click", () => this._action(el.dataset.action, el))
    );
    root.querySelectorAll("[data-open]").forEach((el) =>
      el.addEventListener("click", () => this._openAlert(el.dataset.open))
    );
    root.querySelectorAll("[data-mode]").forEach((el) =>
      el.addEventListener("click", async () => {
        const result = await this._call({ type: "glance_glow/set_mode", alert_id: el.dataset.alert, mode: el.dataset.mode });
        if (!result) this._render();
      })
    );
    root.querySelectorAll("[data-move]").forEach((el) =>
      el.addEventListener("click", () => {
        const i = Number(el.dataset.move);
        const ids = this._data.alerts.map((a) => a.id);
        const j = i + Number(el.dataset.dir);
        if (j < 0 || j >= ids.length) return;
        [ids[i], ids[j]] = [ids[j], ids[i]];
        this._reorder(ids, ids[j]);
      })
    );
    root.querySelectorAll("[data-remove]").forEach((el) =>
      el.addEventListener("click", () => {
        const [where, index] = el.dataset.remove.split(":");
        if (where === "house") {
          const draft = this._houseDraftStart();
          draft.house_blocks.splice(Number(index), 1);
          draft.errors = [];
          this._render();
        }
        if (where === "alert" && this._editor) {
          this._editor.draft.blocks.splice(Number(index), 1);
          this._editor.errors = [];
          this._render();
          this._loadEffects();
        }
      })
    );
    root.querySelectorAll("[data-bmove]").forEach((el) =>
      el.addEventListener("click", () => {
        const ed = this._editor;
        ed.draft.blocks = moveInStage(ed.draft.blocks, Number(el.dataset.bmove), Number(el.dataset.dir), (k) => this._kind(k));
        ed.errors = [];
        this._render();
      })
    );
    root.querySelectorAll("[data-pmove]").forEach((el) =>
      el.addEventListener("click", () => {
        const ed = this._editor;
        const reacts = (b) => !!this._kind(b.kind)?.stages.includes("reaction");
        ed.draft.blocks = moveAmong(ed.draft.blocks, Number(el.dataset.pmove), Number(el.dataset.dir), reacts);
        ed.errors = [];
        this._render();
      })
    );
    root.querySelectorAll("[data-add-block]").forEach((el) =>
      el.addEventListener("click", () => {
        const kind = this._kind(el.dataset.addBlock);
        this._editor.draft.blocks = [...(this._editor.draft.blocks || []), { kind: kind.kind, settings: defaultSettings(kind.schema) }];
        this._render();
        if (kind.stages.includes("output")) this._loadEffects();
      })
    );
    root.querySelectorAll("[data-point]").forEach((el) =>
      el.addEventListener("click", () => this._newAlert(el.dataset.point))
    );
    root.querySelectorAll("[data-edit]").forEach((el) =>
      el.addEventListener("click", () => this._openEditor(el.dataset.edit))
    );
    root.querySelectorAll("[data-test]").forEach((el) =>
      el.addEventListener("click", () => this._test(el.dataset.test))
    );
    root.querySelectorAll("[data-reset-look]").forEach((el) =>
      el.addEventListener("click", () => {
        delete this._editor.draft.looks[el.dataset.resetLook];
        this._render();
      })
    );
    root.querySelectorAll("[data-try]").forEach((el) =>
      el.addEventListener("click", () => this._tryLight(el.dataset.try))
    );
    root.querySelectorAll("[data-forget]").forEach((el) =>
      el.addEventListener("click", () => {
        const draft = this._houseDraftStart();
        const { [el.dataset.forget]: _gone, ...rest } = draft.lights;
        draft.lights = rest;
        this._render();
      })
    );
    root.querySelectorAll("[data-add-house]").forEach((el) =>
      el.addEventListener("click", () => {
        const kind = this._kind(el.dataset.addHouse);
        this._houseDraftStart().house_blocks.push({ kind: kind.kind, settings: defaultSettings(kind.schema) });
        this._render();
      })
    );
    this._bindDrag();
  }

  _bindDrag() {
    const root = this.shadowRoot;
    // Only the handle drags (a drag from the card's text would fight with tapping it).
    root.querySelectorAll(".alert").forEach((el) => {
      const handle = el.querySelector(".handle");
      handle?.addEventListener("dragstart", (ev) => {
        this._dragging = el.dataset.alert;
        ev.dataTransfer.effectAllowed = "move";
        ev.dataTransfer.setData("text/plain", el.dataset.alert);
        ev.dataTransfer.setDragImage(el, 20, 20);
        el.classList.add("dragging");
      });
      handle?.addEventListener("dragend", () => {
        if (this._dragging) {
          this._dragging = null;
          this._render();
        }
      });
      el.addEventListener("dragover", (ev) => {
        if (!this._dragging) return;
        ev.preventDefault();
        el.classList.add("dropto");
      });
      el.addEventListener("dragleave", () => el.classList.remove("dropto"));
      el.addEventListener("drop", (ev) => {
        ev.preventDefault();
        const from = this._dragging;
        this._dragging = null;
        const ids = this._data.alerts.map((a) => a.id).filter((id) => id !== from);
        const to = ids.indexOf(el.dataset.alert);
        if (!from || from === el.dataset.alert || to < 0) return this._render();
        const after = ev.offsetY > el.offsetHeight / 2;
        ids.splice(to + (after ? 1 : 0), 0, from);
        this._reorder(ids, from);
      });
    });
  }

  async _reorder(ids, focusId) {
    // Show the new order at once; the next snapshot confirms it (or the error puts it back).
    const before = this._data.alerts;
    this._data = { ...this._data, alerts: ids.map((id) => before.find((a) => a.id === id)) };
    this._render();
    const result = await this._call({ type: "glance_glow/reorder", order: ids });
    if (!result) {
      this._data = { ...this._data, alerts: before };
      this._render();
    }
    this.shadowRoot.querySelector(`.alert[data-alert="${CSS.escape(focusId)}"] .open`)?.focus();
  }

  _action(action) {
    switch (action) {
      case "reload":
        return location.reload();
      case "dismiss":
        this._notice = null;
        return this._render();
      case "back":
        this._open = null;
        return this._render();
      case "save-house":
        return this._saveHouse();
      case "new-alert":
        this._choosing = true;
        this._open = null;
        return this._render();
      case "close-chooser":
        this._choosing = false;
        return this._render();
      case "close-editor":
        this._editor = null;
        this._notice = null;
        return this._render();
      case "save-alert":
        return this._saveAlert();
      case "delete-alert":
        return this._deleteAlert();
      case "cancel-house":
        this._houseDraft = null;
        this._notice = null;
        return this._render();
    }
    return undefined;
  }
}

// ---- pure helpers (exported for tests/page) -------------------------------------------------

// "blocks[2].kinds[1].pattern" -> ["blocks", 2, "kinds", 1, "pattern"]
export function parsePath(path) {
  const out = [];
  for (const part of String(path || "").split(".")) {
    if (!part) continue;
    const m = /^([^[\]]*)((?:\[\d+\])*)$/.exec(part);
    if (!m) {
      out.push(part);
      continue;
    }
    if (m[1]) out.push(m[1]);
    for (const idx of m[2].matchAll(/\[(\d+)\]/g)) out.push(Number(idx[1]));
  }
  return out;
}

const lower = (s) => (s ? s.charAt(0).toLowerCase() + s.slice(1) : s);

// What a path below a field means to a person: kinds[1].pattern under a list of objects whose
// "pattern" is labelled "Title pattern" -> "row 2, title pattern".
function describeRest(item, rest) {
  const bits = [];
  let fields = item?.selector?.object?.fields || null;
  for (const part of rest) {
    if (typeof part === "number") bits.push(`row ${part + 1}`);
    else {
      const sub = fields?.[part];
      bits.push(lower(sub?.label || part));
      fields = sub?.selector?.object?.fields || null;
    }
  }
  return bits.join(", ");
}

// The error-path mapper. ha-form shows an error only under a top-level field name (or "base"),
// so every error with a deeper path is shortened onto its top-level field, with the rest said in
// words. ``list`` is the name of the block list in the paths ("blocks" or "house_blocks");
// ``schemaOf(i)`` gives block i's ha-form schema (for labels). Returns
//   rows:   {blockIndex: {field: message, base: message}}  (one ha-form error object per block)
//   fields: {path: message}                                 (paths outside the list: name, looks.needs_you…)
//   base:   [message]                                       (errors with no path)
export function mapErrors(errors, list, schemaOf = () => null) {
  const rows = {};
  const fields = {};
  const base = [];
  const add = (obj, key, msg) => {
    obj[key] = obj[key] ? `${obj[key]}; ${msg}` : msg;
  };
  for (const e of errors || []) {
    const parts = parsePath(e.path);
    if (!parts.length) {
      base.push(e.message);
      continue;
    }
    if (parts[0] === list && typeof parts[1] === "number") {
      const row = (rows[parts[1]] = rows[parts[1]] || {});
      const [field, ...rest] = parts.slice(2);
      if (field === undefined || typeof field === "number") {
        add(row, "base", e.message);
        continue;
      }
      const item = (schemaOf(parts[1]) || []).find((s) => s.name === field);
      if (!item) {
        add(row, "base", `${field}: ${e.message}`);
        continue;
      }
      add(row, field, rest.length ? `${describeRest(item, rest)}: ${e.message}` : e.message);
      continue;
    }
    add(fields, e.path, e.message);
  }
  return { rows, fields, base };
}

// {field: message} for ha-form from a flat error list, for one top-level field.
function fieldError(errors, name) {
  const found = (errors || []).filter((e) => e.path === name);
  return found.length ? { [name]: found.map((e) => e.message).join("; ") } : {};
}

// A block kind's ha-form schema as the page draws it. Looks (a look field, and looks inside lists
// of objects) get the effects the alert's outputs offer.
export function formSchema(schema, effects = []) {
  const patch = (selector) => {
    const obj = selector?.object;
    if (!obj?.fields) return selector;
    const fields = {};
    for (const [name, f] of Object.entries(obj.fields)) {
      let sel = patch(f.selector);
      if (name === "effect" && sel?.select && obj.fields.color?.selector?.color_rgb) {
        const options = ["none", ...effects.filter((e) => e !== "none")];
        sel = { select: { ...sel.select, options: options.map((o) => ({ value: o, label: o === "none" ? "None" : o })) } };
      }
      fields[name] = { ...f, selector: sel };
    }
    return { object: { ...obj, fields } };
  };
  return (schema || []).map((item) => ({ ...item, selector: patch(item.selector) }));
}

// What a look does when its state starts. Default is each light's own setting (House, Lights).
export const ATTENTION_OPTIONS = [
  { value: "default", label: "Default" },
  { value: "none", label: "None" },
  { value: "flash", label: "Flash" },
  { value: "brighten", label: "Brighten" },
];

// A stored look's attention (looks from before 0.2 have only the flash flag).
export function attentionOf(look) {
  if (look && ATTENTION_OPTIONS.some((o) => o.value === look.attention)) return look.attention;
  return look?.flash ? "flash" : "none";
}

// The look editor's fields: colour, brightness, an effect (those the alert's outputs offer; any
// other can be typed) and the attention when its state starts.
export function lookSchema(effects = []) {
  const options = ["none", ...effects.filter((e) => e && e !== "none")];
  return [
    { name: "color", label: "Colour", required: true, selector: { color_rgb: {} } },
    { name: "brightness", label: "Brightness", selector: { number: { min: 1, max: 100, step: 1, mode: "slider", unit_of_measurement: "%" } } },
    { name: "effect", label: "Effect", selector: { select: { mode: "dropdown", custom_value: true, options: options.map((o) => ({ value: o, label: o === "none" ? "None" : o })) } } },
    { name: "attention", label: "Attention when it starts", required: true, selector: { select: { mode: "dropdown", options: ATTENTION_OPTIONS } } },
  ];
}

// ---- the house's lights ----

export const LIGHT_DEFAULTS = { resting_level: 100, attention: "none", brighten_seconds: 3, brighten_level: 100 };

// A light's settings form. The brighten fields show only for brighten.
export function lightSchema(attention = "none") {
  const schema = [
    { name: "resting_level", label: "Resting level", description: "Scales every look's brightness on this light.", selector: { number: { min: 1, max: 100, step: 1, mode: "slider", unit_of_measurement: "%" } } },
    { name: "attention", label: "Attention", required: true, description: "What a look's Default does when its state starts.", selector: { select: { mode: "dropdown", options: ATTENTION_OPTIONS.filter((o) => o.value !== "default") } } },
  ];
  if (attention === "brighten") {
    schema.push(
      { name: "brighten_seconds", label: "Brighten for", selector: { number: { min: 1, max: 30, step: 1, mode: "box", unit_of_measurement: "s" } } },
      { name: "brighten_level", label: "Brighten to", selector: { number: { min: 1, max: 100, step: 1, mode: "slider", unit_of_measurement: "%" } } }
    );
  }
  return schema;
}

// A light's settings from its form, as stored (missing values: the defaults).
export function fromLightForm(v) {
  const out = { ...LIGHT_DEFAULTS };
  for (const key of ["resting_level", "brighten_seconds", "brighten_level"]) {
    if (v[key] !== undefined && v[key] !== null && v[key] !== "") out[key] = Number(v[key]);
  }
  if (["none", "flash", "brighten"].includes(v.attention)) out.attention = v.attention;
  return out;
}

// The Lights list: every light an alert's Light block uses (in house order), then the entries no
// alert uses (by entity id). ``used`` marks which.
export function houseLights(targets = [], lights = {}) {
  const rows = targets.map((id) => ({ entity_id: id, used: true }));
  const orphans = Object.keys(lights).filter((id) => !targets.includes(id)).sort();
  return [...rows, ...orphans.map((id) => ({ entity_id: id, used: false }))];
}

// A save's errors for one light: "lights[light.x].resting_level" -> {fields: {resting_level}, base}.
export function lightErrors(errors = [], id) {
  const prefix = `lights[${id}]`;
  const fields = {};
  const base = [];
  for (const e of errors) {
    if (e.path === prefix) base.push(e.message);
    else if (e.path.startsWith(`${prefix}.`)) fields[e.path.slice(prefix.length + 1)] = e.message;
  }
  return { fields, base: base.join("; ") };
}

// What a look's Default does on the alert's lights, as one line for the look editor.
export function defaultsLine(lights = {}, nameOf = (id) => id) {
  const entries = Object.entries(lights || {});
  if (!entries.length) return "";
  const parts = entries.map(([id, s]) => `${esc(nameOf(id))}: ${esc(ATTENTION_LABEL[s.attention] || s.attention)}`);
  return `<p class="meta">Default here: ${parts.join(", ")}.</p>`;
}

// A look from the look editor's form, as stored ("none" is no effect). ``flash`` is kept for
// versions before 0.2 (true only for the flash attention).
export function fromLookForm(v) {
  const attention = attentionOf(v);
  return {
    color: (v.color || [255, 255, 255]).map(Number),
    brightness: v.brightness ?? 100,
    effect: !v.effect || v.effect === "none" ? null : v.effect,
    attention,
    flash: attention === "flash",
  };
}

// The blocks grouped by their first stage, for display only: the stored order is never changed
// by grouping (the first reaction that handles a press wins). Kinds this version doesn't know
// go under "unknown". Each item keeps its index in the stored list.
export function groupBlocks(blocks, kindOf) {
  const groups = {};
  (blocks || []).forEach((block, index) => {
    const stage = kindOf(block.kind)?.stages?.[0] || "unknown";
    (groups[stage] = groups[stage] || []).push({ block, index });
  });
  return groups;
}

// Move block ``index`` up (-1) or down (1) past the next block of the same group; every other
// block keeps its place. Returns a new list.
export function moveInStage(blocks, index, dir, kindOf) {
  const stageOf = (b) => kindOf(b.kind)?.stages?.[0] || "unknown";
  const stage = stageOf(blocks[index]);
  return moveAmong(blocks, index, dir, (b) => stageOf(b) === stage);
}

// Move block ``index`` past the next block (up -1, down 1) for which ``same`` holds.
export function moveAmong(blocks, index, dir, same) {
  let j = index + dir;
  while (j >= 0 && j < blocks.length && !same(blocks[j])) j += dir;
  if (j < 0 || j >= blocks.length) return blocks.slice();
  const out = blocks.slice();
  [out[index], out[j]] = [out[j], out[index]];
  return out;
}

// A field that holds a list (a multiple select or entity, conditions, actions, a list of
// objects) and was cleared is sent as [] rather than left out: a missing key would bring the
// field's default back. A key that wasn't there before stays out (the default applies).
export function keepEmptyLists(schema, value, previous = {}) {
  const out = { ...value };
  for (const item of schema || []) {
    const sel = item.selector || {};
    const isList = sel.condition !== undefined || sel.action !== undefined || sel.select?.multiple || sel.entity?.multiple || sel.object?.multiple;
    const cleared = out[item.name] === undefined || out[item.name] === null;
    if (isList && cleared && previous && item.name in previous) out[item.name] = [];
  }
  return out;
}

// Selectors this page draws with ha-form (core/schema.py DRAWABLE_SELECTORS; a test checks).
export const DRAWABLE = ["entity", "state", "text", "number", "boolean", "select", "time", "duration", "color_rgb", "action", "condition", "object"];

// Settings for a new block: each field's default.
export function defaultSettings(schema) {
  const out = {};
  for (const item of schema || []) {
    if (item.default !== undefined) out[item.name] = JSON.parse(JSON.stringify(item.default));
  }
  return out;
}

export { GlanceGlowPanel, PANEL_VERSION, STATES };

const STYLES = `
  :host { display:block; background: var(--primary-background-color); min-height:100vh; color: var(--primary-text-color); font-family: var(--ha-font-family-body, Roboto, sans-serif); }
  .toolbar { display:flex; align-items:center; gap:12px; height:56px; padding:0 8px; background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff); }
  .toolbar .title { font-size:20px; flex:1; }
  .tabs { display:flex; gap:4px; padding:8px 16px 0; border-bottom:1px solid var(--divider-color); background: var(--card-background-color); }
  .tab { font:inherit; font-size:14px; background:none; border:none; border-bottom:2px solid transparent; padding:8px 12px; cursor:pointer; color: var(--secondary-text-color); }
  .tab.on { color: var(--primary-color); border-bottom-color: var(--primary-color); }
  .content { padding:16px; max-width:900px; margin:0 auto; }
  h2 { font-size:16px; font-weight:500; margin:20px 0 8px; }
  .card { background: var(--card-background-color); border-radius: var(--ha-card-border-radius, 12px); box-shadow: var(--ha-card-box-shadow, none); border:1px solid var(--divider-color); padding:16px; margin-bottom:12px; }
  .card.warn { border-color: var(--error-color, #db4437); }
  .card.notice { border-color: var(--primary-color); display:flex; align-items:center; gap:8px; justify-content:space-between; }
  .card.empty { color: var(--secondary-text-color); line-height:1.5; }
  .meta { color: var(--secondary-text-color); font-size:13px; margin-top:2px; display:block; }
  .meta.reason { font-style:italic; }
  .muted { color: var(--secondary-text-color); }
  .bad { color: var(--error-color, #db4437); font-size:13px; }
  .explain { color: var(--secondary-text-color); font-size:13px; line-height:1.45; }
  .grow { flex:1; min-width:0; display:block; }
  .btn { font:inherit; font-size:14px; display:inline-flex; align-items:center; gap:6px; border-radius:18px; padding:6px 14px; min-height:36px; cursor:pointer; border:1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); }
  .btn.primary { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }
  .btn.text { border:none; background:none; color: var(--primary-color); padding-left:0; }
  .btn.small { min-height:28px; padding:2px 10px; font-size:13px; }
  .btn:disabled { opacity:.5; cursor:default; }
  .btn ha-icon { --mdc-icon-size:18px; }
  .iconbtn { display:inline-flex; align-items:center; justify-content:center; width:36px; height:36px; padding:0; border:none; border-radius:50%; background:none; color: var(--secondary-text-color); cursor:pointer; flex:none; }
  .iconbtn:hover:not(:disabled), .iconbtn:focus-visible { background: color-mix(in srgb, var(--primary-color) 15%, transparent); color: var(--primary-color); outline:none; }
  .iconbtn:disabled { opacity:.3; cursor:default; }
  .iconbtn ha-icon { --mdc-icon-size:20px; }
  .pill { font-size:12px; border-radius:12px; padding:3px 9px; border:1px solid var(--divider-color); background: var(--secondary-background-color); white-space:nowrap; flex:none; }
  .pill.mode-live { background: color-mix(in srgb, var(--success-color, #43a047) 20%, var(--card-background-color)); border-color: var(--success-color, #43a047); }
  .pill.mode-log_only { background: color-mix(in srgb, var(--info-color, #039be5) 18%, var(--card-background-color)); border-color: var(--info-color, #039be5); }
  .pill.mode-off { opacity:.7; }

  /* the shelf */
  .shelf { display:grid; gap:10px; }
  .alert { display:flex; align-items:center; gap:8px; margin:0; padding:10px 8px 10px 10px; }
  .alert.dragging { opacity:.5; }
  .alert.dropto { outline:2px dashed var(--primary-color); outline-offset:2px; }
  .alert .open { display:flex; align-items:center; gap:14px; flex:1; min-width:0; text-align:left; font:inherit; color:inherit; background:none; border:none; padding:4px; cursor:pointer; border-radius:8px; }
  .alert .open:focus-visible { outline:2px solid var(--primary-color); }
  .alert .name { display:block; font-size:16px; font-weight:500; }
  .alert .state { display:block; font-size:14px; margin-top:2px; }
  .handle { cursor:grab; color: var(--secondary-text-color); display:flex; }
  .moves { display:flex; flex-direction:column; }
  .moves .iconbtn { height:28px; }

  /* a lamp: the alert's colour as its light shows it */
  .lamp { flex:none; width:28px; height:28px; border-radius:50%; background: var(--c1); opacity: var(--glow, 1); box-shadow: 0 0 10px 2px var(--c1); display:inline-block; }
  .lamp.big { width:44px; height:44px; }
  .lamp.dark { background: transparent; box-shadow:none; border:2px solid var(--divider-color); opacity:1; }
  .lamp.hidden { background: transparent; box-shadow:none; border:3px solid var(--c1); opacity:.6; }
  .lamp.alternate { animation: gg-alternate var(--period, 6s) steps(1) infinite; }
  .lamp.pulse { animation: gg-pulse 2s ease-in-out infinite; }
  .lamp.pulse.alternate { animation: gg-pulse 2s ease-in-out infinite, gg-alternate var(--period, 6s) steps(1) infinite; }
  @keyframes gg-pulse { 0%, 100% { box-shadow: 0 0 4px 1px var(--c1); transform: scale(.92); } 50% { box-shadow: 0 0 16px 6px var(--c1); transform: scale(1); } }
  @keyframes gg-alternate { 0% { background: var(--c1); } 50% { background: var(--c2); } }
  @media (prefers-reduced-motion: reduce) { .lamp.pulse, .lamp.alternate, .lamp.pulse.alternate { animation:none; } }

  /* one alert */
  .back { margin-bottom:8px; }
  .detailhead { display:flex; align-items:center; gap:16px; margin-bottom:12px; }
  .name.big { font-size:22px; font-weight:500; }
  .row { display:flex; align-items:center; gap:10px; flex-wrap:wrap; margin-top:10px; }
  .row .label { color: var(--secondary-text-color); font-size:13px; min-width:3.5em; }
  .segmented { display:inline-flex; border:1px solid var(--divider-color); border-radius:18px; overflow:hidden; }
  .seg { font:inherit; font-size:14px; border:none; background:none; padding:6px 14px; min-height:36px; cursor:pointer; color: var(--primary-text-color); }
  .seg + .seg { border-left:1px solid var(--divider-color); }
  .seg.on { background: color-mix(in srgb, var(--primary-color) 18%, transparent); color: var(--primary-color); font-weight:500; }
  .problems { display:flex; gap:8px; margin-top:12px; color: var(--warning-color, #e08a00); font-size:13px; }
  .problems ha-icon { --mdc-icon-size:18px; flex:none; }
  .history .logrow { padding:6px 0; border-top:1px solid var(--divider-color); font-size:14px; }
  .history .logrow:first-child { border-top:none; }
  .history .when { color: var(--secondary-text-color); font-variant-numeric: tabular-nums; margin-right:6px; }

  /* blocks */
  .block, .card.light { padding:12px 16px; }
  .block.unknown { opacity:.6; border-style:dashed; }
  .blockhead { display:flex; align-items:flex-start; gap:8px; margin-bottom:4px; }
  .blocktitle { font-weight:500; }
  .addrow { display:flex; flex-wrap:wrap; gap:8px; margin:8px 0; }
  .looks { display:grid; gap:10px; grid-template-columns: repeat(auto-fill, minmax(320px, 1fr)); }
  .look { margin:0; padding:12px 16px; }
  .lookhead { display:flex; align-items:center; gap:12px; margin-bottom:6px; }
  .tag { font-size:11px; font-weight:400; color: var(--secondary-text-color); border:1px solid var(--divider-color); border-radius:8px; padding:0 6px; margin-left:4px; }
  .btn.danger { color: var(--error-color, #db4437); border-color: var(--error-color, #db4437); }
  .stage { margin-top:8px; }
  .pressorder ol { margin:8px 0 0; padding-left:20px; }
  .pressorder li { display:flex; align-items:center; gap:4px; }
  .meta.inline { display:inline; }
  .stage h3 { font-size:14px; font-weight:500; margin:16px 0 2px; }
  .stage > .meta { margin-bottom:8px; }
  .points { display:grid; gap:10px; grid-template-columns: repeat(auto-fill, minmax(240px, 1fr)); }
  .point { display:flex; flex-direction:column; gap:6px; text-align:left; font:inherit; color:inherit; cursor:pointer; margin:0; }
  .point:hover, .point:focus-visible { border-color: var(--primary-color); outline:none; }
  .chips { display:flex; flex-wrap:wrap; gap:4px; margin-top:4px; }
  .chip { font-size:11px; border-radius:10px; padding:1px 8px; background: var(--secondary-background-color); color: var(--secondary-text-color); }
  .savebar { position:sticky; bottom:0; display:flex; gap:8px; padding:12px 0; background: var(--primary-background-color); border-top:1px solid var(--divider-color); margin-top:16px; }

  @media (max-width: 600px) {
    .content { padding:12px 8px; }
    .alert { padding:8px 4px 8px 6px; gap:4px; }
    .alert .open { gap:10px; }
  }
`;

if (globalThis.customElements && !customElements.get("glance-glow-panel")) {
  customElements.define("glance-glow-panel", GlanceGlowPanel);
}
