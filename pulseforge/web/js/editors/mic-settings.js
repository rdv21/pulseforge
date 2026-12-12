/* PulseForge editors/mic-settings.js — P4-EDITORS (SPEC §4.4 pop-outs, §6.3 Mic
   Settings). The Mic Settings pop-out (`#popMic`) — the SINGLE place for real
   mic adjustment (MIC-REDESIGN contract, 2026-10-17).

   Owns the POP-OUT SURFACE (mount, hash route `index.html#mic`, the template's
   `.pop` show/clamp + drag-by-header `.ph2`, close via `.x[data-close]`,
   `openEditor()` for the palette/host, Simple/Advanced `.mtabs`), the
   CONSOLIDATED PRESET control (`#eqPreset` + `#btnPresetSave`) and the EQ
   DISPLAY host (`#micEqA`, consumed through the frozen `PF.mic.eqDisplay` API
   provided by js/mic/eq-display.js).

   NO AUTO-I/O (the P3 constraint, §11.6). init()/show() make ZERO network
   calls: the resting view is byte-identical whether or not the backend answers
   (the pixel gate serves no /api; any idle read would raise an err toast and
   break it). Every read is on an explicit gesture — opening the real pop-out OS
   window (hydrate(), gated on isPopout()), selecting/saving a preset, the
   exported loadEq()/loadPresets() for callers, and the WS nudges.

   SINGLE-FIRE WITH panels/mic.js (frozen sibling, not edited): P3 already took
   over `#popMic` — switch clicks (the per-block enabled routes, monitor, gate
   auto) and range changes (the value-hazard mapping). A second handler for the
   same targets would double every POST, so when `PF.panels.mic` is present this
   module DEFERS those to it and keeps only the surface + the tab + the preset
   control + the EQ display. With the sibling absent the module MIRRORS P3's
   mapping so the editor is standalone-correct (the path the pure-node test
   exercises).

   PARAM HAZARD (SPEC §11.3 / P5 §C.1–C.2): gate/{threshold,range,attack,hold,
   offset}, hpf/freq, limiter/ceiling and comp/{threshold,ratio,makeup} read
   `params.get("value")`. This file passes the SEMANTIC key `value`; PF.api.WIRE
   owns the wire rename and `/api/mic/gate/auto_threshold` is sent as
   `auto_threshold` (WIRE -> `auto`). The encoding lives once, in api.js.

   Routes (§6.3):
     Enable processing   POST /api/mic/processing                  {enabled}
     Monitor to mix      POST /api/mic/monitor                     {enabled}
     AI Denoise          POST /api/mic/deepvqe/{enabled,strength}
     Ambient NR          POST /api/mic/ambient_nr/{enabled,level}
     Noise Gate          POST /api/mic/gate/{enabled,threshold,range,attack,hold,offset}
     Gate auto           POST /api/mic/gate/auto_threshold         {auto_threshold}
     High-Pass           POST /api/mic/hpf/{enabled,freq}
     Compressor          POST /api/mic/comp/{enabled,threshold,ratio,makeup}
     Multiband           POST /api/mic/mbcomp/enabled              {enabled}
     Limiter             POST /api/mic/limiter/{enabled,ceiling}
     8-band EQ           POST /api/mic/eq/band {band,freq,gain,q} · GET /api/mic/eq/bands
     EQ presets (LIVE)   GET  /api/mic/eq/preset/list -> {presets,current}
                         POST /api/mic/eq/preset/save ?name=<n>
                         POST /api/mic/eq/preset/load ?name=<n>
   The old comment claiming the preset routes were "MISSING (P5 §B.6)" was STALE
   (backend/web_server.py serves all three) — deleted.

   SPEC §4.4 note: buildEQ is restyle-only — EVERY row is kept and the displayed
   information is unchanged from the template; only the row->route mapping is new.

   Registers:  PF.editors["mic-settings"] = { init, open, show, close,
                 openEditor, setTab, routeFor, postSwitch, postRange, rangeRoute,
                 setEqBand, setEqEnabled, loadEq, loadPresets, savePreset,
                 onPresetChange, applyState, hydrate, refresh, mountEq,
                 RANGE_MAP, RANGE_FMT, RANGE_INV, EQ_FREQS } */
(function () {
  "use strict";

  var NAME = "mic-settings";
  var HASH = "mic";

  /* UI 0..100 abstract -> backend unit. Each mapping reproduces the template's
     own resting label at the slider's resting value (identical to the frozen
     panels/mic.js table — the documented contract for these rows). */
    /* ── Sonar range table (CAMPAIGN §3/§4, D-8) ─────────────────────────────
     UI 0..100 abstract -> backend unit, keyed by the row's BASE route (one key
     per control). Values are clamped so a stale/forced UI value can never drive
     a param out of its Sonar range. Each row rests at the DEFAULT config value
     so the resting render reflects reality. */
  var RANGE_MAP = {
    "/api/mic/gain":                     function (r) { return clamp(r / 100, 0, 1); },                 /* 100 -> 1.0 linear */
    "/api/mic/deepvqe/strength":         function (r) { return clamp(r / 100, 0, 1); },                 /* 90 -> 0.90 */
    "/api/mic/deepvqe/tail_preserve":   function (r) { return clamp(r / 100, 0, 1); },                 /* 50 -> 0.50 */
    "/api/mic/ambient_nr/level":         function (r) { return clamp(r / 100, 0, 1); },                 /* 40 -> 0.40 */
    "/api/mic/impact_nr/aggressiveness": function (r) { return clamp(r / 100, 0, 1); },                 /* 0 -> 0.0 */
    "/api/mic/vol_stab/level":           function (r) { return clamp(r / 100, 0, 1); },                 /* 0 -> 0.0 */
    "/api/mic/gate/threshold":           function (r) { return clamp(-60 + r * 0.5, -60, -10); },       /* 20 -> -50 dB */
    "/api/mic/gate/range":               function (r) { return clamp(-(15 + r / 3), -60, 0); },         /* 30 -> -25 dB */
    "/api/mic/gate/attack":              function (r) { return clamp(5 + r * 2, 0, 200); },             /* 10 -> 25 ms */
    "/api/mic/gate/hold":                function (r) { return clamp(30 + r * 18, 0, 2000); },          /* 15 -> 300 ms */
    "/api/mic/gate/release":             function (r) { return clamp(10 + r * 9.9, 10, 1000); },        /* 19.2 -> ~200 ms */
    "/api/mic/gate/offset":              function (r) { return clamp(r * 0.5, 0, 20); },                /* 6 -> +3 dB */
    "/api/mic/gate/hysteresis":          function (r) { return clamp(r * 0.4, 0, 24); },                /* 8 -> 3.2 dB */
    "/api/mic/hpf/freq":                 function (r) { return clamp(20 + r * 1.98, 20, 20000); },       /* 36 -> ~90 Hz */
    "/api/mic/comp/ratio":               function (r) { return clamp(1 + r * 0.5, 1, 50); },            /* 4 -> 3:1 */
    "/api/mic/comp/threshold":           function (r) { return clamp(-60 + r, -60, 0); },               /* 40 -> -20 dB */
    "/api/mic/comp/makeup":              function (r) { var v = -12 + r * 0.48; return clamp(v, -12, 24); }, /* 25 -> 0 dB */
    "/api/mic/limiter/ceiling":          function (r) { var v = -12 + r * 0.6; return clamp(v, -12, 0); }    /* 18.33 -> -1 dB */
  };
  function cR(route) { return route; }   /* base-route keys: identity (kept so
                                             call sites stay stable) */
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }

  /* The sentinel the preset dropdown shows when no stored preset matches. */
  var PRESET_CUSTOM = "Custom";

  /* reverse of RANGE_MAP (hydration). Compute against the RANGE_MAP domain so
     the inverse can never drift from the forward map. Encoded explicitly (a
     linear inverse of each affine map) — the maps are all affine/clamped. */
  var RANGE_INV = {
    "/api/mic/gain":                     function (v) { return v * 100; },
    "/api/mic/deepvqe/strength":         function (v) { return v * 100; },
    "/api/mic/deepvqe/tail_preserve":   function (v) { return v * 100; },
    "/api/mic/ambient_nr/level":         function (v) { return v * 100; },
    "/api/mic/impact_nr/aggressiveness": function (v) { return v * 100; },
    "/api/mic/vol_stab/level":           function (v) { return v * 100; },
    "/api/mic/gate/threshold":           function (v) { return (v + 60) / 0.5; },
    "/api/mic/gate/range":               function (v) { return (-v - 15) * 3; },
    "/api/mic/gate/attack":              function (v) { return (v - 5) / 2; },
    "/api/mic/gate/hold":                function (v) { return (v - 30) / 18; },
    "/api/mic/gate/release":             function (v) { return (v - 10) / 9.9; },
    "/api/mic/gate/offset":              function (v) { return v / 0.5; },
    "/api/mic/gate/hysteresis":          function (v) { return v / 0.4; },
    "/api/mic/hpf/freq":                 function (v) { return (v - 20) / 1.98; },
    "/api/mic/comp/ratio":               function (v) { return (v - 1) / 0.5; },
    "/api/mic/comp/threshold":           function (v) { return (v + 60) / 1; },
    "/api/mic/comp/makeup":              function (v) { return (v + 12) / 0.48; },
    "/api/mic/limiter/ceiling":          function (v) { return (v + 12) / 0.6; }
  };

  /* 10-band centres — the backend's own band set (GET /api/mic/eq/bands). */
  var EQ_FREQS = [60, 100, 200, 500, 1000, 1500, 3000, 6000, 10000, 16000];

  /* The RBJ filter-type set the DSP accepts (CAMPAIGN D-6 / §11.1). Order is
     the reference enum intent; the first is the default. The per-band TYPE
     control commits one of these through setEqBand(idx,freq,gain,q,type). */
  var FILTER_TYPES = [
    "PeakingEQ", "LowShelf", "HighShelf", "LowPass",
    "HighPass", "BandPass", "Notch", "AllPass"
  ];
  var DEFAULT_TYPE = "PeakingEQ";
  function normType(t) {
    var s = String(t == null ? "" : t);
    return (FILTER_TYPES.indexOf(s) >= 0) ? s : DEFAULT_TYPE;
  }

  /* The simulator chain order (CAMPAIGN D-2) — read-only text shown by the
     AEC / Chain-order chip; never a route. */
  var CHAIN_ORDER = "sanitizer \u2192 gain \u2192 EQ \u2192 AEC \u2192 DeepVQE \u2192 [ambient+impact NR] \u2192 gate \u2192 volume stabilizer \u2192 limiter \u2192 VU/spectrum";

  /* Row `.rv` chip formatting (rendered from what was actually sent). Kept in
     lockstep with editors/mic-settings.js — the two halves of one contract. */
  function fmtDb(v) { var n = Math.round(v); return (n < 0 ? "\u2212" : "") + Math.abs(n) + " dB"; }
  function fmtSignedDb(v) { var n = Math.round(v * 10) / 10; return (n >= 0 ? "+" : "\u2212") + Math.abs(n) + " dB"; }
  function fmtRatio(v) { return (Math.round(v * 10) / 10) + ":1"; }
  var RANGE_FMT = {
    "/api/mic/gain":                     function (raw) { return Math.round(raw) + "%"; },
    "/api/mic/deepvqe/strength":         function (raw) { return Math.round(raw) + "%"; },
    "/api/mic/deepvqe/tail_preserve":   function (raw) { return Math.round(raw) + "%"; },
    "/api/mic/ambient_nr/level":         function (raw) { return Math.round(raw) + "%"; },
    "/api/mic/impact_nr/aggressiveness": function (raw) { return Math.round(raw) + "%"; },
    "/api/mic/vol_stab/level":           function (raw) { return Math.round(raw) + "%"; },
    "/api/mic/gate/threshold":           function (raw, w) { return fmtDb(w); },
    "/api/mic/gate/range":               function (raw, w) { return fmtDb(w); },
    "/api/mic/gate/attack":              function (raw, w) { return Math.round(w) + " ms"; },
    "/api/mic/gate/hold":                function (raw, w) { return Math.round(w) + " ms"; },
    "/api/mic/gate/release":             function (raw, w) { return Math.round(w) + " ms"; },
    "/api/mic/gate/offset":              function (raw, w) { return fmtSignedDb(w); },
    "/api/mic/gate/hysteresis":          function (raw, w) { return fmtSignedDb(w); },
    "/api/mic/hpf/freq":                 function (raw, w) { return Math.round(w) + " Hz"; },
    "/api/mic/comp/ratio":               function (raw, w) { return fmtRatio(w); },
    "/api/mic/comp/threshold":           function (raw, w) { return fmtDb(w); },
    "/api/mic/comp/makeup":              function (raw, w) { return fmtSignedDb(w); },
    "/api/mic/limiter/ceiling":          function (raw, w) { return fmtDb(w); }
  };
  function clampUI(v) { return Math.max(0, Math.min(100, Math.round(v))); }
  /* Routes whose `/api/mic/settings` value arrives in a DIFFERENT unit than the
     route's OWN unit (so RANGE_INV must see the route unit, not the API unit).
     deepvqe.strength and ambient_nr.level are served 0..100 (main.py getMicSettings
     multiplies by 100) while their routes/UI are 0..1 — RANGE_MAP sends raw/100,
     so the inverse for hydration is wire*0.01. Without this, denoise 0.78 was fed
     to RANGE_INV as 78 -> raw 7800 -> clamped to 100 (the reported "AI Denoise
     stuck at 100%") and ambient NR was pinned the same way. */
  var SCALE_IN = {
    "/api/mic/deepvqe/strength": 0.01,
    "/api/mic/ambient_nr/level": 0.01
  };
  function wireToRouteUnit(route, wire) {
    /* 0..1 levels arrive scaled 0..100; multiply back to route unit. */
    if (route === "/api/mic/gain" || route === "/api/mic/impact_nr/aggressiveness" || route === "/api/mic/vol_stab/level") {
      return wire > 1.001 ? wire * 0.01 : wire;
    }
    var f = SCALE_IN[route];
    return f ? wire * f : wire;
  }
  /* `/api/mic/settings` field -> the row's backend unit (before RANGE_INV).
     deepvqe.strength / ambient_nr.level arrive ALREADY scaled 0..100. */
  function pick(v, d) { return (v === undefined || v === null) ? d : v; }
  function wireFromSettings(route, d) {
    var g = d.gate || {}, dv = d.deepvqe || {}, hpf = d.hpf || {}, anr = d.ambient_nr || {};
    var c = d.compressor || {}, lim = d.limiter || {}, inp = d.impact_nr || {}, vs = d.vol_stab || {};
    switch (route) {
      case "/api/mic/gain":              return pick(d.gain, 1.0);
      case "/api/mic/deepvqe/strength":  return pick(dv.strength, 90);
      case "/api/mic/deepvqe/tail_preserve": return pick(dv.tail_preserve, 0.5);
      case "/api/mic/ambient_nr/level":  return pick(anr.level, 40);
      case "/api/mic/impact_nr/aggressiveness": return pick(inp.aggressiveness, 0.0);
      case "/api/mic/vol_stab/level":    return pick(vs.level, 0.0);
      case "/api/mic/gate/threshold":    return pick(g.threshold, -60.0);
      case "/api/mic/gate/range":        return pick(g.range, -25.0);
      case "/api/mic/gate/attack":       return pick(g.attack, 25.0);
      case "/api/mic/gate/hold":         return pick(g.hold, 300.0);
      case "/api/mic/gate/release":      return pick(g.release, 200.0);
      case "/api/mic/gate/offset":       return pick(g.offset, 3.0);
      case "/api/mic/gate/hysteresis":   return pick(g.hysteresis, 3.0);
      case "/api/mic/hpf/freq":          return pick(hpf.freq, 90.0);
      case "/api/mic/comp/ratio":        return pick(c.ratio, 3.0);
      case "/api/mic/comp/threshold":    return pick(c.threshold, -20.0);
      case "/api/mic/comp/makeup":       return pick(c.makeup, 0.0);
      case "/api/mic/limiter/ceiling":   return pick(lim.ceiling, -1.0);
    }
    return null;
  }

  /* `/api/mic/settings` switch source per control key (hydration). A row block
     (`*.level`/`*.threshold`/…) and its toggle share one block, so the switch
     source is keyed by STAGE, not by the numeric key. */
  var STAGE = {
    "deepvqe": "deepvqe", "gate": "gate", "hpf": "hpf", "comp": "comp",
    "ambient_nr": "ambient_nr", "impact_nr": "impact_nr", "vol_stab": "vol_stab",
    "mbcomp": "mbcomp", "limiter": "limiter", "eq": "eq", "aec": "aec"
  };
  function switchOn(key, d) {
    var stage = STAGE[String(key || "").split(".")[0]];
    if (!stage) return null;
    var s = d[stage] || {};
    /* Gate auto is the gate block's `offset` row but its toggle mirrors
       gate.auto_threshold, NOT gate.enabled. */
    if (stage === "gate" && String(key).indexOf("offset") >= 0) return s.auto_threshold;
    if (String(key).indexOf(".enabled") >= 0) return s.enabled;
    return s.enabled;
  }

  /* ── the Sonar control table (mirrors panels/mic.js) ─────────────────────
     A row is addressed by its `data-c` key: a control with a range route maps
     to that route (value-driven); a toggle-only stage returns route but no
     range (its slider is a no-op). */
  var CKey = {
    "gain":                    { route: "/api/mic/gain", kind: "range" },
    "deepvqe.enabled":         { route: "/api/mic/deepvqe/enabled", kind: "switch" },
    "deepvqe.strength":        { route: "/api/mic/deepvqe/strength", kind: "range" },
    "deepvqe.tail_preserve":   { route: "/api/mic/deepvqe/tail_preserve", kind: "range" },
    "gate.enabled":            { route: "/api/mic/gate/enabled", kind: "switch" },
    "gate.threshold":          { route: "/api/mic/gate/threshold", kind: "range" },
    "gate.range":              { route: "/api/mic/gate/range", kind: "range" },
    "gate.attack":             { route: "/api/mic/gate/attack", kind: "range" },
    "gate.hold":               { route: "/api/mic/gate/hold", kind: "range" },
    "gate.release":            { route: "/api/mic/gate/release", kind: "range" },
    "gate.offset":             { route: "/api/mic/gate/offset", kind: "range" },
    "gate.hysteresis":         { route: "/api/mic/gate/hysteresis", kind: "range" },
    "gate.auto_threshold":     { route: "/api/mic/gate/auto_threshold", kind: "switch", key: "auto_threshold" },
    "hpf.enabled":             { route: "/api/mic/hpf/enabled", kind: "switch" },
    "hpf.freq":                { route: "/api/mic/hpf/freq", kind: "range" },
    "comp.enabled":            { route: "/api/mic/comp/enabled", kind: "switch" },
    "comp.threshold":          { route: "/api/mic/comp/threshold", kind: "range" },
    "comp.ratio":              { route: "/api/mic/comp/ratio", kind: "range" },
    "comp.makeup":             { route: "/api/mic/comp/makeup", kind: "range" },
    "ambient_nr.enabled":      { route: "/api/mic/ambient_nr/enabled", kind: "switch" },
    "ambient_nr.level":        { route: "/api/mic/ambient_nr/level", kind: "range" },
    "impact_nr.enabled":        { route: "/api/mic/impact_nr/enabled", kind: "switch" },
    "impact_nr.aggressiveness": { route: "/api/mic/impact_nr/aggressiveness", kind: "range" },
    "vol_stab.enabled":        { route: "/api/mic/vol_stab/enabled", kind: "switch" },
    "vol_stab.level":          { route: "/api/mic/vol_stab/level", kind: "range" },
    "mbcomp.enabled":          { route: "/api/mic/mbcomp/enabled", kind: "switch" },
    "limiter.enabled":         { route: "/api/mic/limiter/enabled", kind: "switch" },
    "limiter.ceiling":         { route: "/api/mic/limiter/ceiling", kind: "range" },
    "eq.enabled":              { route: "/api/mic/eq/enabled", kind: "switch" },
    "aec.enabled":             { route: "/api/mic/aec/enabled", kind: "switch" }
  };
  function controlFor(block) {
    var k = (block && block.dataset) ? block.dataset.c : null;
    return (k && CKey[k]) || null;
  }

  var state = { bound: false, eq: [], eqInst: null, clip: false, eqBand: 0, presetCurrent: PRESET_CUSTOM, aecRef: null, eqMenu: null, eqMenuKind: null };

  /* ── core accessors (tolerant) ─────────────────────────────────────────── */
  function toasts() { return (window.PF && window.PF.shell && window.PF.shell.toasts) || (window.PF && window.PF.toasts) || null; }
  function err(msg) { var t = toasts(); if (t && typeof t.err === "function") { try { t.err(msg); } catch (e) {} } }
  function ok(msg) { var t = toasts(); if (t && typeof t.ok === "function") { try { t.ok(msg); } catch (e) {} } }
  function api() { return window.PF && window.PF.api; }
  function models() { return (window.PF && window.PF.models) || {}; }
  function pop() { return document.getElementById("popMic"); }
  function swallow(e) {
    if (e && e.stopPropagation) e.stopPropagation();
    if (e && e.preventDefault) e.preventDefault();
  }

  /* ── tolerant transport (mirror of panels/mic.js) ──────────────────────── */
  function fire(path, params, label, method) {
    var a = api();
    if (!a || typeof a[method] !== "function") { err(label + " unavailable"); return null; }
    var r;
    try { r = a[method](path, params); } catch (e) { err(label + " failed"); return null; }
    if (!r || typeof r.then !== "function") { err(label + " unavailable"); return null; }
    return r;
  }

  function post(path, params, label) {
    var r = fire(path, params, label, "post");
    if (!r) return null;
    r.then(function (res) {
      if (res && res.ok) ok(label);
      else err(label + " failed (" + ((res && res.status) || "network") + ")");
    }, function () { err(label + " failed"); });
    return r;
  }

  function get(path, params, label, onOk) {
    var r = fire(path, params, label, "get");
    if (!r) return null;
    r.then(function (res) {
      if (!res || !res.ok) { err(label + " failed (" + ((res && res.status) || "network") + ")"); return; }
      if (onOk) { try { onOk(res); } catch (e) { err(label + " render failed"); } }
    }, function () { err(label + " failed"); });
    return r;
  }

  /* QUIET background read (WS nudge / state sync): never toasts, never throws,
     never disturbs the resting view when the route is absent. */
  function quietGet(path, onOk) {
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    var r = null;
    try { r = a.get(path, null, { quiet: true }); } catch (e) { return null; }
    if (!r || typeof r.then !== "function") return null;
    r.then(function (res) { if (res && res.ok) { try { onOk(res.data || {}); } catch (e) {} } }, function () {});
    return r;
  }

  /* ── label -> route (switch controls) ──────────────────────────────────── */
  function routeFor(label) {
    var s = String(label == null ? "" : label);
    if (s.indexOf("Ambient NR") >= 0) return { path: "/api/mic/ambient_nr/enabled" };
    /* FIX (W3 hardening): Impact NR + Volume Stabilizer were absent from this
       table, so their `#popMic` toggles could never resolve a route (silent
       no-op even after the deferral fix). CAMPAIGN §4 defines both routes. */
    if (s.indexOf("Impact NR") >= 0) return { path: "/api/mic/impact_nr/enabled" };
    if (s.indexOf("Volume Stabilizer") >= 0) return { path: "/api/mic/vol_stab/enabled" };
    if (s.indexOf("Multiband") >= 0) return { path: "/api/mic/mbcomp/enabled" };
    if (s.indexOf("Gate auto") >= 0) return { path: "/api/mic/gate/auto_threshold", key: "auto_threshold" };
    if (s.indexOf("Noise Gate") >= 0) return { path: "/api/mic/gate/enabled" };
    if (s.indexOf("AI Denoise") >= 0) return { path: "/api/mic/deepvqe/enabled" };
    if (s.indexOf("High-Pass") >= 0) return { path: "/api/mic/hpf/enabled" };
    if (s.indexOf("Compressor") >= 0) return { path: "/api/mic/comp/enabled" };
    if (s.indexOf("Limiter") >= 0) return { path: "/api/mic/limiter/enabled" };
    if (s.indexOf("Monitor to mix") >= 0) return { path: "/api/mic/monitor" };
    /* "Enable processing" IS backed by /api/mic/processing (master bypass:
       setMicProcessingEnabled flips every chain block + persists). The old
       "MISSING route" comment (SPEC §6.3) was stale — the route is live. */
    if (s.indexOf("Enable processing") >= 0) return { path: "/api/mic/processing" };
    return null;
  }

  function switchLabel(sw) {
    /* FIX (W3 hardening): the Sonar window rows are `.mset-block` addressed by
       `data-c`; the old `.block`-only lookup returned "" for every one of them,
       so `routeFor("")` was null and the switch POST never fired. Prefer the
       `[data-c]` block title (the stable label), exactly like panels/mic.js. */
    var cblock = sw.closest ? sw.closest("[data-c]") : null;
    if (cblock) { var cbn = cblock.querySelector(".bn"); if (cbn) return cbn.textContent; }
    var block = sw.closest ? sw.closest(".block") : null;
    if (block) { var bn = block.querySelector(".bn"); return bn ? bn.textContent : ""; }
    var row = sw.closest ? (sw.closest(".swpill") || sw.closest(".row")) : null;
    if (row) {
      var rn = row.querySelector(".rn");
      if (rn) return rn.textContent;
      var all = row.querySelectorAll ? row.querySelectorAll("span") : [];
      return all[0] ? all[0].textContent : "";
    }
    return "";
  }

  function postSwitch(sw, label) {
    var route = routeFor(label);
    if (!route) return null;                       /* visual-only (MISSING route) */
    var on = sw.classList ? sw.classList.contains("on") : false;
    var params = route.key === "auto_threshold" ? { auto_threshold: on } : { enabled: on };
    return post(route.path, params, String(label).trim() + " " + (on ? "enabled" : "disabled"));
  }

  /* ── block -> range route (pop-out rows) ───────────────────────────────── */
  function sectionLabel(block) {
    var s = block.previousElementSibling;
    while (s) {
      if (s.classList && s.classList.contains("sec")) return (s.textContent || "").trim().toUpperCase();
      s = s.previousElementSibling;
    }
    var p = block.parentNode;
    while (p) {
      var prev = p.previousElementSibling;
      while (prev) {
        if (prev.classList && prev.classList.contains("sec")) return (prev.textContent || "").trim().toUpperCase();
        prev = prev.previousElementSibling;
      }
      p = p.parentNode;
    }
    return "";
  }

  function indexInG2(block) {
    var p = block.parentNode;
    if (!p || !p.children) return 0;
    var done = 0;
    for (var i = 0; i < p.children.length; i++) {
      if (p.children[i] === block) return done;
      if (p.children[i].classList && p.children[i].classList.contains("block")) done++;
    }
    return done;
  }

  /* Pop-out rows only: the wing (`[data-pane="mic"]`) is the frozen sibling's
     scope, so a block outside `#popMic` is deliberately unrouted here. */
  function rangeRoute(block) {
    if (!block || !block.closest) return null;
    if (!block.closest("#popMic")) return null;
    var c = controlFor(block);
    if (!c) return null;
    return RANGE_MAP[cR(c.route)] ? c.route : null;
  }

  /* A slider row's companion toggle lives in the SAME stage: its route is the
     `.enabled` sibling of the row's route. Used only by the standalone
     fallback when the frozen sibling (panels/mic.js) is absent. */
  function stageSwitchRoute(rowRoute) {
    var base = String(rowRoute || "").replace(/(threshold|range|attack|hold|release|offset|hysteresis|level|strength|ratio|makeup|ceiling|aggressiveness)$/, "enabled");
    return base !== rowRoute ? base : null;
  }

  function postRange(block, raw) {
    var route = rangeRoute(block);
    if (!route) return null;
    var toWire = RANGE_MAP[cR(route)];
    var value = toWire ? toWire(raw) : raw;
    value = Math.round(value * 1000) / 1000;
    var rv = block.querySelector ? block.querySelector(".rv") : null;
    if (rv) { var fmt = RANGE_FMT[route]; if (fmt) rv.textContent = fmt(raw, value); }
    return post(route, { value: value }, route.replace("/api/mic/", ""));
  }

  /* ── hydration (pop-out OS window only) ──────────────────────────────────
     Paints the controls from the backend's saved settings so the window opens
     reflecting reality. Gated on isPopout() so the inline overlay — and the
     pixel-gated main window, which loads the page WITHOUT ?popout=1 — stay
     zero-I/O at rest (the frozen P3/P4 "no automatic I/O" contract). */
  function isPopout() {
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    return !!(w && typeof w.isPopout === "function" && w.isPopout());
  }
  /* Match by CONTAINMENT, not equality: several DOM labels carry an emoji
     prefix ("\ud83c\udf2b Ambient NR", "\ud83c\udf9a Multiband", "\ud83d\udeaa Gate auto"), so an
     exact `=== label` never found them and those switches never hydrated.
     Mirrors the substring style `routeFor()` already uses on the same labels. */
  function setSwitch(root, label, on) {
    var p = root || pop();
    if (!p) return;
    var want = String(label).trim();
    var switches = p.querySelectorAll(".sw[data-sw]");
    for (var i = 0; i < switches.length; i++) {
      var have = String(switchLabel(switches[i])).trim();
      if (have === want || have.indexOf(want) >= 0) switches[i].classList.toggle("on", !!on);
    }
  }
  function applySettings(d) {
    var p = pop();
    if (!p || !d) return;
    /* switches: paint each data-c block's toggle from its settings source */
    var swBlocks = p.querySelectorAll("[data-c] .sw[data-sw]");
    for (var k = 0; k < swBlocks.length; k++) {
      var host = swBlocks[k].closest("[data-c]");
      var key = host && host.dataset ? host.dataset.c : "";
      if (!key) continue;
      var on = switchOn(key, d);
      if (typeof on === "boolean") swBlocks[k].classList.toggle("on", on);
    }
    /* sliders: read each row's route, derive the UI value, paint value + label */
    var blocks = p.querySelectorAll("[data-c]");
    for (var i = 0; i < blocks.length; i++) {
      var route = rangeRoute(blocks[i]);
      if (!route) continue;
      var wire = wireFromSettings(route, d);
      if (wire === null || wire === undefined || !isFinite(wire)) continue;
      var inv = RANGE_INV[cR(route)];
      if (!inv) continue;
      var routeVal = wireToRouteUnit(route, wire);
      var raw = clampUI(inv(routeVal));
      var sl = blocks[i].querySelector('input[type="range"]');
      if (sl) sl.value = String(raw);
      var rv = blocks[i].querySelector(".rv");
      var fmt = RANGE_FMT[route];
      if (rv && fmt) rv.textContent = fmt(raw, Math.round(routeVal * 1000) / 1000);
    }
    applyAec(d);
  }
  /* `/api/mic/state` -> the two top-level swset switches. Named distinctly from
     the pre-existing `applyState(vm)` (which takes a PF.models.mic view-model) —
     two same-named function declarations would hoist and the last would win,
     silently dropping one of them. */
  function applyMicState(d) {
    var p = pop();
    if (!p || !d) return;
    if (typeof d.processing_enabled === "boolean") setSwitch(p, "Enable processing", d.processing_enabled);
    if (typeof d.monitor === "boolean") setSwitch(p, "Monitor to mix", d.monitor);
  }
  /* ── cross-surface sync (Mic Settings window <-> wing) ───────────────────
     The wing and this editor are SEPARATE DOM copies; in the desktop host they
     are separate OS windows, so a write in one leaves the other stale. The
     backend nudges every WS client on a mic write (web_server {"type":"mic"});
     this window repaints `#popMic` from /api/mic/*. Mirrors panels/mic.js. NO
     POLLING — nudge-driven only.

     PF-bug-11: the {"type":"preset"} nudge was dropped (the server never emits
     it); see onWsMsg below. */
  function refresh() {
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    quietGet("/api/mic/settings", applySettings);
    quietGet("/api/mic/state", applyMicState);
    refreshAec();                      /* availability/state for the AEC chip */
    refreshEq();                       /* re-read + repaint the EQ display */
    return true;
  }

  /* ── AEC group (advanced / optional) ─────────────────────────────────────
     `enabled` + `reference` are independent routes (CAMPAIGN §4). The status
     chip is read-only text from GET /api/mic/aec/status + the settings block.
     UI-FIX-2: the reference is now picked from a DROPDOWN of PipeWire sink
     monitors (built on the app's custom in-page .ddmenu — NEVER a native
     <select>, whose popup cannot open in the live host, §1.9). The list is read
     LAZILY from GET /api/devices/output on OPEN only (no auto-I/O at rest). */
  function aecRefBtn() { return document.getElementById("aecRefBtn"); }
  function aecRefValue() { return document.getElementById("aecRefValue"); }
  function postAecEnabled(on) {
    return post("/api/mic/aec/enabled", { enabled: !!on }, "AEC " + (on ? "enabled" : "disabled"));
  }
  function postAecRef(ref) {
    return post("/api/mic/aec/reference", { reference: ref }, "Echo reference");
  }
  /* Paint the picker's current value (monitor name, or "None"). No I/O. */
  function paintAecRef(ref) {
    state.aecRef = (typeof ref === "string") ? ref : "";
    var v = aecRefValue();
    if (v) v.textContent = state.aecRef ? state.aecRef : "None";
    var b = aecRefBtn();
    if (b) b.setAttribute("aria-label", "Echo reference source: " + (state.aecRef || "None"));
  }
  /* Paint the AEC chip + reference field from a settings object. */
  function applyAec(d) {
    var aec = (d && d.aec) || {};
    if (typeof aec.reference === "string") paintAecRef(aec.reference);
    var st = document.getElementById("aecStatus");
    if (st) {
      st.textContent = aec.enabled
        ? (aec.reference ? "reference: " + aec.reference : "enabled · no reference (passthrough)")
        : "Not configured";
    }
  }
  function applyAecStatus(s) {
    var st = document.getElementById("aecStatus");
    if (!st || !s) return;
    if (typeof s.available === "boolean" && !s.available) {
      st.textContent = s.reference ? "unavailable · " + s.reference : "Not configured";
    } else if (typeof s.available === "boolean") {
      st.textContent = "available" + (s.reference ? " · " + s.reference : "");
    }
  }
  function refreshAec() {
    return quietGet("/api/mic/aec/status", applyAecStatus);
  }
  /* ── AEC reference dropdown (UI-FIX-2) ─────────────────────────────────
     A custom in-page menu (`.ddmenu`, the shell/devices.js pattern) listing the
     MONITOR source of every output device (the AEC reference is the monitor of
     the sink you play through) plus a "None" entry (reference=""). Built only
     on open; the list is fetched LAZILY on that same open gesture — never at
     rest (the resting view / pixel gate stays zero-I/O). */
  var aecMenu = null;
  function closeAecMenu() {
    if (aecMenu && aecMenu.parentNode) aecMenu.parentNode.removeChild(aecMenu);
    aecMenu = null;
    var b = aecRefBtn();
    if (b) b.setAttribute("aria-expanded", "false");
  }
  function placeAecMenu(m, anchor) {
    var r = (anchor && anchor.getBoundingClientRect) ? anchor.getBoundingClientRect() : null;
    if (!r || !m.style) return;
    var w = Math.max(232, Math.round(r.width || 232));
    var left = Math.max(6, Math.min(r.left || 6, (window.innerWidth || 1200) - w - 6));
    m.style.width = w + "px";
    m.style.left = left + "px";
    var top = (r.bottom || 0) + 4;
    if (top + 300 > (window.innerHeight || 800)) top = Math.max(6, (r.top || 0) - 304);
    m.style.top = top + "px";
  }
  /* One menu row. `cur` marks the painted selection. */
  function aecItem(m, value, label, cur, onPick) {
    var it = mk("div");
    it.className = "dditem" + (value === cur ? " on" : "");
    it.setAttribute("role", "option");
    it.setAttribute("aria-selected", value === cur ? "true" : "false");
    var v = mk("span"); v.className = "ddv"; v.textContent = label;
    it.appendChild(v);
    if (value === cur) { var ck = mk("span"); ck.className = "dck"; ck.textContent = "\u2713"; it.appendChild(ck); }
    it.addEventListener("click", function (e) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      closeAecMenu();
      onPick(value);
    });
    m.appendChild(it);
    return it;
  }
  /* Build the menu from an /api/devices/output payload: "None" first, then one
     monitor row per SINK (monitor sources carry the INPUT {internal}.monitor). */
  function buildAecMenu(anchor, devices, cur) {
    closeAecMenu();                              /* drop the Loading stub, if any */
    var m = mk("div");
    m.className = "ddmenu";
    m.setAttribute("role", "listbox");
    m.setAttribute("aria-label", "Echo reference source");
    aecItem(m, "", "None", cur, onAecPick);
    var seen = {};
    for (var i = 0; i < devices.length; i++) {
      var d = devices[i] || {};
      var base = d.internal || "";
      if (!base) continue;
      var mon = base + ".monitor";
      if (seen[mon]) continue;
      seen[mon] = true;
      aecItem(m, mon, mon, cur, onAecPick);
    }
    if (devices.length === 0) {
      var none = mk("div"); none.className = "dditem empty"; none.textContent = "No output devices";
      m.appendChild(none);
    }
    document.body.appendChild(m);
    aecMenu = m;
    placeAecMenu(m, anchor);
    return m;
  }
  /* Selecting a reference: POST it, then paint the value (the settings echo
     also repaints it, but painting first keeps the UI instant). */
  function onAecPick(ref) {
    if (state.aecRef === ref) return null;
    paintAecRef(ref);
    return postAecRef(ref);
  }
  /* Open the picker: lazy GET the output devices, then build the menu. A
     "Loading…" stub shows immediately so the click has feedback. */
  function openAecMenu(anchor) {
    if (!anchor) return null;
    closeAecMenu();
    var loading = mk("div");
    loading.className = "ddmenu";
    var li = mk("div"); li.className = "dditem empty"; li.textContent = "Loading\u2026";
    loading.appendChild(li);
    document.body.appendChild(loading);
    aecMenu = loading;
    placeAecMenu(loading, anchor);
    anchor.setAttribute("aria-expanded", "true");
    var a = api();
    if (!a || typeof a.get !== "function") { err("Output devices unavailable"); closeAecMenu(); return null; }
    var r;
    try { r = a.get("/api/devices/output", null, { quiet: true }); } catch (e) { err("Output devices failed"); closeAecMenu(); return null; }
    if (!r || typeof r.then !== "function") { closeAecMenu(); return null; }
    r.then(function (res) {
      if (!res || !res.ok) { err("Output devices failed (" + ((res && res.status) || "network") + ")"); closeAecMenu(); return; }
      var mm = models();
      var devices = (typeof mm.devices === "function") ? mm.devices(res.data || {}) : [];
      if (!aecMenu) return;                       /* closed while loading */
      buildAecMenu(anchor, devices, state.aecRef || "");
    }, function () { err("Output devices failed"); closeAecMenu(); });
    return r;
  }
  function onAecDown(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (!t.closest("#popMic")) return;
    var btn = t.closest("#aecRefBtn");
    if (!btn) return;
    if (e.stopPropagation) e.stopPropagation();
    if (e.preventDefault) e.preventDefault();
    if (aecMenu) { closeAecMenu(); return; }
    openAecMenu(btn);
  }
  function onAecDocDown(e) {
    if (!aecMenu) return;
    var t = e.target;
    if (t && t.closest && (t.closest(".ddmenu") || t.closest("#aecRefBtn"))) return;
    closeAecMenu();
  }
  /* This window owns `#popMic`. Sync it when that surface can be shown: always
     inside a pop-out, and in a plain browser (where the inline overlay is the
     fallback). In the desktop MAIN window the host raises the pop-out OS window
     instead, so the wing module owns the repaint and this one stays out of it. */
  function ownsSurface() {
    if (isPopout()) return true;
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    return !(w && typeof w.hasBridge === "function" && w.hasBridge());
  }
  function onWsMsg(msg) {
    if (!msg) return;
    if (msg.type === "mic") { try { refresh(); } catch (e) {} }
    /* PF-bug-11: the `{"type":"preset"}` branch was REMOVED — the server never
       emits that type, so the dropdown "refresh on preset change anywhere" it
       promised never fired. Preset changes refresh on the pane's own control;
       restoring cross-window sync needs a server-side `broadcast_type("preset")`
       after the EQ preset save/load routes. */
  }

  var hydrated = false;
  function hydrate() {
    if (hydrated || !isPopout()) return null;
    hydrated = true;
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    get("/api/mic/settings", null, "Mic settings", function (res) { applySettings(res.data || {}); });
    get("/api/mic/state", null, "Mic state", function (res) { applyMicState(res.data || {}); });
    get("/api/mic/aec/status", null, "AEC status", function (res) { applyAecStatus((res.data || {}).data || res.data || {}); });
    loadPresets();                    /* explicit open gesture: fill the dropdown */
    loadEq();                         /* and paint the EQ display from the bands */
    return true;
  }

  /* ── 10-band EQ display (frozen PF.mic.eqDisplay API; gestures are its own) ──
     This module no longer draws the EQ. js/mic/eq-display.js owns the grid,
     zones, curve, points and (feature D) the live spectrum, and commits a band
     change through inst.onCommit(idx,freq,gain,q) -> POST /api/mic/eq/band.
     D-6: the display is now 10 bands and each band carries a FILTER TYPE; the
     editor adds a per-band Band/Type control (custom `.rtmenu`, never a native
     <select>) that commits the type with the chosen band's freq/gain/q.
     Mount/consume defensively: if PF.mic.eqDisplay is absent (feature A not
     landed) the window degrades to a no-op instance instead of throwing. */
  function eqApi() {
    return (window.PF && window.PF.mic && window.PF.mic.eqDisplay) || null;
  }
  function eqHost() { return document.getElementById("micEqA"); }
  function noopInst() {
    var inst = {};
    var n = function () { return inst; };
    inst.setBands = n; inst.setLevels = n; inst.setSpectrum = n;
    inst.setSpectrumEnabled = n; inst.onCommit = n; inst.onSelect = n;
    inst.setBand = n; inst.setBandType = n; inst.bands = function () { return []; };
    inst.selected = function () { return -1; }; inst.select = n; inst.bandType = function () { return DEFAULT_TYPE; };
    inst.destroy = function () {};
    return inst;
  }
  function mountEq() {
    if (state.eqInst) return state.eqInst;
    var host = eqHost();
    if (!host) return null;
    var a = eqApi();
    if (!a || typeof a.mount !== "function") { state.eqInst = noopInst(); syncEqControls(); return state.eqInst; }
    var inst = null;
    try {
      inst = a.mount(host, {
        /* UI-FIX-1(b): the axis is 60 Hz..16 kHz (the display's vocal-centred
           default). The W4 port passed 20..20000, which squandered a third of
           the width on the empty SUB band and pushed the vocal range off-centre. */
        id: "eqA", bands: 10, freqMin: 60, freqMax: 16000,
        minDb: -12, maxDb: 12, a11yLabel: "10-band parametric EQ"
      });
    } catch (e) { inst = null; }
    if (!inst) inst = noopInst();
    if (typeof inst.onCommit === "function") {
      try {
        inst.onCommit(function (idx, freq, gain, q) {
          setEqBand(idx, freq, gain, q, inst.bandType ? inst.bandType(idx) : DEFAULT_TYPE);
        });
      } catch (e) {}
    }
    /* a node click/scroll SELECTS a band — reflect it in the Band+Type control */
    if (typeof inst.onSelect === "function") {
      try { inst.onSelect(function (idx) { state.eqBand = idx; syncEqControls(); }); } catch (e) {}
    }
    state.eqInst = inst;
    syncEqControls();
    return inst;
  }
  /* Push a band set (from GET /api/mic/eq/bands) into the display. */
  function applyBands(bands) {
    state.eq = bands || [];
    var inst = state.eqInst || mountEq();
    if (inst && typeof inst.setBands === "function") { try { inst.setBands(state.eq); } catch (e) {} }
    syncEqControls();
    return state.eq;
  }

  /* ── per-band Band + TYPE control (D-6) ─────────────────────────────────
     Two custom in-page `.rtmenu` dropdowns under the EQ display:
       Band  — which of the 10 bands the TYPE applies to (also driven by a node
               click/scroll through inst.onSelect);
       Type  — the RBJ filter type for that band.
     NEVER a native <select> (its popup cannot open in the live host — §1.9).
     Choosing a type commits setEqBand(idx, <band's freq/gain/q>, type) so the
     whole band is sent in one POST (the wire default is PeakingEQ). */
  function eqBandBtn() { return document.getElementById("eqBandBtn"); }
  function eqTypeBtn() { return document.getElementById("eqTypeBtn"); }

  function clampBandIdx(i) {
    var n = (state.eq && state.eq.length) ? state.eq.length : EQ_FREQS.length;
    n = Math.max(1, Math.min(10, n));
    var k = parseInt(i, 10);
    if (!isFinite(k)) k = 0;
    return Math.max(0, Math.min(n - 1, k));
  }
  function eqBandLabel(i) { return "Band " + (i + 1); }
  function currentBandType() {
    var b = state.eq[state.eqBand];
    if (b && b.type) return normType(b.type);
    var inst = state.eqInst;
    if (inst && typeof inst.bandType === "function") {
      try { return normType(inst.bandType(state.eqBand)); } catch (e) { /* fall through */ }
    }
    return DEFAULT_TYPE;
  }
  /* Paint the two buttons from the current selection (no I/O). */
  function syncEqControls() {
    if (state.eq && state.eq.length) state.eqBand = clampBandIdx(state.eqBand);
    var bb = eqBandBtn();
    if (bb) {
      var lab = bb.querySelector(".eqctl-v");
      if (lab) lab.textContent = eqBandLabel(state.eqBand);
      bb.setAttribute("aria-label", "EQ band: " + eqBandLabel(state.eqBand));
    }
    var tb = eqTypeBtn();
    if (tb) {
      var t = currentBandType();
      var tl = tb.querySelector(".eqctl-v");
      if (tl) tl.textContent = t;
      tb.setAttribute("aria-label", "Filter type: " + t);
    }
  }

  function closeEqMenu() {
    if (state.eqMenu && state.eqMenu.parentNode) state.eqMenu.parentNode.removeChild(state.eqMenu);
    state.eqMenu = null;
    state.eqMenuKind = null;
  }
  function placeEqMenu(el, anchor) {
    var r = (anchor && anchor.getBoundingClientRect) ? anchor.getBoundingClientRect() : null;
    if (!r || !el.style) return;
    var w = Math.max(120, Math.round(r.width || 160));
    var left = Math.max(6, Math.min(r.left || 6, (window.innerWidth || 1200) - w - 6));
    el.style.width = w + "px";
    el.style.left = left + "px";
    var top = (r.bottom || 0) + 4;
    if (top + 260 > (window.innerHeight || 800)) top = Math.max(6, (r.top || 0) - 264);
    el.style.top = top + "px";
  }
  /* Build a `.rtmenu` listbox of {value,label} items, marking `cur`. */
  function buildEqMenu(anchor, ariaLabel, items, cur, onPick) {
    closeEqMenu();
    var m = document.createElement("div");
    m.className = "rtmenu";
    m.setAttribute("role", "listbox");
    m.setAttribute("aria-label", ariaLabel);
    for (var i = 0; i < items.length; i++) {
      var it = document.createElement("div");
      it.className = "rtitem" + (items[i].value === cur ? " on" : "");
      it.setAttribute("role", "option");
      it.setAttribute("aria-selected", items[i].value === cur ? "true" : "false");
      var nm = document.createElement("span"); nm.className = "rn"; nm.textContent = items[i].label;
      it.appendChild(nm);
      if (items[i].value === cur) { var ck = document.createElement("span"); ck.className = "rck"; ck.textContent = "\u2713"; it.appendChild(ck); }
      (function (value) {
        it.addEventListener("click", function (e) {
          if (e.stopPropagation) e.stopPropagation();
          if (e.preventDefault) e.preventDefault();
          closeEqMenu();
          onPick(value);
        });
      })(items[i].value);
      m.appendChild(it);
    }
    document.body.appendChild(m);
    state.eqMenu = m;
    placeEqMenu(m, anchor);
    return m;
  }
  function openBandMenu(anchor) {
    var items = [];
    var n = (state.eq && state.eq.length) ? Math.min(10, state.eq.length) : EQ_FREQS.length;
    for (var i = 0; i < n; i++) items.push({ value: String(i), label: eqBandLabel(i) });
    state.eqMenuKind = "band";
    return buildEqMenu(anchor, "EQ band", items, String(state.eqBand), function (v) {
      state.eqBand = clampBandIdx(v);
      if (state.eqInst && typeof state.eqInst.select === "function") { try { state.eqInst.select(state.eqBand); } catch (e) {} }
      syncEqControls();
    });
  }
  function openTypeMenu(anchor) {
    var items = [];
    for (var i = 0; i < FILTER_TYPES.length; i++) items.push({ value: FILTER_TYPES[i], label: FILTER_TYPES[i] });
    state.eqMenuKind = "type";
    return buildEqMenu(anchor, "Filter type", items, currentBandType(), function (v) {
      commitBandType(v);
    });
  }
  /* Commit the TYPE for the selected band: send the band's freq/gain/q too, so
     the whole band is written in one POST (never a type-less band). */
  function commitBandType(type) {
    var t = normType(type);
    var idx = clampBandIdx(state.eqBand);
    var inst = state.eqInst;
    var b = null;
    if (inst && typeof inst.bands === "function") {
      try { b = (inst.bands() || [])[idx]; } catch (e) { b = null; }
    }
    if (!b) b = state.eq[idx] || { freq: EQ_FREQS[idx] || 1000, gain: 0, q: 0.7071 };
    if (inst && typeof inst.setBandType === "function") { try { inst.setBandType(idx, t); } catch (e) {} }
    /* mirror the type into state.eq so the button label stays correct even when
       the display is a no-op instance (feature A absent). */
    if (!state.eq[idx]) state.eq[idx] = { freq: b.freq, gain: b.gain, q: b.q, type: t };
    else state.eq[idx].type = t;
    syncEqControls();
    return setEqBand(idx, b.freq, b.gain, b.q, t);
  }
  /* Quiet re-read of the live bands (WS nudge). */
  function refreshEq() {
    return quietGet("/api/mic/eq/bands", function (d) {
      var m = models();
      var vm = (m && typeof m.mic === "function") ? m.mic(d) : { bands: [] };
      applyBands(vm.bands || []);
    });
  }

  /* Explicit gesture read (and the exported caller surface): GET the band set
     and hand it to the display. Kept for callers that imported it. */
  function loadEq() {
    return get("/api/mic/eq/bands", null, "EQ bands", function (res) {
      var m = models();
      var vm = (m && typeof m.mic === "function") ? m.mic(res.data || {}) : { bands: [] };
      applyBands(vm.bands || []);
    });
  }

  function setEqBand(idx, freq, gain, q, type) {
    var t = normType(type || DEFAULT_TYPE);
    return post("/api/mic/eq/band", { band: idx, freq: freq, gain: gain, q: q, type: t },
      "EQ band " + (idx + 1));
  }

  function setEqEnabled(enabled) {
    return post("/api/mic/eq/enabled", { enabled: !!enabled }, "EQ " + (enabled ? "enabled" : "disabled"));
  }

  /* ── PRESET control (consolidated: ONE dropdown + Save) ──────────────────
     The old two-dropdown profile logic (#vprofA/#vprofNote + an unnamed
     'Preset' select) is gone. Exactly one control, wired to the LIVE routes.

     INTEGRATION FIX (2026-10-17): `#eqPreset` is authored as a native <select>
     in the shared markup, but a native select popup CANNOT stay open in the live
     host (frameless QQuick/WebEngine on Wayland destroys the popup surface in
     one or two frames — the same defect already fixed for the route control and
     the wing's profile control). So we keep the <select> in the DOM (resting
     pixels unchanged) and open an in-page `.rtmenu` on its activation, exactly
     like panels/mic.js (openProfileMenu) and panels/routing.js. */
  function presetSelect() { return document.getElementById("eqPreset"); }

  var presetMenu = null;
  function closePresetMenu() {
    if (presetMenu && presetMenu.parentNode) presetMenu.parentNode.removeChild(presetMenu);
    presetMenu = null;
  }
  function placePresetMenu(el, sel) {
    var r = (sel && sel.getBoundingClientRect) ? sel.getBoundingClientRect() : null;
    if (!r || !el.style) return;
    var w = Math.max(120, Math.round(r.width || 160));
    var left = Math.max(6, Math.min(r.left || 6, (window.innerWidth || 1200) - w - 6));
    el.style.width = w + "px";
    el.style.left = left + "px";
    var top = (r.bottom || 0) + 4;
    if (top + 240 > (window.innerHeight || 800)) top = Math.max(6, (r.top || 0) - 244);
    el.style.top = top + "px";
  }
  function openPresetMenu(sel) {
    if (!sel) return null;
    closePresetMenu();
    var m = document.createElement("div");
    m.className = "rtmenu";
    m.setAttribute("role", "listbox");
    m.setAttribute("aria-label", "EQ preset");
    var kids = Array.prototype.slice.call(sel.children || []);
    var cur = String(sel.value == null ? "" : sel.value);
    for (var i = 0; i < kids.length; i++) {
      var label = (kids[i].textContent != null && kids[i].textContent !== "")
        ? String(kids[i].textContent) : String(kids[i].value || "");
      var it = document.createElement("div");
      it.className = "rtitem" + (label === cur ? " on" : "");
      it.setAttribute("role", "option");
      it.setAttribute("aria-selected", label === cur ? "true" : "false");
      var nm = document.createElement("span"); nm.className = "rn"; nm.textContent = label;
      it.appendChild(nm);
      if (label === cur) { var ck = document.createElement("span"); ck.className = "rck"; ck.textContent = "\u2713"; it.appendChild(ck); }
      (function (value) {
        it.addEventListener("click", function (e) {
          if (e.stopPropagation) e.stopPropagation();
          if (e.preventDefault) e.preventDefault();
          sel.value = value;
          closePresetMenu();
          onPresetChange(sel);
        });
      })(kids[i].value != null ? kids[i].value : label);
      m.appendChild(it);
    }
    document.body.appendChild(m);
    presetMenu = m;
    placePresetMenu(m, sel);
    return m;
  }
  /* Intercept the select's activation BEFORE the native popup spawns. */
  function onPresetDown(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (!t.closest("#popMic")) return;
    var sel = t.closest("#eqPreset");
    if (!sel) return;
    if (e.stopPropagation) e.stopPropagation();
    if (e.preventDefault) e.preventDefault();
    if (presetMenu) { closePresetMenu(); return; }
    openPresetMenu(sel);
  }
  /* Click-away must not dismiss on the click that FOLLOWS the opening mousedown. */
  function onPresetDocDown(e) {
    if (!presetMenu) return;
    var t = e.target;
    if (t && t.closest && (t.closest(".rtmenu") || t.closest("#eqPreset"))) return;
    closePresetMenu();
  }
  /* EQ Band/Type menu click-away (kept separate from the preset menu). */
  function onEqDocDown(e) {
    if (!state.eqMenu) return;
    var t = e.target;
    if (t && t.closest && (t.closest(".rtmenu") || t.closest("#eqBandBtn") || t.closest("#eqTypeBtn"))) return;
    closeEqMenu();
  }
  function onPresetKey(e) {
    if (!presetMenu && !state.eqMenu) return;
    if (e.key === "Escape") {
      if (e.preventDefault) e.preventDefault();
      if (e.stopPropagation) e.stopPropagation();
      closePresetMenu();
      closeEqMenu();
    }
  }
  function clearChildren(el) {
    if (!el) return;
    var kids = Array.prototype.slice.call(el.children || []);
    for (var i = 0; i < kids.length; i++) { try { el.removeChild(kids[i]); } catch (e) {} }
  }
  function addOption(sel, value, label) {
    var opt = document.createElement("option");
    opt.value = value;
    opt.textContent = label;
    sel.appendChild(opt);
    return opt;
  }
  /* Rebuild the dropdown: a 'Custom' sentinel plus every stored preset, and
     select `current` (falling back to 'Custom' when nothing matches). */
  function setPresetOptions(names, current) {
    var sel = presetSelect();
    var list = (names && names.length) ? names.slice() : [];
    var cur = (typeof current === "string") ? current : "";
    var chosen = (cur && list.indexOf(cur) >= 0) ? cur : PRESET_CUSTOM;
    state.presetCurrent = chosen;
    if (!sel) return chosen;
    clearChildren(sel);
    var custom = addOption(sel, PRESET_CUSTOM, PRESET_CUSTOM);
    if (chosen === PRESET_CUSTOM) custom.selected = true;
    for (var i = 0; i < list.length; i++) {
      var n = String(list[i]);
      if (!n || n === PRESET_CUSTOM) continue;
      var o = addOption(sel, n, n);
      if (chosen === n) o.selected = true;
    }
    try { sel.value = chosen; } catch (e) {}
    return chosen;
  }
  function applyPresetList(d) {
    return setPresetOptions((d && d.presets) || [], d && d.current);
  }
  /* Explicit gesture read: fill the dropdown from the backend list. */
  function loadPresets() {
    return get("/api/mic/eq/preset/list", null, "Presets", function (res) { applyPresetList(res.data || {}); });
  }
  /* Quiet variant for the {"type":"preset"} WS nudge (no toast on failure). */
  function refreshPresets() { return quietGet("/api/mic/eq/preset/list", applyPresetList); }
  /* Selecting a preset applies it, then re-reads + repaints the bands. */
  function onPresetChange(sel) {
    var name = sel && sel.value;
    if (!name || name === PRESET_CUSTOM) return null;   /* Custom: nothing to apply */
    var r = post("/api/mic/eq/preset/load", { name: name }, "Preset \"" + name + "\"");
    if (r) r.then(function (res) { if (res && res.ok) { state.presetCurrent = name; loadEq(); } }, function () {});
    return r;
  }
  /* '+ Save' prompts for a name, snaps the current live bands, then refreshes
     the dropdown so the new preset shows up selected. The name prompt is an
     IN-UI dialog (native system popups are forbidden in the frameless
     WebEngine host — the same class as the no-native-<select> rule; mirrors
     editors/clip.js confirmDialog). window.prompt is only a browser fallback. */
  function mk(tag) { return document.createElement(tag); }
  function doSavePreset(name) {
    name = String(name == null ? "" : name).trim();
    if (!name) return null;                            /* cancelled / empty */
    var r = post("/api/mic/eq/preset/save", { name: name }, "Preset \"" + name + "\" saved");
    if (r) r.then(function (res) { if (res && res.ok) { state.presetCurrent = name; loadPresets(); } }, function () {});
    return r;
  }
  /* Returns true when the dialog was built; false when the DOM cannot host it
     (caller then falls back to window.prompt). No node exists at rest. */
  function openNameDialog(initial, onAccept) {
    var body = document.body;
    if (!body || typeof body.appendChild !== "function" || typeof document.createElement !== "function") return false;
    var ov = mk("div");
    ov.className = "pf-confirm";
    ov.style.cssText = "position:fixed;inset:0;z-index:60;display:flex;align-items:center;"
      + "justify-content:center;background:rgba(0,0,0,.5)";
    var card = mk("div");
    card.className = "pop show pfc-card";
    card.style.cssText = "position:relative;width:min(420px,92vw)";
    ov.appendChild(card);
    var head = mk("div"); head.className = "ph2";
    var title = mk("span"); title.className = "t2"; title.textContent = "Save preset";
    head.appendChild(title); card.appendChild(head);
    var pb = mk("div"); pb.className = "pb"; card.appendChild(pb);
    var row = mk("div"); row.className = "sl"; pb.appendChild(row);
    var lab = mk("span"); lab.className = "sll"; lab.textContent = "Name"; row.appendChild(lab);
    var input = mk("input"); input.className = "pfn-input"; input.type = "text";
    input.value = initial || ""; row.appendChild(input);
    var btns = mk("div"); btns.className = "btnrow"; pb.appendChild(btns);
    var sp = mk("div"); sp.className = "sp"; btns.appendChild(sp);
    var cancel = mk("button"); cancel.className = "btn pfn-cancel"; cancel.textContent = "Cancel";
    var accept = mk("button"); accept.className = "btn pri pfn-accept"; accept.textContent = "Save";
    btns.appendChild(cancel); btns.appendChild(accept);
    function close() { if (ov.parentNode) ov.parentNode.removeChild(ov); }
    function commit() { var v = input.value; close(); onAccept(v); }
    cancel.addEventListener("click", function (e) { if (e && e.preventDefault) e.preventDefault(); close(); });
    accept.addEventListener("click", function (e) { if (e && e.preventDefault) e.preventDefault(); commit(); });
    ov.addEventListener("click", function (e) { if (e && e.target === ov) close(); });
    body.appendChild(ov);
    if (typeof input.focus === "function") { try { input.focus(); } catch (e) {} }
    return true;
  }
  function savePreset() {
    var sel = presetSelect();
    var initial = (sel && sel.value && sel.value !== PRESET_CUSTOM) ? sel.value : "";
    if (openNameDialog(initial, doSavePreset)) return true;
    if (typeof window.prompt !== "function") { err("Preset name unavailable"); return null; }
    var name;
    try { name = window.prompt("Preset name", initial); } catch (e) { return null; }
    if (name === null || name === undefined) return null;
    return doSavePreset(name);
  }

  /* Apply a `PF.models.mic` view-model (monitor etc.) — no wire shapes. */
  function applyState(vm) {
    var popEl = pop();
    if (popEl && typeof vm.monitor === "boolean") {
      var pills = popEl.querySelectorAll(".swpill");
      for (var i = 0; i < pills.length; i++) {
        var label = pills[i].querySelector("span");
        if (label && String(label.textContent).indexOf("Monitor") >= 0) {
          var sw = pills[i].querySelector(".sw");
          if (sw) sw.classList.toggle("on", vm.monitor);
        }
      }
    }
    return vm;
  }

  /* ── Simple / Advanced tabs (demo-owned interaction) ───────────────────── */
  /* The tab the user picked across reopen — the pop-out is a real OS window
     that the user closes/reopens, so the view resets to Simple unless the
     choice is remembered. localStorage with a tolerant read (never throws in
     the host). */
  var TAB_STORE = "pf-mic-tab";
  function rememberTab(which) {
    try { if (window.localStorage) window.localStorage.setItem(TAB_STORE, which); } catch (e) {}
  }
  function rememberedTab() {
    try {
      var v = window.localStorage ? window.localStorage.getItem(TAB_STORE) : null;
      return (v === "adv" || v === "simple") ? v : null;
    } catch (e) { return null; }
  }

  function setTab(which, btn) {
    var p = pop();
    if (!p) return null;
    if (which !== "simple" && which !== "adv") return null;
    var tabs = p.querySelectorAll(".mtab");
    for (var i = 0; i < tabs.length; i++) {
      var on = tabs[i].dataset && tabs[i].dataset.mt === which;
      tabs[i].classList.toggle("on", on);
      if (tabs[i].setAttribute) tabs[i].setAttribute("aria-selected", on ? "true" : "false");
    }
    var sel = btn || p.querySelector('.mtab[data-mt="' + which + '"]');
    if (sel) sel.classList.add("on");
    var panes = p.querySelectorAll("[data-mp]");
    for (var j = 0; j < panes.length; j++) {
      panes[j].style.display = (panes[j].dataset.mp === which) ? "" : "none";
    }
    rememberTab(which);
    return which;
  }

  /* ── pop-out surface (open / clamp / drag / close) ─────────────────────── */
  function show() {
    var p = pop();
    if (!p) return null;
    p.classList.add("show");
    var r = (typeof p.getBoundingClientRect === "function") ? p.getBoundingClientRect() : null;
    var iw = (window.innerWidth || 0), ih = (window.innerHeight || 0);
    if (r && iw) {
      if (r.right > iw - 8) p.style.left = Math.max(8, iw - r.width - 24) + "px";
      if (r.left < 8) p.style.left = "24px";
      if (ih && r.bottom > ih - 8) p.style.top = Math.max(8, ih - r.height - 24) + "px";
    }
    return p;
  }

  function close() {
    /* In a pop-out OS window the ✕ dismisses that window; inline it hides. */
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    if (w && typeof w.isPopout === "function" && w.isPopout() &&
        typeof w.closeSelf === "function" && w.closeSelf()) {
      return null;
    }
    var p = pop();
    if (p) p.classList.remove("show");
    return p;
  }

  function wireDrag(p) {
    var head = p.querySelector(".ph2");
    if (!head || head.__pfMicDrag) return;
    head.__pfMicDrag = true;
    var dragging = false, sx = 0, sy = 0, ox = 0, oy = 0;
    head.addEventListener("pointerdown", function (e) {
      if (e.target && e.target.closest && e.target.closest("[data-close]")) return;
      dragging = true;
      p.classList.add("dragging");
      var r = p.getBoundingClientRect();
      ox = r.left; oy = r.top; sx = e.clientX; sy = e.clientY;
      try { head.setPointerCapture(e.pointerId); } catch (x) {}
      if (e.preventDefault) e.preventDefault();
    });
    head.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      p.style.left = Math.max(4, ox + (e.clientX - sx)) + "px";
      p.style.top = Math.max(4, oy + (e.clientY - sy)) + "px";
    });
    head.addEventListener("pointerup", function () {
      dragging = false;
      p.classList.remove("dragging");
    });
  }

  /* ── hash routing (#mic) ───────────────────────────────────────────────── */
  function hashRoute() {
    var loc = window.location || {};
    var h = String(loc.hash == null ? "" : loc.hash);
    return h.replace(/^#\/?/, "");
  }

  function applyHash() {
    if (hashRoute() === HASH) show();
  }

  function openEditor() { open(); return NAME; }

  /* Host-aware open: raise the REAL Mic Settings OS window in the desktop host;
     fall back to the inline overlay in a browser / inside the pop-out itself. */
  function open() {
    if (requestHostWindow()) return null;
    return show();
  }
  function requestHostWindow() {
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    if (!w || typeof w.openPopout !== "function") return false;
    if (typeof w.isPopout === "function" && w.isPopout()) return false;
    return !!w.openPopout("mic");   /* host route for Mic Settings */
  }

  function installDispatcher() {
    var E = window.PF && window.PF.editors;
    if (!E || typeof E.openEditor === "function") return;
    E.openEditor = function (name) {
      var ed = E[String(name == null ? "" : name)];
      if (!ed) return false;
      if (typeof ed.open === "function") { ed.open(); return true; }
      if (typeof ed.show === "function") { ed.show(); return true; }
      return false;
    };
  }

  /* ── the mirror of panels/mic.js's `#popMic` takeover ──────────────────── */
  function onClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (!t.closest("#popMic")) return;
    if (t.closest("[data-close]")) { swallow(e); close(); return; }
    var tab = t.closest(".mtab");
    if (tab && tab.dataset && tab.dataset.mt) { swallow(e); setTab(tab.dataset.mt, tab); return; }
    /* the consolidated preset Save is OURS (the sibling ignores it) */
    var save = t.closest("#btnPresetSave");
    if (save) { swallow(e); savePreset(); return; }
    /* EQ per-band Band/Type dropdowns (D-6) — OURS; use the in-page menu, not
       a native <select>. */
    var bandBtn = t.closest("#eqBandBtn");
    if (bandBtn) {
      swallow(e);
      if (state.eqMenu && state.eqMenuKind === "band") { closeEqMenu(); return; }
      openBandMenu(bandBtn); return;
    }
    var typeBtn = t.closest("#eqTypeBtn");
    if (typeBtn) {
      swallow(e);
      if (state.eqMenu && state.eqMenuKind === "type") { closeEqMenu(); return; }
      openTypeMenu(typeBtn); return;
    }
    /* The AEC group + the EQ toggle are handled here explicitly (this editor
       owns `#popMic`); every other stage toggle falls through to the commit
       below. */
    var asw = t.closest(".sw[data-sw]");
    if (asw && asw.closest) {
      var ac = asw.closest('[data-c="aec.enabled"]');
      var ec = asw.closest('[data-c="eq.enabled"]');
      if (ac || ec) {
        swallow(e);
        asw.classList.toggle("on");
        var nowOn = asw.classList.contains("on");
        if (ac) postAecEnabled(nowOn);
        else post("/api/mic/eq/enabled", { enabled: nowOn }, (nowOn ? "EQ enabled" : "EQ disabled"));
        return;
      }
    }
    /* FIX (W3 hardening): the frozen sibling (panels/mic.js) handles the WING
       and explicitly DEFERS every `#popMic` switch back to this editor
       (`if (sw.closest("#popMic")) return;`). The old `panelOwns()` bail here
       therefore created a one-directional deadlock — each module deferred the
       window's switches to the other, so EVERY `#popMic` stage toggle
       (Ambient NR, Impact NR, Vol Stab, Gate auto, …) was visual-only with no
       POST. This editor OWNS `#popMic` (ownsSurface()), so it commits here.
       No double-POST risk: the sibling never routes a `#popMic` switch. */
    var sw = t.closest(".sw[data-sw]");
    if (!sw) return;
    swallow(e);
    sw.classList.toggle("on");
    postSwitch(sw, switchLabel(sw));
  }

  /* Paint the row's `.rv` chip from the slider's LIVE value while it moves. No
     write — the surface paints immediately and the release (onChange) commits,
     so the number tracks the thumb in real time instead of only on release. */
  function onInput(e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest("#popMic")) return;
    if (!t.tagName || String(t.tagName).toLowerCase() !== "input" || t.type !== "range") return;
    var block = t.closest("[data-c]");
    if (!block) return;
    var route = rangeRoute(block);
    if (!route) return;
    var v = parseFloat(t.value);
    if (!isFinite(v)) return;
    var rv = block.querySelector ? block.querySelector(".rv") : null;
    var fmt = RANGE_FMT[route];
    var toWire = RANGE_MAP[cR(route)];
    if (rv && fmt) rv.textContent = fmt(v, toWire ? toWire(v) : v);
  }

  function onChange(e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest("#popMic")) return;
    if (!t.tagName) return;
    var tag = String(t.tagName).toLowerCase();
    if (tag === "select") {
      /* the consolidated preset dropdown is OURS (the sibling ignores it) */
      if (t.id === "eqPreset") { onPresetChange(t); return; }
      return;
    }
    if (tag !== "input" || t.type !== "range") return;
    /* FIX (W3 hardening): see onClick — the sibling defers `#popMic` ranges
       back to us, so the old `panelOwns()` bail left every window slider
       painting its chip on input but NEVER writing on change (a silent no-op).
       The rows use `.mset-block`, which the sibling's `closest(".block")`
       never matches, so it could not commit them even if it tried. We own them. */
    var block = t.closest("[data-c]");
    if (!block) return;
    var v = parseFloat(t.value);
    if (!isFinite(v)) return;
    postRange(block, v);
  }


  function init() {
    installDispatcher();
    applyHash();
    if (state.bound) return;
    state.bound = true;
    var p = pop();
    if (p) wireDrag(p);
    setTab(rememberedTab() || "simple");         /* no I/O: pure class/style flip */
    mountEq();                                   /* initial build only; no I/O */
    hydrate();                                   /* pop-out only; no-op elsewhere */
    /* cross-surface sync: repaint `#popMic` when any mic/preset write lands */
    if (ownsSurface()) {
      var w = window.PF && window.PF.ws;
      if (w && typeof w.subscribe === "function") { try { w.subscribe(onWsMsg); } catch (e) {} }
    }
    document.addEventListener("click", onClick, true);
    document.addEventListener("change", onChange, true);
    /* live label paint while dragging (no POST — the release commits). */
    document.addEventListener("input", onInput, true);
    /* the preset dropdown opens an in-page menu (see openPresetMenu) */
    document.addEventListener("mousedown", onPresetDown, true);
    document.addEventListener("mousedown", onPresetDocDown, false);
    document.addEventListener("mousedown", onEqDocDown, false);
    /* UI-FIX-2: the AEC reference picker opens an in-page .ddmenu on click;
       the list is fetched lazily on that same open gesture. */
    document.addEventListener("mousedown", onAecDown, true);
    document.addEventListener("mousedown", onAecDocDown, false);
    document.addEventListener("keydown", onPresetKey, true);
  }

  window.PF = window.PF || {};
  window.PF.editors = window.PF.editors || {};
  window.PF.editors[NAME] = {
    init: init,
    open: open,
    show: show,
    close: close,
    openEditor: openEditor,
    setTab: setTab,
    routeFor: routeFor,
    switchLabel: switchLabel,
    postSwitch: postSwitch,
    postRange: postRange,
    rangeRoute: rangeRoute,
    setEqBand: setEqBand,
    setEqEnabled: setEqEnabled,
    loadEq: loadEq,
    loadPresets: loadPresets,
    savePreset: savePreset,
    onPresetChange: onPresetChange,
    mountEq: mountEq,
    syncEqControls: syncEqControls,
    openBandMenu: openBandMenu,
    openTypeMenu: openTypeMenu,
    commitBandType: commitBandType,
    closeEqMenu: closeEqMenu,
    onEqDocDown: onEqDocDown,
    DEFAULT_TYPE: DEFAULT_TYPE,
    FILTER_TYPES: FILTER_TYPES,
    applyState: applyState,
    applySettings: applySettings,
    applyAec: applyAec,
    applyAecStatus: applyAecStatus,
    postAecEnabled: postAecEnabled,
    postAecRef: postAecRef,
    openAecMenu: openAecMenu,
    closeAecMenu: closeAecMenu,
    paintAecRef: paintAecRef,
    onAecPick: onAecPick,
    hydrate: hydrate,
    refresh: refresh,
    onInput: onInput,
    onChange: onChange,
    onClick: onClick,
    CKey: CKey,
    CHAIN_ORDER: CHAIN_ORDER,
    RANGE_MAP: RANGE_MAP,
    RANGE_FMT: RANGE_FMT,
    RANGE_INV: RANGE_INV,
    EQ_FREQS: EQ_FREQS
  };
})();
