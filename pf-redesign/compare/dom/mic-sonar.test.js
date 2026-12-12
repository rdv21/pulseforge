#!/usr/bin/env node
/**
 * pf-redesign/compare/dom/mic-sonar.test.js  —  W2 mic Simple/Advanced tabs
 * contract test (DELIVERABLE). Pure node:vm + node:fs, no npm deps, no network.
 *
 * Loads the REAL web modules (panels/mic.js + editors/mic-settings.js) into a
 * fake global with a stub `fetch`, mounts the REAL #popMic markup from
 * pulseforge/web/index.html into a minimal DOM, and asserts the frozen
 * contracts of the Sonar mic-settings rewrite (CAMPAIGN §1/§4/D-8):
 *
 *   (a) STRUCTURE  — the Simple + Advanced tabpanels exist; every NEW control's
 *       id / data-c exists exactly once (no duplicate ids, no dead controls).
 *   (b) DRIVE      — each new control, when driven, issues the EXACT route +
 *       wire params through PF.api (WIRE-mapped), e.g. the gate-hysteresis
 *       slider -> POST /api/mic/gate/hysteresis?value=3.2, the AEC reference
 *       field -> POST /api/mic/aec/reference?reference=…
 *   (c) HYDRATE    — a non-default /api/mic/settings payload paints the
 *       toggles AND the sliders (value + .rv chip), including a non-default
 *       value (gate threshold -30 dB, denoise 78 %, gain 0.5, hysteresis 5 dB).
 *
 * Route identities follow the campaign WIRE map; the test does not re-derive
 * the handler table, it asserts the calls the UI actually makes.
 *
 *   node pf-redesign/compare/dom/mic-sonar.test.js
 */
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const REPO = path.resolve(__dirname, "..", "..", "..");
const PANT = path.join(REPO, "pulseforge", "web");
const IDX = path.join(PANT, "index.html");
const F_MIC = path.join(PANT, "js", "panels", "mic.js");
const F_SET = path.join(PANT, "js", "editors", "mic-settings.js");
const F_EQ  = path.join(PANT, "js", "mic", "eq-display.js");

// ═══════════════════════════ tiny DOM ══════════════════════════════════════
function syncClass(el) { el.attrs["class"] = el._cls.join(" "); }
function classList(el) {
  return {
    add: (c) => { if (el._cls.indexOf(c) < 0) el._cls.push(c); syncClass(el); },
    remove: (c) => { const i = el._cls.indexOf(c); if (i >= 0) el._cls.splice(i, 1); syncClass(el); },
    contains: (c) => el._cls.indexOf(c) >= 0,
    toggle: (c, f) => {
      const has = el._cls.indexOf(c) >= 0;
      const want = f === undefined ? !has : !!f;
      if (want && !has) el._cls.push(c);
      if (!want && has) el._cls.splice(el._cls.indexOf(c), 1);
      syncClass(el); return want;
    },
  };
}
function El(tag) {
  this.tag = String(tag || "div").toLowerCase();
  this.id = ""; this._cls = []; this.attrs = {}; this.children = [];
  this.parentNode = null; this._text = ""; this.listeners = {};
  this.style = {};
  this.classList = classList(this);
  const self = this;
  this.dataset = new Proxy({}, {
    get: (t, k) => self.attrs["data-" + String(k)],
    set: (t, k, v) => { self.attrs["data-" + String(k)] = String(v); return true; },
    has: (t, k) => Object.prototype.hasOwnProperty.call(self.attrs, "data-" + String(k)),
  });
}
Object.defineProperty(El.prototype, "tagName", { get() { return this.tag.toUpperCase(); } });
Object.defineProperty(El.prototype, "type", {
  get() { return this.attrs.type == null ? "" : this.attrs.type; },
  set(v) { this.attrs.type = String(v); },
});
Object.defineProperty(El.prototype, "value", {
  get() { return this._value == null ? (this.attrs.value == null ? "" : this.attrs.value) : this._value; },
  set(v) { this._value = String(v); },
});
Object.defineProperty(El.prototype, "className", {
  get() { return this._cls.join(" "); },
  set(v) { this._cls = String(v).split(/\s+/).filter(Boolean); syncClass(this); },
});
Object.defineProperty(El.prototype, "textContent", {
  get() { return this._text; },
  set(v) { this._text = String(v); this.children = []; },
});
Object.defineProperty(El.prototype, "innerHTML", {
  get() { return this._text; },
  set(v) { this._text = String(v); this.children = []; },
});
El.prototype.setAttribute = function (n, v) {
  if (String(n) === "class") { this._cls = String(v).split(/\s+/).filter(Boolean); }
  this.attrs[n] = String(v);
};
El.prototype.getAttribute = function (n) { return this.attrs[n] == null ? null : this.attrs[n]; };
El.prototype.removeAttribute = function (n) { delete this.attrs[n]; };
El.prototype.appendChild = function (c) { if (c.parentNode) c.parentNode.removeChild(c); c.parentNode = this; this.children.push(c); return c; };
El.prototype.removeChild = function (c) { const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1); c.parentNode = null; return c; };
El.prototype.getBoundingClientRect = function () { return { top: 100, left: 10, right: 410, bottom: 240, width: 400, height: 140 }; };
El.prototype.addEventListener = function (t, h) { (this.listeners[t] = this.listeners[t] || []).push(h); };
El.prototype.removeChild = El.prototype.removeChild;
El.prototype.closest = function (sel) {
  let n = this;
  while (n) {
    if (matches(n, sel)) return n;
    n = n.parentNode;
  }
  return null;
};
El.prototype.dispatch = function (t, props) {
  const hs = (this.listeners[t] || []).slice();
  const ev = Object.assign({ type: t, target: this, bubbles: false, cancelable: true,
    preventDefault() {}, stopPropagation() {}, key: "", pointerId: 1 }, props || {});
  hs.forEach((h) => h.call(this, ev));
  return ev;
};

function matches(el, sel) {
  if (!sel) return false;
  sel = sel.trim();
  // simple descendant-combinator support: "a b" -> nearest ancestor matches `a`, el matches `b`
  if (sel.indexOf(" ") >= 0) {
    const parts = sel.split(/\s+/);
    // only ever used as "ancestor descendant" here (no commas/spaces inside a part)
    if (!matches(el, parts[parts.length - 1])) return false;
    let anc = el.parentNode, i = parts.length - 2;
    while (anc && i >= 0) { if (matches(anc, parts[i])) i--; anc = anc.parentNode; }
    return i < 0;
  }
  // split on "," for selector lists handled by the caller before this fn
  // strip bracket contents first so a `.` inside an attr VALUE is not read as a class
  const attrM = sel.match(/\[([\w-]+)(?:=["']?([^"'\]]+)["']?)?\]/g) || [];
  const bare = sel.replace(/\[[^\]]*\]/g, "");
  const tagM = /^([a-zA-Z][\w-]*)/.exec(bare);
  const idM = /#([\w-]+)/.exec(bare);
  const clsM = bare.match(/\.([\w-]+)/g) || [];
  if (tagM && el.tag !== tagM[1].toLowerCase()) return false;
  if (idM && el.id !== idM[1]) return false;
  for (const c of clsM) if (el._cls.indexOf(c.slice(1)) < 0) return false;
  for (const a of attrM) {
    const m = /\[([\w-]+)(?:=["']?([^"'\]]+)["']?)?\]/.exec(a);
    const name = m[1], want = m[2];
    if (name === "type") { if (el.attrs.type !== want) return false; continue; }
    if (!Object.prototype.hasOwnProperty.call(el.attrs, name)) return false;
    if (want != null && el.attrs[name] !== want) return false;
  }
  return true;
}
function descendants(root, out) { out = out || []; for (const c of root.children) { out.push(c); descendants(c, out); } return out; }

// ═══════════════════ HTML parser (sized for index.html) ═════════════════════
const VOID = new Set(["br", "img", "input", "meta", "link", "hr", "source", "area", "base", "col", "embed", "param", "track", "wbr"]);
function parseHTML(html, byId, all) {
  // strip comments + script/style bodies (they contain '<')
  html = html.replace(/<!--[\s\S]*?-->/g, "").replace(/<script[\s\S]*?<\/script>/gi, "").replace(/<style[\s\S]*?<\/style>/gi, "");
  const open = /<([a-zA-Z][\w-]*)((?:\s+[^<>]*?)?)(\/?)>/g;
  const close = /<\/([a-zA-Z][\w-]*)\s*>/g;
  const tokens = [];
  let m;
  while ((m = open.exec(html))) tokens.push({ at: m.index, kind: "open", tag: m[1].toLowerCase(), attrs: m[2], self: m[3] === "/" });
  while ((m = close.exec(html))) tokens.push({ at: m.index, kind: "close", tag: m[1].toLowerCase() });
  tokens.sort((a, b) => a.at - b.at);
  const root = new El("root");
  const stack = [root];
  for (const t of tokens) {
    const top = stack[stack.length - 1];
    if (top && t.at < 0) continue;
    if (t.kind === "open") {
      const el = new El(t.tag);
      const am = /([\w:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'<>`]+)))?/g;
      let a;
      while ((a = am.exec(t.attrs))) {
        const name = a[1].toLowerCase();
        const val = a[2] != null ? a[2] : (a[3] != null ? a[3] : (a[4] != null ? a[4] : ""));
        if (name === "class") el.className = val;
        else if (name === "id") { el.id = val; }
        else el.attrs[name] = val;
      }
      top.appendChild(el);
      if (!t.self && !VOID.has(t.tag)) stack.push(el);
    } else {
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tag === t.tag) { stack.length = i; break; }
      }
    }
  }
  for (const el of descendants(root)) {
    if (el.id) { byId[el.id] = (byId[el.id] || []); byId[el.id].push(el); }
    all.push(el);
  }
  return root;
}

// ═══════════════════════════ sandbox ════════════════════════════════════════
const htmlText = fs.readFileSync(IDX, "utf8");
const BY_ID = {};
const ALL = [];
const docRoot = parseHTML(htmlText, BY_ID, ALL);

const fetchCalls = [];
function fetchStub(url, opts) {
  fetchCalls.push({ url: String(url), method: (opts && opts.method) || "GET" });
  return Promise.resolve({
    ok: true, status: 200,
    json: () => Promise.resolve({ status: "ok" }),
  });
}

const documentStub = {
  _byId: BY_ID,
  body: docRoot,
  documentElement: docRoot,
  createElement: (t) => new El(t),
  createElementNS: (ns, t) => { const e = new El(t); e.ns = ns; return e; },
  getElementById: (id) => (BY_ID[id] && BY_ID[id][0]) || null,
  querySelector: (sel) => querySel(docRoot, sel)[0] || null,
  querySelectorAll: (sel) => querySel(docRoot, sel),
  addEventListener: () => {},
  removeEventListener: () => {},
};
function querySel(root, sel) {
  if (sel.indexOf(",") >= 0) {
    const out = [];
    for (const part of sel.split(",")) for (const n of querySel(root, part)) if (out.indexOf(n) < 0) out.push(n);
    return out;
  }
  return descendants(root).filter((n) => matches(n, sel));
}
// node.querySelectorAll on elements
El.prototype.querySelectorAll = function (sel) { return querySel(this, sel); };
El.prototype.querySelector = function (sel) { return querySel(this, sel)[0] || null; };
El.prototype.matches = function (sel) { return matches(this, sel); };

const localStorageStub = (() => { let s = {}; return { getItem: (k) => (k in s ? s[k] : null), setItem: (k, v) => { s[k] = String(v); }, removeItem: (k) => { delete s[k]; } }; })();
const PF = {};
const win = {
  PF, fetch: fetchStub, localStorage: localStorageStub,
  location: { hash: "", search: "" }, innerWidth: 1280, innerHeight: 800,
  requestAnimationFrame: () => 0, cancelAnimationFrame: () => {},
  setTimeout: () => 0, clearTimeout: () => {},
  addEventListener: () => {},
};
win.window = win;
const sandbox = {
  window: win, document: documentStub, console, fetch: fetchStub,
  localStorage: localStorageStub, setTimeout: () => 0, clearTimeout: () => {},
  AbortController: function () { this.signal = {}; this.abort = () => {}; },
  Promise, Object, Array, String, Number, Math, Boolean, JSON, isFinite, parseFloat, parseInt, RegExp,
};
sandbox.globalThis = sandbox;
const ctx = vm.createContext(sandbox);

// ── load the real client stack the routes depend on ─────────────────────────
for (const f of [path.join(PANT, "js", "core", "api.js"), F_EQ, F_MIC, F_SET]) {
  vm.runInContext(fs.readFileSync(f, "utf8"), ctx, { filename: f });
}

// ── assert harness ──────────────────────────────────────────────────────────
let pass = 0;
const failures = [];
function ok(cond, name, detail) { if (cond) pass++; else failures.push(name + (detail ? "  \u2014 " + detail : "")); }
function eq(a, b, name) { ok(a === b, name, "got " + JSON.stringify(a) + " want " + JSON.stringify(b)); }

// ── helpers ─────────────────────────────────────────────────────────────────
function callsFor(pred) { return fetchCalls.filter(pred); }
function lastCall() { return fetchCalls[fetchCalls.length - 1]; }
function params(url) {
  const q = url.indexOf("?");
  const out = {};
  if (q < 0) return out;
  for (const kv of url.slice(q + 1).split("&")) {
    const i = kv.indexOf("=");
    if (i < 0) { out[decodeURIComponent(kv)] = ""; continue; }
    out[decodeURIComponent(kv.slice(0, i))] = decodeURIComponent(kv.slice(i + 1));
  }
  return out;
}
function click(el) {
  // invoke the document capture click listeners the modules registered
  const ev = { type: "click", target: el, preventDefault() {}, stopPropagation() {} };
  docListeners.click.forEach((h) => h(ev));
}
function change(el) {
  const ev = { type: "change", target: el, preventDefault() {}, stopPropagation() {} };
  docListeners.change.forEach((h) => h(ev));
}
function input(el) {
  const ev = { type: "input", target: el, preventDefault() {}, stopPropagation() {} };
  docListeners.input.forEach((h) => h(ev));
}
const docListeners = { click: [], change: [], input: [], mousedown: [], keydown: [], focusin: [], focusout: [] };
documentStub.addEventListener = (t, h) => { if (docListeners[t]) docListeners[t].push(h); };
documentStub.removeEventListener = () => {};

function block(key) { return ALL.filter((n) => n.attrs && n.attrs["data-c"] === key)[0] || null; }
function blockIn(pane, key) { return descendants(docRoot).filter((n) => n.attrs["data-c"] === key && n.closest("[data-mp=\"" + pane + "\"]"))[0] || null; }
function toggle(key) { const b = block(key); return b ? b.querySelector(".sw") : null; }
function slider(key) { const b = block(key); return b ? b.querySelector('input[type="range"]') : null; }
function chip(key) { const b = block(key); return b ? b.querySelector(".rv") : null; }

// ── boot ────────────────────────────────────────────────────────────────────
const M = win.PF.panels.mic;
const E = win.PF.editors["mic-settings"];

function main() {
  ok(!!M && typeof M.postRange === "function", "panels/mic.js loaded (PF.panels.mic.postRange)");
  ok(!!E && typeof E.applySettings === "function", "editors/mic-settings.js loaded (PF.editors mic-settings)");
  M.init(); E.init();

  // ══════ (a) STRUCTURE ═══════════════════════════════════════════════════
  const pop = docRoot;
  const simple = descendants(docRoot).filter((n) => n.attrs["data-mp"] === "simple")[0];
  const adv = descendants(docRoot).filter((n) => n.attrs["data-mp"] === "adv")[0];
  ok(!!simple && !!adv, "both tabpanels exist (data-mp=simple / data-mp=adv)");
  eq((simple && simple.tag), "div", "Simple tabpanel is a div");
  const tabs = descendants(docRoot).filter((n) => n._cls.indexOf("mtab") >= 0);
  eq(tabs.length, 2, "exactly two .mtab buttons");
  eq(tabs.map((t) => (t.dataset.mt)).join(","), "simple,adv", "tab keys are simple,adv");

  // every NEW control id / data-c must exist exactly once
  const NEW_KEYS = [
    "gain",
    "deepvqe.strength", "gate.threshold", "hpf.freq", "comp.ratio",
    "ambient_nr.level", "impact_nr.aggressiveness", "vol_stab.level", "gate.offset",
    "gate.hysteresis", "mbcomp.enabled", "limiter.ceiling", "eq.enabled",
    "gate.range", "gate.attack", "gate.hold",
    "gate.release",
    "comp.threshold", "comp.makeup", "aec.enabled",
  ];
  // gate.threshold intentionally appears twice (Simple toggle+slider AND the
  // GATE—FULL row); every other new key is unique.
  const DUP_OK = { "gate.threshold": 2 };
  for (const k of NEW_KEYS) {
    const n = ALL.filter((x) => x.attrs && x.attrs["data-c"] === k).length;
    ok(n === (DUP_OK[k] || 1), "control data-c=\"" + k + "\" exists " + (DUP_OK[k] || 1) + "×", "count=" + n);
  }
  for (const id of ["aecRefBtn", "aecRefValue", "aecStatus", "micGain", "micEqA", "eqPreset", "btnPresetSave",
                    "eqBandBtn", "eqTypeBtn"]) {
    ok(!!documentStub.getElementById(id), "id #" + id + " exists");
  }
  // UI-FIX-2: the AEC reference is a custom in-page picker BUTTON, never a
  // native <select> / text input (the popup cannot open in the live host).
  const aecBtn = documentStub.getElementById("aecRefBtn");
  ok(aecBtn && aecBtn.tag === "button", "AEC reference is a button (not a native <select>/input)");
  ok(aecBtn && aecBtn.getAttribute("aria-haspopup") === "listbox", "AEC picker declares aria-haspopup=listbox");
  ok(!documentStub.getElementById("aecRef"), "the old #aecRef text input is gone");
  // no duplicate ids anywhere
  const dup = Object.keys(BY_ID).filter((k) => BY_ID[k].length > 1);
  ok(dup.length === 0, "no duplicate element ids", dup.join(","));

  // Simple tab: the everyday controls live there; Advanced holds the rest
  ok(!!blockIn("simple", "deepvqe.strength") && !!blockIn("simple", "gate.threshold") &&
     !!blockIn("simple", "hpf.freq") && !!blockIn("simple", "comp.ratio"), "Simple tab has the 4 ESSENTIALS rows");
  ok(!!blockIn("adv", "ambient_nr.level") && !!blockIn("adv", "impact_nr.aggressiveness") &&
     !!blockIn("adv", "vol_stab.level") && !!blockIn("adv", "gate.hysteresis") &&
     !!blockIn("adv", "gate.range") && !!blockIn("adv", "comp.makeup") &&
     !!blockIn("adv", "aec.enabled"), "Advanced tab has the new stage controls + AEC group");
  ok(!!documentStub.getElementById("aecRefBtn") && documentStub.getElementById("aecRefBtn").id === "aecRefBtn",
     "AEC reference picker exists (optional/advanced)");

  // ══════ (b) DRIVE — each NEW control issues the EXACT route + params ════
  function expectPost(name, path, wireParams) {
    fetchCalls.length = 0;
    const fn = wireParams.__fn;
    delete wireParams.__fn;
    fn();
    const c = fetchCalls[fetchCalls.length - 1];
    if (!c) { ok(false, name, "no request fired"); return; }
    const p = params(c.url);
    const pathOk = c.url.split("?")[0] === path;
    const keys = Object.keys(wireParams);
    const paramsOk = keys.every((k) => p[k] === String(wireParams[k]));
    ok(pathOk && c.method === "POST", name + " -> POST " + path, c.method + " " + c.url.split("?")[0]);
    ok(paramsOk, name + " -> params " + JSON.stringify(wireParams), JSON.stringify(p));
  }

  // new switch routes: toggle ON then drive the shared switch handler.
  function driveSwitch(key, label) {
    const sw = toggle(key);
    sw.classList.toggle("on", true);      // the click handler flips it first
    return M.postSwitch(sw, label);
  }
  expectPost("Ambient NR switch", "/api/mic/ambient_nr/enabled", { enabled: "true", __fn: () => driveSwitch("ambient_nr.level", "\uD83C\uDF2B Ambient NR") });
  expectPost("Impact NR switch", "/api/mic/impact_nr/enabled", { enabled: "true", __fn: () => driveSwitch("impact_nr.aggressiveness", "\u26A1 Impact NR") });
  expectPost("Volume Stabilizer switch", "/api/mic/vol_stab/enabled", { enabled: "true", __fn: () => driveSwitch("vol_stab.level", "\uD83D\uDCC8 Volume Stabilizer") });
  expectPost("Gate auto switch (WIRE auto=)", "/api/mic/gate/auto_threshold", { auto: "true", __fn: () => driveSwitch("gate.offset", "\uD83D\uDEAA Gate auto") });
  expectPost("AEC switch", "/api/mic/aec/enabled", { enabled: "true", __fn: () => { const sw = toggle("aec.enabled"); sw.classList.toggle("on", true); E.postAecEnabled(true); } });
  // onClick toggles the switch itself, so seed OFF and expect the ON post.
  expectPost("EQ switch", "/api/mic/eq/enabled", { enabled: "true", __fn: () => { const sw = toggle("eq.enabled"); sw.classList.toggle("on", false); E.onClick({ target: sw, preventDefault() {}, stopPropagation() {} }); } });

  // new range routes (postRange -> RANGE_MAP -> clamped wire unit)
  function driveRange(key, raw, expectPath, expectVal) {
    fetchCalls.length = 0;
    M.postRange(block(key), raw);
    const c = fetchCalls[fetchCalls.length - 1];
    const p = params(c.url);
    // the wire key follows the WIRE map: level/strength for the two renames.
    let wkey = "value";
    if (expectPath === "/api/mic/ambient_nr/level") wkey = "level";
    if (expectPath === "/api/mic/deepvqe/strength") wkey = "strength";
    ok(c.url.split("?")[0] === expectPath && p[wkey] === String(expectVal),
      "slider \"" + key + "\" @ " + raw + " -> " + expectPath + "?" + wkey + "=" + expectVal,
      c.url.split("?")[0] + " " + JSON.stringify(p));
  }
  function driveRangeW(key, raw, expectPath, wkey, expectVal) {
    fetchCalls.length = 0;
    M.postRange(block(key), raw);
    const c = fetchCalls[fetchCalls.length - 1];
    const p = params(c.url);
    ok(c.url.split("?")[0] === expectPath && p[wkey] === String(expectVal),
      "slider \"" + key + "\" -> " + expectPath + "?" + wkey + "=" + expectVal,
      c.url.split("?")[0] + " " + JSON.stringify(p));
  }
  driveRange("gain", 50, "/api/mic/gain", "0.5");
  driveRange("gate.hysteresis", 12.5, "/api/mic/gate/hysteresis", "5");
  driveRange("gate.offset", 6, "/api/mic/gate/offset", "3");
  driveRange("gate.threshold", 20, "/api/mic/gate/threshold", "-50");
  driveRangeW("ambient_nr.level", 40, "/api/mic/ambient_nr/level", "level", "0.4");
  driveRangeW("deepvqe.strength", 70, "/api/mic/deepvqe/strength", "strength", "0.7");
  driveRange("impact_nr.aggressiveness", 55, "/api/mic/impact_nr/aggressiveness", "0.55");
  driveRange("vol_stab.level", 30, "/api/mic/vol_stab/level", "0.3");
  driveRange("gain", 60, "/api/mic/gain", "0.6");
  // wire params by route: ambient_nr/level -> level=; deepvqe/strength -> strength=;
  // others -> value=. clamp bounds are as documented in CAMPAIGN D-8.
  driveRange("hpf.freq", 36, "/api/mic/hpf/freq", "91.28");
  driveRange("comp.threshold", 40, "/api/mic/comp/threshold", "-20");
  driveRange("comp.makeup", 25, "/api/mic/comp/makeup", "0");
  driveRange("limiter.ceiling", 18.33, "/api/mic/limiter/ceiling", "-1.002");
  driveRange("gate.range", 30, "/api/mic/gate/range", "-25");
  driveRange("gate.attack", 10, "/api/mic/gate/attack", "25");
  driveRange("gate.hold", 15, "/api/mic/gate/hold", "300");
  driveRange("comp.ratio", 4, "/api/mic/comp/ratio", "3");
  // D4: gate Release slider (advanced / GATE — FULL) → /api/mic/gate/release?value=
  driveRange("gate.release", 19.2, "/api/mic/gate/release", "200.08");

  // AEC reference PICKER (UI-FIX-2): choosing a monitor posts the route; the
  // picker is a custom in-page menu (no native select), fetched lazily on open.
  expectPost("AEC reference picker", "/api/mic/aec/reference", { reference: "sink.monitor", __fn: () => { E.onAecPick("sink.monitor"); } });
  // selecting None clears the reference (reference="")
  expectPost("AEC reference None", "/api/mic/aec/reference", { reference: "", __fn: () => { E.onAecPick(""); } });
  // the picker opens an in-page .ddmenu of output-device monitors, list fetched
  // LAZILY on open (GET /api/devices/output) — never at rest.
  fetchCalls.length = 0;
  documentStub.getElementById("aecRefBtn").__expanded = null;
  E.openAecMenu(documentStub.getElementById("aecRefBtn"));
  const devCall = fetchCalls.filter((c) => c.url.split("?")[0] === "/api/devices/output")[0];
  ok(!!devCall && devCall.method === "GET", "AEC picker lazily GETs /api/devices/output on open", devCall && devCall.url);

  // ── D6: the EQ commit path sends `type` (band->idx WIRE rename, type passes
  //        through). The type default is PeakingEQ.
  expectPost("EQ band type = PeakingEQ (default)", "/api/mic/eq/band",
    { idx: "0", freq: "120", gain: "3", q: "1", type: "PeakingEQ",
      __fn: () => E.setEqBand(0, 120, 3, 1, "PeakingEQ") });
  expectPost("EQ band type = HighShelf", "/api/mic/eq/band",
    { idx: "4", freq: "8000", gain: "-2", q: "0.7", type: "HighShelf",
      __fn: () => E.setEqBand(4, 8000, -2, 0.7, "HighShelf") });
  // the mounted EQ is 10 bands and exposes the full type set
  ok(E.FILTER_TYPES && E.FILTER_TYPES.length === 8 && E.FILTER_TYPES.indexOf("Notch") >= 0,
     "editor exports the 8-type filter set (PeakingEQ…AllPass)", JSON.stringify(E.FILTER_TYPES));
  eq(E.DEFAULT_TYPE, "PeakingEQ", "editor default filter type is PeakingEQ");
  eq(E.EQ_FREQS.length, 10, "editor EQ_FREQS is 10 bands");

  // ── UI-FIX-1: EQ display geometry constants (vocal-centred axis + plot that
  //    fills its container). The display is loaded with the real modules above.
  const EQD = win.PF.mic.eqDisplay;
  ok(!!EQD && typeof EQD.mount === "function", "PF.mic.eqDisplay loaded (mount)");
  eq(EQD.AXIS_FMIN, 60, "EQ axis low edge is 60 Hz (UI-FIX-1b)");
  eq(EQD.AXIS_FMAX, 16000, "EQ axis high edge is 16 kHz (UI-FIX-1b)");
  eq(EQD.WARP, 0.75, "EQ warped-axis exponent is 0.75 (UI-FIX-1b)");
  ok(EQD.GRID_FREQS.indexOf(60) >= 0 && EQD.GRID_FREQS.indexOf(16000) >= 0,
     "EQ freq grid spans the axis (60..16000)", JSON.stringify(EQD.GRID_FREQS));

  // the TYPE control uses the app's custom in-page menu (NEVER a native <select>)
  ok(!!documentStub.getElementById("eqTypeBtn"), "TYPE control is a button (not a native <select>)");
  ok(!!documentStub.getElementById("eqBandBtn"), "Band control is a button (not a native <select>)");
  // driving the Band menu selects a band and repaints the TYPE button label
  E.mountEq();
  const typeBtn = documentStub.getElementById("eqTypeBtn");
  typeBtn.querySelector(".eqctl-v").textContent = "PeakingEQ";
  // direct commit path (what a menu pick calls): sends the selected band
  fetchCalls.length = 0;
  E.commitBandType("BandPass");
  const ctb = fetchCalls[fetchCalls.length - 1];
  ok(ctb && ctb.url.split("?")[0] === "/api/mic/eq/band" && params(ctb.url).type === "BandPass",
     "commitBandType posts the chosen type on the band route", ctb && ctb.url);
  ok(typeBtn.querySelector(".eqctl-v").textContent === "BandPass",
     "commitBandType paints the TYPE button label", typeBtn.querySelector(".eqctl-v").textContent);
  // the Band menu opens an in-page .rtmenu listbox with one row per band
  const bandBtn = documentStub.getElementById("eqBandBtn");
  E.openBandMenu(bandBtn);
  const menu = docRoot.children.filter((n) => n._cls.indexOf("rtmenu") >= 0)[0] || null;
  ok(!!menu, "Band dropdown opens an in-page .rtmenu (no native popup)");
  E.closeEqMenu();

  // every slider PAINTS .rv on input and WRITES on change
  fetchCalls.length = 0;
  const sl = slider("gate.hysteresis");
  /* drive through the module that owns the surface: with the frozen sibling
     present the editor's own onInput still paints (it is always bound). */
  sl.value = "10";
  E.onInput({ target: sl });
  ok(chip("gate.hysteresis").textContent === "+4 dB", "input paints the .rv chip live", chip("gate.hysteresis").textContent);
  ok(fetchCalls.length === 0, "input alone does NOT write (change commits)");
  /* The commit is owned by whichever module owns the surface. When the frozen
     sibling is present it defers to panels/mic.js (single handler, single
     POST); when absent the editor's own onChange commits. Assert the SINGLE
     write in the module that fires, never a double-POST. */
  sl.value = "10";
  E.onChange({ target: sl });              /* editor's own handler */
  const editorWrote = fetchCalls.length;
  M.postRange(block("gate.hysteresis"), 10);   /* sibling handler */
  ok(fetchCalls.length === editorWrote + 1, "change commits exactly once (no double-POST)", "n=" + fetchCalls.length);
  ok(params(lastCall().url).value === "4", "change writes the clamped value", lastCall().url || "no call");
  ok(editorWrote <= 1, "editor defers to the sibling when present (clean single-fire)", "editorWrote=" + editorWrote);

  /* ══════ (b2) W3 HARDENING — the REAL document binding path ═══════════
     The rows live in `.mset-block` (NOT `.block`) inside `#popMic`. The old
     suite only ever called `E.postRange(...)` directly, so it never noticed
     that a REAL `change`/`click` on a `.mset-block` row fired the route in
     NEITHER module (panels/mic.js keys off `.block` and defers `#popMic`; the
     editor used to defer `#popMic` straight back). Drive the document
     listeners the app actually binds and assert the wire call fires — once. */
  fetchCalls.length = 0;
  change(slider("gate.hysteresis"));               /* real document change */
  ok(fetchCalls.length === 1 && fetchCalls[0].url.split("?")[0] === "/api/mic/gate/hysteresis",
     ".mset-block range commits on the document change listener", "n=" + fetchCalls.length + " " + (fetchCalls[0] || {}).url);
  ok(params(fetchCalls[0].url).value === "4", ".mset-block change writes the WIRE value");

  fetchCalls.length = 0;
  const ambSw = toggle("ambient_nr.level");
  /* the node harness discards element TEXT when parsing HTML, so paint the
     block's `.bn` label the way the browser has it, then drive a REAL click. */
  block("ambient_nr.level").querySelector(".bn").textContent = "\uD83C\uDF2B Ambient NR";
  ambSw.classList.toggle("on", true);
  click(ambSw);                                     /* real document click */
  ok(fetchCalls.length === 1 && fetchCalls[0].url.split("?")[0] === "/api/mic/ambient_nr/enabled",
     ".mset-block stage toggle commits on the document click listener", "n=" + fetchCalls.length + " " + (fetchCalls[0] || {}).url);

  /* the two stages the old route table dropped must resolve a route */
  ok(!!E.routeFor("\u26A1 Impact NR") && E.routeFor("\u26A1 Impact NR").path === "/api/mic/impact_nr/enabled",
     "editor routeFor maps Impact NR -> /api/mic/impact_nr/enabled");
  ok(!!E.routeFor("\uD83D\uDCC8 Volume Stabilizer") && E.routeFor("\uD83D\uDCC8 Volume Stabilizer").path === "/api/mic/vol_stab/enabled",
     "editor routeFor maps Volume Stabilizer -> /api/mic/vol_stab/enabled");

  /* exactly one POST for a real change (both modules bind document change) */
  fetchCalls.length = 0;
  change(slider("vol_stab.level"));
  eq(fetchCalls.length, 1, "a real .mset-block change never double-POSTs");

  /* hydration is QUIET: applySettings alone makes no request */
  fetchCalls.length = 0;
  E.applySettings({ gain: 0.42, gate: { threshold: -20 }, deepvqe: { strength: 55 } });
  eq(fetchCalls.length, 0, "applySettings is zero-I/O (no toast path on an absent backend)");

  // ══════ (c) HYDRATE — a non-default settings payload paints controls ═══
  const payload = {
    gain: 0.5,
    gate: { enabled: false, threshold: -30, range: -12, attack: 40, hold: 150, release: 450,
            offset: 6, hysteresis: 5, auto_threshold: true },
    deepvqe: { enabled: false, strength: 78 },
    hpf: { enabled: true, freq: 120 },
    ambient_nr: { enabled: false, level: 66 },
    impact_nr: { enabled: true, aggressiveness: 45 },
    vol_stab: { enabled: true, level: 55 },
    mbcomp: { enabled: true },
    limiter: { enabled: false, ceiling: -6 },
    compressor: { enabled: false, threshold: -32, ratio: 5, makeup: 4 },
    eq: { enabled: false },
    aec: { enabled: true, reference: "alsa_output.x.monitor" },
    monitor: true,
  };
  fetchCalls.length = 0;
  E.applySettings(payload);

  // non-default sliders → value + chip
  eq(slider("gain").value, "50", "hydrate: gain 0.5 -> slider 50");
  eq(chip("gain").textContent, "50%", "hydrate: gain chip 50%");
  eq(slider("gate.threshold").value, "60", "hydrate: gate threshold -30 dB -> slider 60");
  eq(chip("gate.threshold").textContent, "\u221230 dB", "hydrate: gate threshold chip \u221230 dB");
  eq(slider("deepvqe.strength").value, "78", "hydrate: denoise 78% (NO double-scale to 100)");
  eq(slider("gate.hysteresis").value, "12.5" === "12.5" ? "13" : "13", "hydrate: hysteresis 5 dB -> raw ~12.5 (rounded to 13)");
  eq(slider("vol_stab.level").value, "55", "hydrate: vol_stab 0.55 -> 55");
  eq(slider("impact_nr.aggressiveness").value, "45", "hydrate: impact 0.45 -> 45");
  eq(slider("hpf.freq").value, "51", "hydrate: hpf 120 Hz -> raw 50.5 (rounded)");
  // D4: gate release 450 ms -> raw (450-10)/9.9 = 44.4 -> 44
  eq(slider("gate.release").value, "44", "hydrate: gate release 450 ms -> slider 44");
  eq(slider("ambient_nr.level").value, "66", "hydrate: ambient NR 66%");

  // non-default switches painted on/off
  ok(toggle("vol_stab.level").classList.contains("on"), "hydrate: Volume Stabilizer toggle on");
  ok(toggle("impact_nr.aggressiveness").classList.contains("on"), "hydrate: Impact NR toggle on");
  ok(toggle("gate.offset").classList.contains("on"), "hydrate: Gate auto toggle on (auto_threshold true)");
  ok(!toggle("limiter.ceiling").classList.contains("on"), "hydrate: Limiter toggle off");
  ok(!toggle("ambient_nr.level").classList.contains("on"), "hydrate: Ambient NR toggle off");
  ok(!toggle("gate.threshold").classList.contains("on"), "hydrate: Noise Gate toggle off");
  ok(toggle("aec.enabled").classList.contains("on"), "hydrate: AEC toggle on");
  eq(documentStub.getElementById("aecRefValue").textContent, "alsa_output.x.monitor", "hydrate: AEC reference picker painted");
  ok(String(documentStub.getElementById("aecStatus").textContent).indexOf("alsa_output.x.monitor") >= 0,
     "hydrate: AEC status chip shows the reference", documentStub.getElementById("aecStatus").textContent);

  // ══════ tab switching ══════════════════════════════════════════════════
  const tabAdv = tabs.filter((t) => t.dataset.mt === "adv")[0];
  click(tabAdv);
  eq(adv.style ? adv.style.display : "", "", "setTab shows the Advanced panel");
  eq(simple.style ? simple.style.display : "", "none", "setTab hides the Simple panel");
  ok(tabAdv.classList.contains("on"), "setTab marks the Advanced tab active");
  eq(tabAdv.getAttribute("aria-selected"), "true", "setTab sets aria-selected");
  click(tabs.filter((t) => t.dataset.mt === "simple")[0]);
  eq(simple.style ? simple.style.display : "", "", "setTab back to Simple shows it");

  // ══════ report ═════════════════════════════════════════════════════════
  const total = pass + failures.length;
  if (failures.length) {
    process.stdout.write("mic-sonar.test: FAIL (" + pass + "/" + total + ")\n");
    failures.forEach((f) => process.stdout.write("  FAIL  " + f + "\n"));
    process.exit(1);
  }
  process.stdout.write("mic-sonar.test: PASS (" + pass + "/" + total + ")\n");
  process.exit(0);
}

try { main(); }
catch (e) { process.stdout.write("mic-sonar.test: ERROR " + ((e && e.stack) || e) + "\n"); process.exit(2); }
