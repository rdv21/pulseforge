/* PulseForge panels/capture.js — THE CAPTURE WING ONLY (SPEC §4.1/§4.3, §2.17–19, §2.28).

   OWNERSHIP (§4.1): `editors/clip.js` is the SINGLE owner of the Clip Editor
   (`#popClip`). This module registers NO handler for any editor target — no
   `clipEditorClick`, no document-level `change`/`pointerup` clip branches, no
   `panelOwns()` mirroring, and no editor-shaped exports (preview/trim/publish/
   normalize/assign/…). It keeps ONLY the capture pane (`[data-pane="cap"]`):
     · the 5 channel chips        →  GET/POST /api/soundboard/channels/recording,
                                    /api/soundboard/channel/{start,stop}?channel=
     · #alloff "All off"          →  POST /api/soundboard/channels/stop-all
     · #btnCap2 "Capture mix"     →  POST /api/soundboard/capture-all
     · #last5 last-5 clips        →  GET  /api/clip/sessions?limit=10 (opens the
                                     FIRST 5 rows; the Memory menu keeps all 10 —
                                     ONE shared pool, §2.18/§2.13/§2.28)
     · #capwave live meter        →  the /ws `vu` push (general PF.ws.subscribe)

   PANE-OPEN HYDRATION (§2.17): the chips must reflect REAL record state when the
   pane OPENS. A lazily-opened surface page (`pulseforge-dev/web-ui.md`) takes TWO
   different paths into `PF.shell.rail.open`: the rail TAB runs inside rail.js's
   own document-level CAPTURE listener and calls its closure-local `open()` (a
   wrapper on the export is bypassed; an element listener is swallowed by
   `stopPropagation()`), while the palette ("Open …") calls the exported
   `PF.shell.rail.open(p)`. So BOTH are covered: our own document-level CAPTURE
   listener scoped to `.bm[data-p="cap"]` PLUS a wrapper on the exported rail
   open. The load runs one tick after the pane class flips.

   NO AUTO-I/O AT REST (§6.2): the resting render (wing closed, no /ws) is
   byte-identical — every read is on an explicit gesture or a pane OPEN, and the
   live meter paints ONLY when a `vu` sample actually arrives while the pane is on
   screen. Self-terminating rAF, no idle CPU, no repaint at rest (§2.12).

   Registers:  PF.panels.capture = { init, captureAll, loadChannels, loadLast5,
                allOff, setChannelRecording, hydrate, openSession,
                CHANNELS, GROUPS } */
(function () {
  "use strict";

  var CHANNELS = [
    { label: "Game", channel: "game" },
    { label: "Chat", channel: "chat" },
    { label: "Media", channel: "media" },
    { label: "Aux", channel: "aux" },
    { label: "Mic", channel: "mic" }
  ];

  var GROUPS = ["game", "chat", "media", "aux"];

  var METER_BARS = 28;                 /* #capwave bar count (built lazily) */

  var state = { bound: false };
  var meter = { host: null, bars: null, lit: null, target: 0, cur: 0, raf: 0 };

  /* ── tolerant core wrappers (no throw, err toast, resting view unchanged) ── */
  function toasts() { return (window.PF && window.PF.shell && window.PF.shell.toasts) || (window.PF && window.PF.toasts) || null; }
  function err(msg) { var t = toasts(); if (t && typeof t.err === "function") { try { t.err(msg); } catch (e) {} } }
  function ok(msg) { var t = toasts(); if (t && typeof t.ok === "function") { try { t.ok(msg); } catch (e) {} } }
  function api() { return window.PF && window.PF.api; }

  function pane() { return document.querySelector('[data-pane="cap"]'); }
  function numArg(v, d) { var n = parseFloat(v); return isFinite(n) ? n : d; }

  /* GET that tolerates everything. `opts.quiet` (hydration) suppresses the error
     toast — a background sync must not alarm the user. */
  function get(path, params, label, opts) {
    var a = api();
    var quiet = !!(opts && opts.quiet);
    if (!a || typeof a.get !== "function") { if (!quiet) err(label + " unavailable"); return null; }
    var r;
    try { r = a.get(path, params, quiet ? { quiet: true } : undefined); }
    catch (e) { if (!quiet) err(label + " failed"); return null; }
    if (!r || typeof r.then !== "function") { if (!quiet) err(label + " unavailable"); return null; }
    return r.then(function (res) {
      if (!res || !res.ok) { if (!quiet) err(label + " failed (" + ((res && res.status) || "network") + ")"); return; }
      return res;
    }, function () { if (!quiet) err(label + " failed"); });
  }

  /* POST that surfaces both outcomes; `onOk` receives the parsed response. */
  function post(path, params, label, onOk) {
    var a = api();
    if (!a || typeof a.post !== "function") { err(label + " unavailable"); return null; }
    var r;
    try { r = a.post(path, params); } catch (e) { err(label + " failed"); return null; }
    if (!r || typeof r.then !== "function") { err(label + " unavailable"); return null; }
    return r.then(function (res) {
      if (res && res.ok) { if (onOk) { try { onOk(res); } catch (e) { err(label + " render failed"); } } }
      else err(label + " failed (" + ((res && res.status) || "network") + ")");
    }, function () { err(label + " failed"); });
  }

  /* ── chips ──────────────────────────────────────────────────────────────── */
  function chipChannel(chip) {
    var label = (chip.textContent || "").trim().toLowerCase();
    for (var i = 0; i < CHANNELS.length; i++) {
      if (CHANNELS[i].label.toLowerCase() === label) return CHANNELS[i].channel;
    }
    return null;
  }

  /* Paint the chips + #capstate from a backend channel list. Returns the rolling
     channel names actually lit. */
  function paintChips(onList) {
    var on = (onList || []).map(function (x) { return String(x).toLowerCase(); });
    var chips = pane() ? pane().querySelectorAll(".chchip") : [];
    var rolling = [];
    for (var i = 0; i < chips.length; i++) {
      var label = (chips[i].textContent || "").trim().toLowerCase();
      var match = on.indexOf(label) >= 0;
      chips[i].classList.toggle("on", match);
      if (match) rolling.push(label);
    }
    var st = document.getElementById("capstate");
    if (st) st.textContent = rolling.length ? ("rolling: " + rolling.join(" ")) : "rolling: none";
    return rolling;
  }

  function loadChannels(opts) {
    var r = get("/api/soundboard/channels/recording", null, "Channel recording", opts);
    if (!r) return null;
    return r.then(function (res) {
      if (!res || !res.ok) return;
      var d = res.data || {};
      paintChips(Array.isArray(d.channels) ? d.channels : []);
    });
  }

  function setChannelRecording(channel, enabled) {
    return post("/api/soundboard/channel/" + (enabled ? "start" : "stop"), { channel: channel },
      (channel || "channel") + " recording " + (enabled ? "on" : "off"), function () {
        loadChannels({ quiet: true });          /* §3.4: re-read after each toggle */
      });
  }

  /* §2.19 — All off: stop EVERY channel recording, then read the channels back. */
  function allOff() {
    return post("/api/soundboard/channels/stop-all", {}, "All off", function (res) {
      var d = res.data || {};
      if (Array.isArray(d.channels)) paintChips(d.channels);
      ok("All channels off");
      loadChannels({ quiet: true });
    });
  }

  /* §2.2 — Capture all: freeze a synchronised snapshot, refresh the last-5, and
     OPEN THE CLIP EDITOR on its tab (owner requirement: "Record all should spawn
     the full clip editor on the correct tab").

     The hand-off covers all three contexts (the merged popout window, the main
     window's inline overlay, and a plain browser):
       · outside the popout -> ask the HOST to raise the merged window on Clip;
       · already inside the merged popout -> switch the tab via the shell;
       · main-window fallback -> show the inline #popClip overlay.
     Previously this only refreshed the last-5 and left the editor closed — the
     reported "Capture all does nothing / editor never opens". */
  function openEditor() {
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    var isPop = !!(w && typeof w.isPopout === "function" && w.isPopout());
    if (w && typeof w.openPopout === "function" && !isPop) {
      try { if (w.openPopout("clip")) return "host"; } catch (e) {}
    }
    var sb = window.PF && window.PF.panels && window.PF.panels.soundboard;
    if (sb && typeof sb.showClipView === "function") {
      try { if (sb.showClipView()) return "tab"; } catch (e) {}
    }
    var ed = window.PF && window.PF.editors && window.PF.editors.clip;
    if (ed && typeof ed.show === "function") { try { ed.show(); return "inline"; } catch (e) {} }
    return false;
  }

  function captureAll() {
    return post("/api/soundboard/capture-all", {}, "Capture mix", function () {
      ok("Captured all channels");
      loadLast5({ quiet: true });
      openEditor();                       /* §2.2 — raise the editor (pop-out / tab / inline) */
      /* Show the FRESH CAPTURE (SPEC §2.2) in Fresh-capture mode. The backend's
         current mix IS the capture we just took (capture_all set it), so a plain
         hydrate shows the newest clip. Do NOT load it as a session — that flips
         the editor into "PF session" mode and was the reported "capture opens
         the wrong file/mode". Other surfaces (a separate pop-out) re-read via
         the {"type":"editor","mode":"cap"} nudge the capture fires. */
      var ed = window.PF && window.PF.editors && window.PF.editors.clip;
      if (ed) {
        try { if (typeof ed.setMode === "function") ed.setMode("cap"); } catch (e) {}
        try { if (typeof ed.loadMixInfo === "function") ed.loadMixInfo(true); } catch (e) {}
      }
    });
  }

  /* ── last clips (§2.18) — ONE shared pool (§2.13, WAVE item 11) ──────────
     The wing and the Memory menu read the SAME /api/clip/sessions pool at
     limit=10; the wing RENDERS only its first 5 (LAST5_SHOWN), the Memory menu
     keeps all 10 (MEM_LIMIT). No independent/truncated list is kept here. */
  var LAST5_SHOWN = 5;
  function durationLabel(d) {
    var n = numArg(d, -1);
    if (n < 0) return "";
    /* 1 s and over reads as whole seconds ("15 s"); sub-second keeps one
       decimal ("0.7 s") so a very short capture is not a bare "0.7"-style
       truncation of a whole-second value. Display only (SPEC §2.18). */
    return (n >= 1 ? Math.round(n) : n.toFixed(1)) + " s";
  }

  function renderLast5(list) {
    var host = document.getElementById("last5");
    if (!host) return;
    host.innerHTML = "";
    if (!list.length) {
      var empty = document.createElement("div");
      empty.className = "l5r empty";
      empty.textContent = "No clips yet";
      host.appendChild(empty);
      return;
    }
    /* render the FIRST 5 of the shared last-10 pool */
    var shown = list.slice(0, LAST5_SHOWN);
    for (var i = 0; i < shown.length; i++) {
      var s = shown[i] || {};
      var row = document.createElement("div");
      row.className = "l5r";
      var dot = document.createElement("span");
      dot.className = "dot";
      /* colour code (SPEC §2.13): PF multichannel = accent, user single = violet */
      dot.style.background = (s.kind === "pf_multichannel") ? "var(--ac)" : "var(--violet)";
      var nm = document.createElement("span");
      nm.className = "nm";
      nm.textContent = s.name || s.id || "clip";
      var len = document.createElement("span");
      len.className = "len mono";
      len.textContent = durationLabel(s.duration);
      var btn = document.createElement("button");
      btn.setAttribute("data-clip", String(s.id == null ? "" : s.id));
      btn.textContent = "Open";
      row.appendChild(dot);
      row.appendChild(nm);
      row.appendChild(len);
      row.appendChild(btn);
      host.appendChild(row);
    }
  }

  function loadLast5(opts) {
    /* ONE shared pool with the Memory menu: request the last 10, render the
       first 5 (WAVE item 11). The Memory menu (MEM_LIMIT=10) reads the same
       route. */
    var r = get("/api/clip/sessions", { limit: 10 }, "Clip sessions", opts);
    if (!r) return null;
    return r.then(function (res) {
      if (!res || !res.ok) return;
      var d = res.data || {};
      var list = Array.isArray(d.sessions) ? d.sessions.slice(0, 10) : [];
      renderLast5(list);
    });
  }

  /* Open a memory entry into the editor (Edit mode). The sessions module (B)
     loads the clip and hands the shape to the editor; the shell's editor is shown
     after that resolves. Degrades gracefully when the sessions module is absent. */
  function openSession(id, opened) {
    if (id == null || id === "") return null;
    /* Where did the editor open? "host" (a real pop-out OS window was raised),
       "tab" (this IS the pop-out, switch tab) or "inline" (no host -> the
       main-window overlay). Only the INLINE path may reveal #popClip; revealing
       it unconditionally was the bug that made the wing's capture/last-5 open
       the editor INSIDE the main window even when a pop-out was up. */
    var where = opened || openEditor();
    var inline = (where === "inline");
    var cs = window.PF && window.PF.clipSessions;
    var ed = window.PF && window.PF.editors && window.PF.editors.clip;
    var show = function () {
      if (inline && ed && typeof ed.show === "function") { try { ed.show(); } catch (e) {} }
    };
    if (cs && typeof cs.open === "function") {
      var r = null;
      try { r = cs.open(id); } catch (e) { r = null; }
      if (r && typeof r.then === "function") { r.then(show, function () {}); return r; }
      show();
      return r;
    }
    show();
    return null;
  }

  /* ── #capwave — the live meter (§2.28, §2.12) ──────────────────────────────
     Built lazily on the FIRST `vu` sample and painted ONLY while the cap pane is
     on screen, on a self-terminating rAF loop with asymmetric ballistics. No
     sample ⇒ nothing is built and nothing runs, so the resting render (the pixel
     harness serves no /ws) is byte-identical. */
  function capVisible() {
    var p = pane();
    return !!(p && p.classList && p.classList.contains("on"));
  }

  function ensureMeter() {
    var h = document.getElementById("capwave");
    if (!h) return false;
    if (meter.host === h && h.children && h.children.length === METER_BARS) return true;
    h.innerHTML = "";
    meter.bars = [];
    meter.lit = [];
    for (var i = 0; i < METER_BARS; i++) {
      var b = document.createElement("i");
      b.style.height = "12%";
      h.appendChild(b);
      meter.bars.push(b);
      meter.lit.push(false);
    }
    meter.host = h;
    return true;
  }

  function paintMeter(v) {
    if (!meter.bars) return;
    var n = Math.round(Math.max(0, Math.min(1, v)) * METER_BARS);
    for (var i = 0; i < METER_BARS; i++) {
      var on = i < n;
      if (on === meter.lit[i]) continue;
      meter.lit[i] = on;
      meter.bars[i].style.height = on ? "100%" : "12%";
    }
  }

  function meterFrame() {
    meter.raf = 0;
    if (!capVisible()) { meter.cur = 0; meter.target = 0; paintMeter(0); return; }
    var t = meter.target, c = meter.cur;
    c += (t - c) * (t > c ? 0.5 : 0.16);        /* quick attack, slow release */
    if (Math.abs(t - c) < 0.002) c = t;
    meter.cur = c;
    paintMeter(c);
    if (Math.abs(meter.target - meter.cur) > 0.002 && typeof requestAnimationFrame === "function") {
      meter.raf = requestAnimationFrame(meterFrame);
    }
  }

  /* Highest of the per-channel `main` levels (plus mic) → the meter's target. */
  function vuLevel(data) {
    var v = 0;
    var chs = (data && data.channels) || {};
    for (var k in chs) {
      if (!Object.prototype.hasOwnProperty.call(chs, k)) continue;
      var c = chs[k];
      if (c && typeof c.main === "number" && c.main > v) v = c.main;
    }
    if (data && typeof data.mic === "number" && data.mic > v) v = data.mic;
    return Math.max(0, Math.min(1, v));
  }

  function feedMeter(v) {
    if (!capVisible()) return;                  /* cheap: no work while hidden */
    meter.target = Math.max(0, Math.min(1, v));
    if (!ensureMeter()) return;
    if (!meter.raf && typeof requestAnimationFrame === "function") {
      meter.raf = requestAnimationFrame(meterFrame);
    }
  }

  /* General /ws subscriber (NOT the `vu` callback — pulseforge-dev/web-ui.md). */
  function onPush(msg) {
    if (!msg || msg.type !== "vu") return;
    feedMeter(vuLevel(msg.data));
  }

  /* ── pane-open hydration (§2.17) — covers BOTH open paths ───────────────── */
  function hydrate() {
    loadChannels({ quiet: true });
    loadLast5({ quiet: true });
  }
  function scheduleHydrate() { setTimeout(hydrate, 0); }

  /* (b) the PALETTE / programmatic path goes through the exported rail.open. */
  function bindRail() {
    var r = window.PF && window.PF.shell && window.PF.shell.rail;
    if (!r || typeof r.open !== "function" || r.open.__pfCapWrapped) return;
    var orig = r.open;
    var wrapped = function (p) {
      var res = orig.apply(this, arguments);
      if (p === "cap") scheduleHydrate();
      return res;
    };
    wrapped.__pfCapWrapped = true;
    r.open = wrapped;
  }

  /* (a) the RAIL TAB path runs inside rail.js's own document-level CAPTURE
     listener and calls its closure-local open() (the export wrapper is bypassed).
     Our own document-level CAPTURE listener on the same node/phase still fires —
     `stopPropagation()` does not stop other listeners on the SAME node. */
  function bindTab() {
    document.addEventListener("click", function (e) {
      var t = e.target;
      var b = (t && t.closest) ? t.closest('.bm[data-p="cap"]') : null;
      if (!b) return;
      scheduleHydrate();
    }, true);
  }

  function bindPush() {
    var w = window.PF && window.PF.ws;
    if (w && typeof w.subscribe === "function") { try { w.subscribe(onPush); } catch (e) {} }
  }

  /* ── capture-pane click ownership (capture pane ONLY, never #popClip) ───── */
  function capPaneClick(e, t) {
    var cap = t.closest('[data-pane="cap"]');
    if (!cap) return false;

    var chip = t.closest(".chchip");
    if (chip) {
      var ch = chipChannel(chip);
      if (ch) {
        var on = !chip.classList.contains("on");
        chip.classList.toggle("on", on);
        setChannelRecording(ch, on);
      }
      return true;
    }
    if (t.closest("#alloff")) { allOff(); return true; }
    if (t.closest("#btnCap2")) { captureAll(); return true; }

    var open = t.closest("[data-clip]");
    if (open) { openSession(open.getAttribute("data-clip")); return true; }

    return false;
  }

  function onClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    /* The titlebar's "Capture all channels" button (#btnCap, outside the cap
       pane) had NO handler at all — palette.js only referenced it to flash it.
       The reported "Capture all button is non functional". Wire it here — the one
       document-level capture listener that already owns capture actions. */
    if (t.closest("#btnCap")) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      captureAll();
      return;
    }
    if (capPaneClick(e, t)) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
    }
  }

  function init() {
    if (state.bound) return;
    state.bound = true;
    document.addEventListener("click", onClick, true);
    bindRail();
    bindTab();
    bindPush();
  }

  window.PF = window.PF || {};
  window.PF.panels = window.PF.panels || {};
  window.PF.panels.capture = {
    init: init,
    captureAll: captureAll,
    loadChannels: loadChannels,
    loadLast5: loadLast5,
    allOff: allOff,
    setChannelRecording: setChannelRecording,
    hydrate: hydrate,
    openSession: openSession,
    CHANNELS: CHANNELS,
    GROUPS: GROUPS
  };
})();
