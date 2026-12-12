/* PulseForge panels/mic.js — P3-PANELS, MIC WING (MIC-REDESIGN contract,
   2026-10-17).

   THIS FILE OWNS THE WING PANE `[data-pane="mic"]` and — as the earlier frozen
   owner of the surface — the `#popMic` (Mic Settings) control routing that
   editors/mic-settings.js DEFERS to while `PF.panels.mic.postRange` exists.

   THE WING HAS NO ADJUSTMENT SLIDERS ANY MORE. The redesign removed the five
   wing blocks (AI Denoise / Noise Gate / High-Pass / Compressor / Limiter) and
   the ADJUSTMENTS list. Their fixtures, the wing block->route order table and
   the wing slider repaint were deleted from this file together with the code
   that only existed for them (the legacy `#eqA/#eqLA/#eqPA`-style EQ controller
   — that markup is gone too; the window's EQ display is now
   `PF.mic.eqDisplay` mounted by feature A into `#micEqA` and consumed by
   editors/mic-settings.js). Deleting the legacy EQ *pointerup* commit matters:
   it targeted any `.eq` inside the wing or `#popMic`, which now includes the
   new display, and would have double-POSTed every band the display commits
   through its own `onCommit`.

   The wing is now exactly:
     'Enable processing' switch · 'Monitor to mix' switch ·
     'Preset' select (#eqPresetW) + note (#presetNoteW) ·
     a DISABLED 'SOUND EFFECTS' placeholder list (inert — never wired) ·
     'Open mic settings' button (data-open="#popMic").

   WING WIRING (exact live routes; nothing invented):
     Enable processing   POST /api/mic/processing            {enabled}
                         (master bypass: setMicProcessingEnabled flips every
                          chain block + persists. The old "MISSING route"
                          comments here and in the docs were STALE — deleted.)
     Monitor to mix      POST /api/mic/monitor               {enabled}
     Vocal profile       a BUNDLE of exactly FOUR targets —
                           EQ curve + compressor + denoise + high-pass
                         — written through the EXISTING routes with the EXISTING
                         RANGE_MAP units (0..100 UI -> wire), never invented:
                           POST /api/mic/deepvqe/strength {value}  0.00-1.00
                           POST /api/mic/hpf/freq         {value}  Hz
                           POST /api/mic/comp/ratio       {value}  n:1
                           POST /api/mic/comp/threshold   {value}  dB
                           POST /api/mic/comp/makeup      {value}  dB
                           POST /api/mic/eq/band {band,freq,gain,q}  (x8 = curve)
                         NOT gate, NOT limiter — those are dynamics/safety and
                         live only in the Mic Settings window.
                         `Custom` writes NOTHING: it stops driving the chain and
                         leaves the user's values alone (note only).

   `#popMic` ROUTING (kept — the window defers to it): switch clicks (per-block
   enabled routes, monitor, gate auto) and range changes (the value-hazard
   mapping) for the rows the window still renders.

   NO AUTO-I/O: init() makes ZERO requests (the pixel harness serves static files
   only). Every call is on an explicit interaction or a WS nudge, and every call
   tolerates failure — err toast, resting view unchanged, never a throw.

   PARAM HAZARD (SPEC §11.3, P5 §C.1): gate/{threshold,range,attack,hold,offset},
   hpf/freq, limiter/ceiling and comp/{threshold,ratio,makeup} read
   `params.get("value")`. This file passes the SEMANTIC key `value`; `PF.api.WIRE`
   owns the wire rename (identity for most of them, `strength`/`level` for the two
   C.4 scalars) — so the encoding is asserted once, in api.js, and never
   duplicated at a call site. gate/auto_threshold sends `auto_threshold`, which
   PF.api.WIRE rewrites to `auto` (P5 §C.2).

   Routes (§6.3):
     processing         POST /api/mic/processing                 {enabled}
     monitor            POST /api/mic/monitor                    {enabled}
     deepvqe            POST /api/mic/deepvqe/{enabled,strength}
     ambient_nr         POST /api/mic/ambient_nr/{enabled,level}
     gate               POST /api/mic/gate/{enabled,threshold,range,attack,hold,offset,auto_threshold}
     hpf                POST /api/mic/hpf/{enabled,freq}
     comp               POST /api/mic/comp/{enabled,threshold,ratio,makeup}
     mbcomp             POST /api/mic/mbcomp/enabled             {enabled}
     limiter            POST /api/mic/limiter/{enabled,ceiling}
     eq                 POST /api/mic/eq/{enabled,band}  ·  GET /api/mic/eq/bands
                        (band carries idx/freq/gain/q/TYPE — D-6)
     eq presets (LIVE)  GET  /api/mic/eq/preset/list -> {presets,current}
                        POST /api/mic/eq/preset/save ?name=<n>
                        POST /api/mic/eq/preset/load ?name=<n>

   Registers:  PF.panels.mic = { init, routeFor, switchLabel, postSwitch,
                postRange, rangeRoute, setEqBand, setEqEnabled, loadEq, refresh,
                applyMicState, loadPresetsW, PRESET_CUSTOM,
                RANGE_MAP, RANGE_FMT } */
(function () {
  "use strict";

  /* UI 0..100 abstract -> backend unit. Each mapping reproduces the template's
     own resting label at the slider's resting value (documented per row). */
    /* ── Sonar range table (CAMPAIGN §3/§4, D-8) ─────────────────────────────
     UI 0..100 abstract -> backend unit, keyed by the row's BASE route (one key
     per control). Values are clamped so a stale/forced UI value can never drive
     a param out of its Sonar range. Each row rests at the DEFAULT config value
     so the resting render reflects reality. */
  var RANGE_MAP = {
    "/api/mic/gain":                     function (r) { return clamp(r / 100, 0, 1); },                 /* 100 -> 1.0 linear */
    "/api/mic/deepvqe/strength":         function (r) { return clamp(r / 100, 0, 1); },                 /* 90 -> 0.90 */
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

  /* reverse of RANGE_MAP (hydration). Compute against the RANGE_MAP domain so
     the inverse can never drift from the forward map. Encoded explicitly (a
     linear inverse of each affine map) — the maps are all affine/clamped. */
  var RANGE_INV = {
    "/api/mic/gain":                     function (v) { return v * 100; },
    "/api/mic/deepvqe/strength":         function (v) { return v * 100; },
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

  /* The RBJ filter-type set the DSP accepts (CAMPAIGN D-6). The first is the
     default; the editor's per-band TYPE control commits one of these. */
  var FILTER_TYPES = [
    "PeakingEQ", "LowShelf", "HighShelf", "LowPass",
    "HighPass", "BandPass", "Notch", "AllPass"
  ];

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

  /* ── the Sonar control table ──────────────────────────────────────────────
     Every slider row is addressed by its `data-c` CONTROL KEY (stable, unique
     per row); the value/route coercion rides CRange/RANGE_MAP. A row with no
     range route (a toggle-only stage) is value-inert. This replaced the old
     positional SIMPLE_ROWS/ADV_TOP_ROWS/GATE_ROWS/COMP_ROWS tables — positional
     addressing silently doubled slots once the window gained new rows, so the
     new window binds by control key instead. */
  var CKey = {
    "gain":                    { route: "/api/mic/gain", kind: "range" },
    "deepvqe.enabled":         { route: "/api/mic/deepvqe/enabled", kind: "switch" },
    "deepvqe.strength":        { route: "/api/mic/deepvqe/strength", kind: "range" },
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
    "impact_nr.enabled":       { route: "/api/mic/impact_nr/enabled", kind: "switch" },
    "impact_nr.aggressiveness": { route: "/api/mic/impact_nr/aggressiveness", kind: "range" },
    "vol_stab.enabled":        { route: "/api/mic/vol_stab/enabled", kind: "switch" },
    "vol_stab.level":          { route: "/api/mic/vol_stab/level", kind: "range" },
    "mbcomp.enabled":          { route: "/api/mic/mbcomp/enabled", kind: "switch" },
    "limiter.enabled":         { route: "/api/mic/limiter/enabled", kind: "switch" },
    "limiter.ceiling":         { route: "/api/mic/limiter/ceiling", kind: "range" },
    "eq.enabled":              { route: "/api/mic/eq/enabled", kind: "switch" },
    "aec.enabled":             { route: "/api/mic/aec/enabled", kind: "switch" }
  };
  function controlKey(block) { return block && block.dataset ? block.dataset.c : null; }
  function controlFor(block) { var k = controlKey(block); return (k && CKey[k]) || null; }

  var bound = false;

  function toasts() { return (window.PF && window.PF.shell && window.PF.shell.toasts) || (window.PF && window.PF.toasts) || null; }
  function err(msg) { var t = toasts(); if (t && typeof t.err === "function") { try { t.err(msg); } catch (e) {} } }
  function ok(msg) { var t = toasts(); if (t && typeof t.ok === "function") { try { t.ok(msg); } catch (e) {} } }
  function api() { return window.PF && window.PF.api; }
  function wingPane() { return document.querySelector('[data-pane="mic"]'); }

  function post(path, params, label) {
    var a = api();
    if (!a || typeof a.post !== "function") { err(label + " unavailable"); return null; }
    var r;
    try { r = a.post(path, params); } catch (e) { err(label + " failed"); return null; }
    if (!r || typeof r.then !== "function") { err(label + " unavailable"); return null; }
    r.then(function (res) {
      if (res && res.ok) ok(label);
      else err(label + " failed (" + ((res && res.status) || "network") + ")");
    }, function () { err(label + " failed"); });
    return r;
  }

  /* ── label -> route (switch controls) ───────────────────────────────────── */
  function routeFor(label) {
    var s = String(label == null ? "" : label);
    if (s.indexOf("Ambient NR") >= 0) return { path: "/api/mic/ambient_nr/enabled" };
    if (s.indexOf("Impact NR") >= 0) return { path: "/api/mic/impact_nr/enabled" };
    if (s.indexOf("Volume Stabilizer") >= 0) return { path: "/api/mic/vol_stab/enabled" };
    if (s.indexOf("Multiband") >= 0) return { path: "/api/mic/mbcomp/enabled" };
    if (s.indexOf("Gate auto") >= 0) return { path: "/api/mic/gate/auto_threshold", key: "auto_threshold" };
    if (s.indexOf("Noise Gate") >= 0) return { path: "/api/mic/gate/enabled" };
    if (s.indexOf("AI Denoise") >= 0) return { path: "/api/mic/deepvqe/enabled" };
    if (s.indexOf("High-Pass") >= 0) return { path: "/api/mic/hpf/enabled" };
    if (s.indexOf("Compressor") >= 0) return { path: "/api/mic/comp/enabled" };
    if (s.indexOf("Limiter") >= 0) return { path: "/api/mic/limiter/enabled" };
    if (s.indexOf("AEC") >= 0) return { path: "/api/mic/aec/enabled" };
    if (s === "EQ" || s.indexOf("EQ switch") >= 0) return { path: "/api/mic/eq/enabled" };
    if (s.indexOf("Monitor to mix") >= 0) return { path: "/api/mic/monitor" };
    /* The wing's master bypass. This IS backed by /api/mic/processing
       (setMicProcessingEnabled flips every chain block + persists), so it is a
       real write — the old "MISSING route" notes were stale. */
    if (s.indexOf("Enable processing") >= 0) return { path: "/api/mic/processing" };
    return null;
  }

  function switchLabel(sw) {
    /* prefer the control key when the switch lives in a data-c block — the
       block title is the stable label (e.g. "\U0001F32B Ambient NR"). */
    var blk = sw.closest ? sw.closest("[data-c]") : null;
    if (blk && blk.dataset && blk.dataset.c) {
      var bnl = blk.querySelector(".bn");
      if (bnl) return bnl.textContent;
    }
    var block = sw.closest ? sw.closest(".block") : null;
    if (block) { var bn = block.querySelector(".bn"); return bn ? bn.textContent : ""; }
    var row = sw.closest ? (sw.closest(".swpill") || sw.closest(".row")) : null;
    if (row) {
      var rn = row.querySelector(".rn");
      if (rn) return rn.textContent;
      var sp = row.querySelector("span");
      if (!sp) { var all = row.querySelectorAll ? row.querySelectorAll("span") : []; sp = all[0]; }
      return sp ? sp.textContent : "";
    }
    return "";
  }

  function postSwitch(sw, label) {
    var route = routeFor(label);
    if (!route) return null;                       /* an unwired switch stays visual */
    var on = sw.classList ? sw.classList.contains("on") : false;
    var params = route.key === "auto_threshold" ? { auto_threshold: on } : { enabled: on };
    return post(route.path, params, String(label).trim() + " " + (on ? "enabled" : "disabled"));
  }

  /* ── label/section -> range route (`#popMic` rows only) ─────────────────── */
  function sectionSiblings(block) {
    /* Walk the block's ancestor chain collecting the nearest `.sec` label. */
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

  /* The wing renders no slider, so only `#popMic` rows route: a block outside
     the window is deliberately unrouted (the wing is not a slider surface). */
  function rangeRoute(block) {
    if (!block || !block.closest) return null;
    var pop = block.closest("#popMic");
    var pane = block.closest('[data-pane="mic"]');
    if (!pop && !pane) return null;
    var c = controlFor(block);
    if (!c) return null;
    /* A toggle-only stage (no numeric route) is not a slider row. */
    return RANGE_MAP[cR(c.route)] ? c.route : null;
  }

  /* 0..100 UI -> wire unit through the shared map (never an invented range). */
  function mappedValue(route, raw) {
    var toWire = RANGE_MAP[cR(route)];
    var value = toWire ? toWire(raw) : raw;
    return Math.round(value * 1000) / 1000;
  }

  function postRange(block, raw) {
    var route = rangeRoute(block);
    if (!route) return null;
    var value = mappedValue(route, raw);
    var rv = block.querySelector ? block.querySelector(".rv") : null;
    if (rv) { var fmt = RANGE_FMT[route]; if (fmt) rv.textContent = fmt(raw, value); }
    return post(route, { value: value }, route.replace("/api/mic/", ""));
  }

  /* Paint a row's `.rv` chip from a live slider value (no write). */
  function paintRange(block, raw) {
    var route = rangeRoute(block);
    if (!route) return;
    var rv = block.querySelector ? block.querySelector(".rv") : null;
    var fmt = RANGE_FMT[route];
    if (rv && fmt) rv.textContent = fmt(raw, mappedValue(route, raw));
  }

  /* ── EQ band routes (thin, DOM-free) ────────────────────────────────────
     The wing has no EQ control and this module no longer draws or drives an EQ
     curve: the Mic Settings display is `PF.mic.eqDisplay` mounted into
     `#micEqA` and owned by editors/mic-settings.js. These two helpers are kept
     as the module's route surface — `setEqBand` is what the wing's PROFILE
     bundle writes its curve through, `loadEq` is the exported read. */
  function setEqBand(idx, freq, gain, q, type) {
    var t = type || "PeakingEQ";
    return post("/api/mic/eq/band",
      { band: idx, freq: freq, gain: gain, q: q, type: t }, "EQ band " + (idx + 1));
  }

  function setEqEnabled(enabled) {
    return post("/api/mic/eq/enabled", { enabled: !!enabled }, "EQ " + (enabled ? "enabled" : "disabled"));
  }

  function loadEq() {
    var a = api();
    if (!a || typeof a.get !== "function") { err("EQ bands unavailable"); return null; }
    var r;
    try { r = a.get("/api/mic/eq/bands"); } catch (e) { err("EQ bands failed"); return null; }
    if (!r || typeof r.then !== "function") { err("EQ bands unavailable"); return null; }
    /* Tolerant read: the caller decides what to paint (the window's display owns
       its own curve); a failed read leaves the resting view alone. */
    r.then(function (res) {
      if (!res || !res.ok) err("EQ bands failed (" + ((res && res.status) || "network") + ")");
    }, function () { err("EQ bands failed"); });
    return r;
  }

  /* ── the wing's ONE preset control (#eqPresetW) ──────────────────────────
     The wing shows the SAME saved EQ presets as the Mic Settings window
     (owner: "vocal profile should be the eq preset, just one dropdown in the
     wing"). It is the wing's own native <select>, so its activation opens an
     in-page `.rtmenu` (a native popup cannot live in the frameless host) — the
     same pattern shell/devices.js and panels/routing.js use. Selecting a preset
     POSTs the LIVE /api/mic/eq/preset/load route (never invented); the wing's
     own menu path is what applies it. The menu exists only while open. */
  var PRESET_CUSTOM = "Custom";
  var menu = null;

  function optionLabels(sel) {
    var out = [];
    var kids = (sel && sel.children) ? sel.children : [];
    for (var i = 0; i < kids.length; i++) {
      var t = kids[i];
      var label = (t.textContent != null && t.textContent !== "") ? t.textContent : (t.value || "");
      out.push(String(label));
    }
    return out;
  }

  function closeProfileMenu() {
    if (menu && menu.parentNode) menu.parentNode.removeChild(menu);
    menu = null;
  }

  function placeMenu(el, sel) {
    var r = (sel && sel.getBoundingClientRect) ? sel.getBoundingClientRect() : null;
    if (!r || !el.style) return;
    var w = Math.max(120, Math.round(r.width || 160));
    var left = Math.max(6, Math.min(r.left || 6, (window.innerWidth || 1200) - w - 6));
    if (el.style.setProperty) el.style.setProperty("width", w + "px");
    else el.style.width = w + "px";
    if (el.style.setProperty) el.style.setProperty("left", left + "px");
    else el.style.left = left + "px";
    var top = (r.bottom || 0) + 4;
    if (top + 220 > (window.innerHeight || 800)) top = Math.max(6, (r.top || 0) - 224);
    if (el.style.setProperty) el.style.setProperty("top", top + "px");
    else el.style.top = top + "px";
  }

  function openProfileMenu(sel) {
    if (!sel) return null;
    closeProfileMenu();
    var doc = document;
    var m = doc.createElement("div");
    m.className = "rtmenu";
    m.setAttribute("role", "listbox");
    m.setAttribute("aria-label", "EQ preset");
    var kids = Array.prototype.slice.call(sel.children || []);
    var cur = String(sel.value == null ? "" : sel.value);
    for (var i = 0; i < kids.length; i++) {
      var label = (kids[i].textContent != null && kids[i].textContent !== "")
        ? String(kids[i].textContent) : String(kids[i].value || "");
      var it = doc.createElement("div");
      it.className = "rtitem" + (label === cur ? " on" : "");
      it.setAttribute("role", "option");
      it.setAttribute("aria-selected", label === cur ? "true" : "false");
      var nm = doc.createElement("span"); nm.className = "rn"; nm.textContent = label;
      it.appendChild(nm);
      if (label === cur) { var ck = doc.createElement("span"); ck.className = "rck"; ck.textContent = "\u2713"; it.appendChild(ck); }
      (function (value) {
        it.addEventListener("click", function (e) {
          if (e.stopPropagation) e.stopPropagation();
          if (e.preventDefault) e.preventDefault();
          sel.value = value;
          closeProfileMenu();
          onPresetChangeW(sel);
        });
      })(kids[i].value != null ? kids[i].value : label);
      m.appendChild(it);
    }
    doc.body.appendChild(m);
    menu = m;
    placeMenu(m, sel);
    return m;
  }

  /* Intercept the select's activation before the native popup spawns. */
  function onDown(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var sel = t.closest("#eqPresetW");
    if (!sel) return;
    if (e.stopPropagation) e.stopPropagation();
    if (e.preventDefault) e.preventDefault();
    if (menu) { closeProfileMenu(); return; }
    openProfileMenu(sel);
  }

  /* Click-away must not dismiss on the click that FOLLOWS the opening mousedown
     (it would reproduce the one-frame flash the menu replaces). */
  function onDocDown(e) {
    if (!menu) return;
    var t = e.target;
    if (t && t.closest && (t.closest(".rtmenu") || t.closest("#eqPresetW"))) return;
    closeProfileMenu();
  }

  function onKey(e) {
    if (!menu) return;
    if (e.key === "Escape") {
      if (e.preventDefault) e.preventDefault();
      if (e.stopPropagation) e.stopPropagation();
      closeProfileMenu();
    }
  }

  /* ── preset list -> the wing's dropdown ──────────────────────────────────
     A 'Custom' sentinel plus every stored preset, selecting `current` (falling
     back to 'Custom' when nothing matches). Mirrors the window's control. */
  function presetSelectW() { return document.getElementById("eqPresetW"); }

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
  function setPresetOptionsW(names, current) {
    var sel = presetSelectW();
    if (!sel) return;
    var list = (names && names.length) ? names.slice() : [];
    var cur = (typeof current === "string") ? current : "";
    var chosen = (cur && list.indexOf(cur) >= 0) ? cur : PRESET_CUSTOM;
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
  }
  function applyPresetListW(d) {
    setPresetOptionsW((d && d.presets) || [], d && d.current);
  }
  /* Quiet background read (open gesture / WS nudge): never toasts. */
  function loadPresetsW() {
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    var r = null;
    try { r = a.get("/api/mic/eq/preset/list", null, { quiet: true }); } catch (e) { return null; }
    if (!r || typeof r.then !== "function") return null;
    r.then(function (res) { if (res && res.ok) { try { applyPresetListW(res.data || {}); } catch (e) {} } }, function () {});
    return r;
  }
  /* Selecting a preset applies it to the chain. The backend broadcasts
     {"type":"mic"} on the load route, so the window repaints its curve. */
  function onPresetChangeW(sel) {
    var name = sel && sel.value;
    if (!name || name === PRESET_CUSTOM) return null;
    return post("/api/mic/eq/preset/load", { name: name }, "Preset \"" + name + "\"");
  }

  /* The wing pane's preset is hydrated on OPENING the pane (the rail TAB and the
     palette take DIFFERENT paths — cover both). Never at rest, so the resting
     render / pixel gate is unchanged. */
  function hydrateWing() {
    if (isPopout()) return;                 /* the pop-out owns its own surface */
    loadPresetsW();
    refresh();
  }

  var wingHooked = false;
  function hookWingOpen() {
    if (wingHooked) return;
    wingHooked = true;
    /* (a) programmatic open (palette) -> wrapper on the exported rail.open. */
    var rail = window.PF && window.PF.shell && window.PF.shell.rail;
    if (rail && typeof rail.open === "function" && !rail.__pfMicWrapped) {
      rail.__pfMicWrapped = true;
      var orig = rail.open;
      rail.open = function (p) { var r = orig.apply(this, arguments); if (p === "mic") setTimeout(hydrateWing, 0); return r; };
    }
    /* (b) the rail TAB click runs inside rail.js's own capture listener, which
       calls its closure-local open — a wrapper is bypassed. Add our OWN
       document-level capture listener scoped to the tab (same node/phase). */
    document.addEventListener("click", function (e) {
      var t = e.target;
      var b = (t && t.closest) ? t.closest('.bm[data-p="mic"]') : null;
      if (!b) return;
      setTimeout(hydrateWing, 0);
    }, true);
  }

  /* ── cross-surface sync (wing <-> Mic Settings OS window) ───────────────
     The wing and the window are SEPARATE DOM copies — and in the desktop host
     two separate OS windows — so a write in one leaves the other stale. The
     backend nudges every WS client on a mic write (`{"type":"mic"}`); each
     surface re-reads the routes it actually renders here. Mirrors
     editors/mic-settings.js.

     PF-bug-11: the `{"type":"preset"}` branch was REMOVED — the server never
     emits that type (no `broadcast_type("preset")` exists anywhere), so the
     handler advertised a cross-window preset sync that never fired. Keeping it
     would imply a working nudge. Restoring it requires a server-side
     `broadcast_type("preset")` after the EQ preset save/load routes. */
  /* Containment (not equality): DOM labels carry markup/emoji prefixes. */
  function setSwitch(root, label, on) {
    if (!root) return;
    var want = String(label).trim();
    var switches = root.querySelectorAll(".sw[data-sw]");
    for (var i = 0; i < switches.length; i++) {
      var have = String(switchLabel(switches[i])).trim();
      if (have === want || have.indexOf(want) >= 0) switches[i].classList.toggle("on", !!on);
    }
  }
  /* `/api/mic/state` -> the wing's two switches (Enable processing + Monitor).
     These are the wing's only write-echo controls now. */
  function applyMicState(d) {
    var pane = wingPane();
    if (!pane || !d) return;
    if (typeof d.processing_enabled === "boolean") setSwitch(pane, "Enable processing", d.processing_enabled);
    if (typeof d.monitor === "boolean") setSwitch(pane, "Monitor to mix", d.monitor);
  }
  /* Repaint the wing from `/api/mic/state`. Called on the WS mic nudge (and safe
     to call directly). Tolerant of a missing backend: a failed read leaves the
     resting view alone and never toasts. */
  function refresh() {
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    var r = null;
    try { r = a.get("/api/mic/state", null, { quiet: true }); } catch (e) { return null; }
    if (!r || typeof r.then !== "function") return null;
    r.then(function (res) { if (res && res.ok) { try { applyMicState(res.data || {}); } catch (e) {} } }, function () {});
    return true;
  }

  function isPopout() {
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    return !!(w && typeof w.isPopout === "function" && w.isPopout());
  }

    function onWsMsg(msg) {
    if (!msg) return;
    if (msg.type === "mic") { try { refresh(); } catch (e) {} }
  }

  /* ── event takeover ─────────────────────────────────────────────────────── */
  function inScope(t) {
    return !!(t.closest && (t.closest('[data-pane="mic"]') || t.closest("#popMic")));
  }

  function onClick(e) {
    var t = e.target;
    if (!t || !t.closest || !inScope(t)) return;
    /* "Open mic settings \u2699" ([data-open="#popMic"]). */
    var openBtn = t.closest("[data-open]");
    if (openBtn) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      var sel = openBtn.getAttribute("data-open") || "";
      var E = window.PF && window.PF.editors;
      if (E && typeof E.openEditor === "function") {
        E.openEditor(sel === "#popClip" ? "clip" : "mic-settings");
      }
      return;
    }
    var sw = t.closest(".sw[data-sw]");
    if (!sw) return;                       /* SOUND EFFECTS placeholders stay inert */
    /* `#popMic` control routing is the frozen window's scope — the sibling
       (editors/mic-settings.js) owns its switches, keyed by data-c. This pane
       handles only its OWN wing switches (and any stray .sw elsewhere). */
    if (sw.closest && sw.closest("#popMic")) return;
    if (e.stopPropagation) e.stopPropagation();
    if (e.preventDefault) e.preventDefault();
    sw.classList.toggle("on");
    postSwitch(sw, switchLabel(sw));
  }

  function onChange(e) {
    var t = e.target;
    if (!t || !t.closest || !inScope(t)) return;
    if (!t.tagName) return;
    var tag = String(t.tagName).toLowerCase();
    if (tag === "select") {
      /* the wing's ONE preset control; the window's preset control is owned by
         editors/mic-settings.js */
      if (t.id === "eqPresetW") onPresetChangeW(t);
      return;
    }
    if (tag !== "input" || t.type !== "range") return;
    var block = t.closest(".block");
    if (!block) return;                       /* slider rows without a block: none */
    /* `#popMic` rows are the window's scope (editors/mic-settings.js). */
    if (block.closest && block.closest("#popMic")) return;
    var v = parseFloat(t.value);
    if (!isFinite(v)) return;
    postRange(block, v);
  }

  /* Live `.rv` paint while the wing gain slider moves (no write; release
     commits through onChange). Mirrors the window's onInput. */
  function onInput(e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest('[data-pane="mic"]')) return;
    if (!t.tagName || String(t.tagName).toLowerCase() !== "input" || t.type !== "range") return;
    var block = t.closest(".block");
    if (!block || (block.closest && block.closest("#popMic"))) return;
    var v = parseFloat(t.value);
    if (!isFinite(v)) return;
    paintRange(block, v);
  }

  function init() {
    if (bound) return;
    bound = true;
    document.addEventListener("click", onClick, true);
    document.addEventListener("change", onChange, true);
    document.addEventListener("input", onInput, true);
    document.addEventListener("mousedown", onDown, true);
    document.addEventListener("mousedown", onDocDown, true);
    document.addEventListener("keydown", onKey, true);
    hookWingOpen();
    /* cross-surface sync: repaint the WING when any mic write lands anywhere.
       Only in a window where the wing can actually be seen: a pop-out window
       hides the whole app (html[data-popout] #app{display:none}), so there the
       editor owns the repaint and this module must stay out of it. */
    if (!isPopout()) {
      var w = window.PF && window.PF.ws;
      if (w && typeof w.subscribe === "function") { try { w.subscribe(onWsMsg); } catch (e) {} }
    }
  }

  window.PF = window.PF || {};
  window.PF.panels = window.PF.panels || {};
  window.PF.panels.mic = {
    init: init,
    routeFor: routeFor,
    switchLabel: switchLabel,
    postSwitch: postSwitch,
    postRange: postRange,
    paintRange: paintRange,
    rangeRoute: rangeRoute,
    setEqBand: setEqBand,
    setEqEnabled: setEqEnabled,
    loadEq: loadEq,
    loadPresetsW: loadPresetsW,
    refresh: refresh,
    applyMicState: applyMicState,
    PRESET_CUSTOM: PRESET_CUSTOM,
    CKey: CKey,
    CHAIN_ORDER: CHAIN_ORDER,
    RANGE_MAP: RANGE_MAP,
    RANGE_FMT: RANGE_FMT,
    RANGE_INV: RANGE_INV,
    FILTER_TYPES: FILTER_TYPES
  };
})();
