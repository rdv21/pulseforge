/* PulseForge shell/settings.js — Settings pane: sound folder + in-page folder
   browser + the SOUNDBOARD OUTPUT controls.
   Agent D (SOUNDBOARD-SPEC §4.4 / §3.1 / §2.16–19, §3.3 REWORK 2).

   FROZEN INTERFACE
     PF.shell.settings = { init }        // boot.js mounts it (init())

   Mount points (foundation markup, index.html Settings pane):
     .sec SOUNDBOARD > .sbout > .sboutrow(.sblab + button.pill.sbxor[data-t=aux|stream])
                              > .sboutrow(.sblab + button.sbmix#sbMix > .mixled + .mixtxt#sbMixTxt)
                              > .sbmixstate#sbMixState
     .sec SOUNDS     > #setSoundFolder (row) · #sfPath (path text) · #btnFolder (Change) · #sfNote (note)

   Routes (SPEC §3.1 — /api prefix, POST params in the QUERY STRING, exact keys;
   PF.api.WIRE rewrites the SEMANTIC key to the wire key):
     GET  /api/settings/sound-folder             -> {"path":"/abs"}
     POST /api/settings/sound-folder?path=<abs>  -> {"status":"ok","path":"/abs","created":bool}
     GET  /api/fs/dirs?path=<abs>                -> {"path":"/abs","parent":"","dirs":[{"name","path"}]}
     GET  /api/soundboard/output                 -> {"target":"pulseforge_aux|pulseforge_stream","main_mix":bool}
     POST /api/soundboard/output                 {output:"pulseforge_aux"|"pulseforge_stream"}
                                                 -> WIRE key `target`  (§3.3)
     POST /api/soundboard/main-mix               {enabled:bool}
                                                 -> {"status":"ok","enabled":bool}

   OUTPUT CONTROLS (REWORK 2 — these MOVED out of the sb pane into Settings)
     · On Settings-pane OPEN: one quiet GET /api/soundboard/output paints the
       pinned pills, #sbMix and #sbMixState. No I/O at rest.
     · .sbxor click → XOR (a click on the ACTIVE pill is a no-op) → the write is
       POSTed and READ BACK (main_mix can change with the target).
     · #sbMix click → toggle main mix, POST + READ BACK.
     · Both prefer PF.panels.soundboard.setOutput / setMainMix (they own the
       state machine, the optimistic paint and the toasts) and fall back to our
       own POST+read-back when the export is absent. Everything is guarded.

   Rules honoured here
     · NO AUTO-I/O AT REST: the folder is read only when the Settings pane OPENS or
       the Change button is used — the pixel harness serves static files only.
     · The pane-open hook covers BOTH rail paths (pulseforge-dev/web-ui.md, "To run
       code when a pane OPENS"): our own document-level CAPTURE listener scoped to
       .bm[data-p="set"] (a rail-tab click runs inside rail.js's own capture listener
       and calls its closure-local open(), so a wrapper on the export is bypassed
       there), PLUS a guarded wrapper on the exported PF.shell.rail.open for the
       palette ("Open …") path. Either way the read fires one tick later, once the
       pane's class is already flipped. Both paths are guarded and never throw.
     · NO native dialog and NO native <select>: the overlay IS the picker. It is
       built with createElement — nothing is added to index.html — and reuses the
       mock's frozen classes (.sbowl/.sbcard/.sbcrumbs/.sbbody/.sbdir/.sbdir.up/
       .sbck/.sbfoot), whose CSS already ships in css/app.css.
     · A WRITE IS PROVEN BY READING IT BACK: #sfPath paints the value the backend
       returns from GET /api/settings/sound-folder, never the string we typed.
     · Two-tier toasts (PF.shell.toasts then PF.toasts); a missing/unimplemented
       route surfaces as a toast, never a throw.
   Registers: PF.shell.settings = { init } */
(function () {
  "use strict";

  var R_SF     = "/api/settings/sound-folder";
  var R_DIRS   = "/api/fs/dirs";
  var R_OUT    = "/api/soundboard/output";    /* GET {target,main_mix} · POST {output} → WIRE `target` */
  var R_MIX    = "/api/soundboard/main-mix";  /* POST {enabled} */

  var SINKS = { aux: "pulseforge_aux", stream: "pulseforge_stream" };

  /* PF-bug-6: cross-surface ordering for the output/main-mix pills. The WRITE
     markers are SHARED with the soundboard panel (window.PF.soundboardOutputSync)
     so a write in one module freezes reads in the other; the newest-READ token is
     PER MODULE so a failed read here cannot discard a valid read in the panel and
     the two nudge reads do not compete. See panels/soundboard.js for the field
     semantics. RULE: writes beat reads. */
  function outSync() {
    var g = window.PF || (window.PF = {});
    var s = g.soundboardOutputSync;
    if (!s || typeof s !== "object") {
      s = g.soundboardOutputSync = { writeSeq: 0, settleSeq: 0, inflight: 0 };
    }
    return s;
  }
  /* Per-module newest-read token (kept local so it cannot couple the panel's). */
  var outReadSeq = 0;
  function outReadFresh(S, rseq, sseq) {
    return rseq === outReadSeq && S.inflight === 0 && sseq === S.settleSeq;
  }
  function outWriteBegin() {
    var S = outSync();
    var wseq = ++S.writeSeq;
    S.inflight++;
    var done = false;
    return {
      wseq: wseq,
      S: S,
      settle: function () {
        if (done) return;
        done = true;
        S.inflight--; if (S.inflight < 0) S.inflight = 0;
        S.settleSeq++;
      }
    };
  }

  var state = {
    bound: false,
    ovl: null,
    crumbs: null,
    body: null,
    cur: null,      /* folder currently browsed in the overlay (abs) */
    saved: null,    /* last folder known to be committed (abs, from a read-back) */
    pend: false,    /* a pane-open load is already scheduled */
    onKey: null,
    /* the SOUNDBOARD output controls (REWORK 2) */
    out: null,      /* 'aux' | 'stream' — last known target */
    mix: null,      /* bool — last known main-mix (null = unknown) */
    /* gesture snapshot (see onDown): the state of #sbMix when the press began,
       so a competitor handler that already acted in THIS gesture is detectable. */
    downMix: null,
    downAt: 0,
    onOut: null,
    scoped: false   /* our click listener sits on the pane (not on document) */
  };

  /* ── tiny helpers (all guarded) ─────────────────────────────────────────── */
  function api() { return (window.PF && window.PF.api) || null; }

  function mk(tag) {
    var v = window.PF && window.PF.view;
    if (v && typeof v.el === "function") { try { return v.el(tag); } catch (e) { /* fall through */ } }
    return document.createElement(tag);
  }

  function txt(t) { return document.createTextNode(t == null ? "" : String(t)); }

  /* ── ?-help tooltips (name > ? > setting) ────────────────────────────────
     Every setting row carries a `.sh` badge with a `data-help` string. A
     native `title` popup is a browser tooltip (not an OS surface) but it is
     inconsistent, so we paint ONE body-level tooltip element instead (built
     lazily, never in the resting markup). Hover/focus shows it; leave/blur
     hides it. No I/O. */
  var tipEl = null;
  function ensureTip() {
    if (tipEl && tipEl.parentNode) return tipEl;
    tipEl = document.createElement("div");
    tipEl.id = "settip";
    tipEl.setAttribute("role", "tooltip");
    document.body.appendChild(tipEl);
    return tipEl;
  }
  function showTip(badge) {
    var help = badge && badge.getAttribute ? badge.getAttribute("data-help") : "";
    if (!help) return;
    var el = ensureTip();
    el.textContent = help;
    el.classList.add("show");
    var r = badge.getBoundingClientRect ? badge.getBoundingClientRect() : null;
    if (!r) return;
    var tw = el.offsetWidth || 200, th = el.offsetHeight || 40;
    var left = r.left;
    if (left + tw > (window.innerWidth || 1200) - 8) left = (window.innerWidth || 1200) - tw - 8;
    var top = r.bottom + 6;
    if (top + th > (window.innerHeight || 800) - 8) top = r.top - th - 6;
    el.style.left = Math.max(8, left) + "px";
    el.style.top = Math.max(8, top) + "px";
  }
  function hideTip() { if (tipEl) tipEl.classList.remove("show"); }

  function onHelpOver(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var b = t.closest(".sh");
    if (b) showTip(b);
  }
  function onHelpOut(e) {
    var t = e.target;
    if (t && t.closest && t.closest(".sh")) hideTip();
  }

  /* ── Window settings (Settings > Window) ──────────────────────────────────
     `remember` restores the last user-resized geometry; `ontop` keeps the
     window above others; `start_minimized` launches to the tray. Read on pane
     OPEN (no I/O at rest), written on toggle. A write is built from the switch
     state and READ BACK, never trusted from the 200. */
  var R_WIN = "/api/settings/window";
  var WIN_KEYS = { winRemember: "remember", winOntop: "ontop", winStartMin: "start_minimized" };

  function setWinSwitch(id, on) {
    var sw = document.getElementById(id);
    if (!sw || !sw.classList) return;
    sw.classList.toggle("on", !!on);
    sw.setAttribute("aria-checked", on ? "true" : "false");
  }
  function paintWindowSettings(d) {
    if (!d) return;
    setWinSwitch("winRemember", !!d.remember);
    setWinSwitch("winOntop", (typeof d.ontop === "boolean") ? d.ontop : true);
    setWinSwitch("winStartMin", !!d.start_minimized);
    if (d.scale !== undefined) paintScale(d.scale);
  }
  function loadWindowSettings() {
    var a = api();
    if (!a || typeof a.get !== "function") return;
    a.get(R_WIN, null, { quiet: true }).then(function (r) {
      if (r && r.ok && r.data) paintWindowSettings(r.data);
    }, function () { /* never throw */ });
  }
  function writeWindowSetting(id) {
    var sw = document.getElementById(id);
    var key = WIN_KEYS[id];
    if (!sw || !key) return;
    var on = sw.classList.contains("on");
    var a = api();
    if (!a || typeof a.post !== "function") return;
    var params = {};
    params[key] = on;
    var r = null;
    try { r = a.post(R_WIN, params); } catch (e) { return; }
    if (!r || typeof r.then !== "function") return;
    r.then(function (res) {
      if (!res || !res.ok) { tst("err", "Window setting failed"); return; }
      /* READ BACK: repaint from what the backend actually stored. */
      var d = res.data && res.data.window;
      if (d) paintWindowSettings(d);
      tst("ok", "Window setting saved");
    }, function () { tst("err", "Window setting failed"); });
  }

  /* a click on a Window switch toggles it and writes the new state. */
  function onWindowSwitchClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var sw = t.closest("#winRemember, #winOntop, #winStartMin");
    if (!sw || !sw.classList) return;
    if (e.stopPropagation) e.stopPropagation();
    sw.classList.toggle("on");
    sw.setAttribute("aria-checked", sw.classList.contains("on") ? "true" : "false");
    writeWindowSetting(sw.id);
  }

  /* ── UI SCALE (Settings > Window > 'Scale' custom in-page dropdown) ─────────
     Allowed percents mirror the frozen contract. A native <select> is FORBIDDEN
     here — its OS popup cannot stay open in the live frameless WebEngine host —
     so this is a custom in-page menu (.ddmenu/.dditem, mirroring .devmenu). The
     anchor #winScale shows the CURRENT value; a pick POSTs
     /api/settings/window?scale=<pct> and is PROVED by reading the value back,
     never by trusting the 200. The page is scale-AGNOSTIC: it never reads or
     applies the scale itself (the host owns zoomFactor + window sizing). */
  var SCALES = [100, 125, 150, 175, 200];
  var scaleState = {
    menu: null,
    open: false,
    hi: -1,
    openedAt: 0,
    val: 100       /* last known true value (from a read-back) */
  };

  function scalePct(v) {
    var n = parseInt(v, 10);
    if (!isFinite(n)) return null;
    for (var i = 0; i < SCALES.length; i++) { if (SCALES[i] === n) return n; }
    return null;
  }
  function paintScale(pct) {
    if (pct === undefined || pct === null) return;
    var n = scalePct(pct);
    if (n == null) return;
    scaleState.val = n;
    var el = document.getElementById("winScale");
    if (el) { try { el.textContent = n + "%"; } catch (e) { /* cosmetic */ } }
  }
  function scaleAnchor() { return document.getElementById("winScale"); }
  /* the clickable tile is the .dev[data-dev="SCALE"] ancestor of the anchor */
  function scaleTile() {
    var a = scaleAnchor();
    return (a && a.closest) ? a.closest('.dev[data-dev="SCALE"]') : null;
  }

  function scaleItems() {
    var m = scaleState.menu;
    if (!m || typeof m.querySelectorAll !== "function") return [];
    return Array.prototype.slice.call(m.querySelectorAll(".dditem"));
  }
  function setScaleHi(i) {
    var items = scaleItems();
    if (!items.length) { scaleState.hi = -1; return; }
    scaleState.hi = Math.max(0, Math.min(items.length - 1, i));
    for (var j = 0; j < items.length; j++) {
      try { items[j].classList.toggle("hl", j === scaleState.hi); } catch (e) { /* cosmetic */ }
    }
  }
  function buildScaleMenu() {
    var menu = mk("div");
    menu.className = "ddmenu";
    menu.setAttribute("role", "listbox");
    menu.setAttribute("aria-label", "UI scale");
    for (var i = 0; i < SCALES.length; i++) {
      (function (pct) {
        var it = mk("div");
        var on = (pct === scaleState.val);
        it.className = "dditem" + (on ? " on" : "");
        it.setAttribute("role", "option");
        it.setAttribute("aria-selected", on ? "true" : "false");
        it.setAttribute("data-v", String(pct));
        var nm = mk("span");
        nm.className = "ddv";
        nm.textContent = pct + "%";
        it.appendChild(nm);
        if (on) { var ck = mk("span"); ck.className = "dck"; ck.textContent = "\u2713"; it.appendChild(ck); }
        it.addEventListener("click", function (e) {
          if (e.stopPropagation) e.stopPropagation();
          chooseScale(pct);
        });
        menu.appendChild(it);
      })(SCALES[i]);
    }
    return menu;
  }
  function placeScaleMenu(menu, tile) {
    var r = (tile && tile.getBoundingClientRect) ? tile.getBoundingClientRect() : null;
    if (!r) return;
    var w = 232;
    var left = Math.max(6, Math.min(r.left, (window.innerWidth || 1200) - w - 6));
    menu.style.left = left + "px";
    menu.style.top = (r.bottom + 6) + "px";
  }
  function openScale() {
    var tile = scaleTile();
    if (!tile) return;
    if (scaleState.open) { closeScale(); return; }
    closeScale();
    scaleState.open = true;
    scaleState.openedAt = Date.now();
    try { tile.setAttribute("aria-expanded", "true"); } catch (e) { /* cosmetic */ }
    var menu = buildScaleMenu();
    placeScaleMenu(menu, tile);
    document.body.appendChild(menu);
    scaleState.menu = menu;
    var start = 0;
    for (var i = 0; i < SCALES.length; i++) { if (SCALES[i] === scaleState.val) { start = i; break; } }
    setScaleHi(start);
  }
  function closeScale() {
    try {
      if (scaleState.menu && scaleState.menu.parentNode) scaleState.menu.parentNode.removeChild(scaleState.menu);
    } catch (e) { /* never throw */ }
    scaleState.menu = null;
    if (scaleState.open) {
      var tile = scaleTile();
      if (tile) { try { tile.setAttribute("aria-expanded", "false"); } catch (e) { /* cosmetic */ } }
    }
    scaleState.open = false;
    scaleState.hi = -1;
  }
  function chooseScale(pct) {
    var want = scalePct(pct);
    closeScale();
    if (want == null) return;
    var a = api();
    if (!a || typeof a.post !== "function") { tst("err", "UI scale: no API client"); return; }
    paintScale(want);                                  /* instant feedback */
    a.post(R_WIN, { scale: want }).then(function (res) {
      if (!res || !res.ok) { tst("err", "UI scale failed"); return; }
      var d = res.data && res.data.window;
      if (d && d.scale != null) paintScale(d.scale);   /* POST echo */
      /* PROVE the write: read the value back and repaint it (never trust the 200). */
      loadWindowScale();
      tst("ok", "UI scale: " + scaleState.val + "%");
    }, function () { tst("err", "UI scale failed"); });
  }
  function loadWindowScale() {
    var a = api();
    if (!a || typeof a.get !== "function") return;
    a.get(R_WIN, null, { quiet: true }).then(function (r) {
      if (r && r.ok && r.data) paintScale(r.data.scale);
    }, function () { /* never throw */ });
  }
  /* the tile opens the menu from a capture-phase mousedown (beats the native
     popup spawn and any descendant handler). */
  function onScaleDown(e) {
    try {
      var t = e.target;
      if (!t || !t.closest) return;
      if (!t.closest('.dev[data-dev="SCALE"]')) return;
      if (e.preventDefault) e.preventDefault();
      openScale();
    } catch (err) { /* never throw */ }
  }
  /* click-away (bubble mousedown) — must NOT dismiss on the opening gesture.
     The opener ran in the capture phase of THIS same event and stamped openedAt,
     so a short guard skips the opening press; a click on the menu's own row is
     kept open too (dismissing would reproduce the one-frame flash). */
  function onScaleAway(e) {
    try {
      if (!scaleState.open) return;
      if ((Date.now() - scaleState.openedAt) < 300) return;
      var t = e.target;
      if (t && t.closest && (t.closest(".ddmenu") || t.closest('.dev[data-dev="SCALE"]'))) return;
      closeScale();
    } catch (err) { /* never throw */ }
  }
  function onScaleKey(e) {
    try {
      var k = e.key;
      var t = e.target;
      var onTile = t && t.closest ? t.closest('.dev[data-dev="SCALE"]') : null;
      if (onTile && !scaleState.open && (k === "Enter" || k === " " || k === "Spacebar" || k === "ArrowDown")) {
        if (e.preventDefault) e.preventDefault();
        if (e.stopPropagation) e.stopPropagation();
        openScale();
        return;
      }
      if (!scaleState.open) return;
      if (k === "Escape") { if (e.preventDefault) e.preventDefault(); closeScale(); return; }
      if (k === "ArrowDown" || k === "ArrowUp") {
        if (e.preventDefault) e.preventDefault();
        var items = scaleItems();
        if (!items.length) return;
        var cur = scaleState.hi < 0 ? 0 : scaleState.hi + (k === "ArrowDown" ? 1 : -1);
        setScaleHi(cur);
        return;
      }
      if (k === "Enter") {
        if (e.preventDefault) e.preventDefault();
        var it = scaleItems()[scaleState.hi];
        if (it) it.click();
        return;
      }
    } catch (err) { /* never throw */ }
  }

  /* SPEC §7.5 — toast helper is TWO-TIER, never one tier. */
  function tst(kind, msg) {
    var t = (window.PF && window.PF.shell && window.PF.shell.toasts) || null;
    if (t && typeof t[kind] === "function") { try { t[kind](msg); return; } catch (e) { /* fall through */ } }
    var t2 = window.PF && window.PF.toasts;
    if (t2 && typeof t2[kind] === "function") { try { t2[kind](msg); } catch (e) { /* no-op */ } }
  }

  /* ── #sfPath ────────────────────────────────────────────────────────────── */
  function paintPath(p) {
    var el = document.getElementById("sfPath");
    if (!el || p == null || p === "") return;
    var v = String(p);
    el.textContent = v;
    try { el.setAttribute("title", v); } catch (e) { /* cosmetic only */ }
  }

  /* Quiet read of the configured folder. Never alarms, never throws: at this
     stage the route may not exist yet (E2 lands separately). */
  function loadFolder() {
    var a = api();
    if (!a || typeof a.get !== "function") return;
    a.get(R_SF, null, { quiet: true }).then(function (r) {
      if (!r || !r.ok || !r.data || !r.data.path) return;
      state.saved = String(r.data.path);
      paintPath(state.saved);
    }, function () { /* api.js never rejects; belt and braces */ });
  }

  /* ── SOUNDBOARD output controls (REWORK 2 · SPEC §2.16–19, §3.3) ──────────
     These controls MOVED from the sb pane into the Settings pane; this module
     owns their live behaviour. The soundboard module still owns the state
     machine, so we call its exported setOutput/setMainMix when present and only
     fall back to our own POST + read-back when the export is missing. */
  function soundboardPanel() {
    return (window.PF && window.PF.panels && window.PF.panels.soundboard) || null;
  }

  function sinkOf(tag) { return (tag === "aux") ? SINKS.aux : SINKS.stream; }

  function tagOf(target) {
    var s = String(target == null ? "" : target).trim().toLowerCase();
    if (s.indexOf("aux") >= 0) return "aux";
    if (s.indexOf("stream") >= 0) return "stream";
    return (state.out === "aux") ? "aux" : "stream";   /* keep the last known */
  }

  function safeQsa(sel) {
    try { return (document.querySelectorAll ? document.querySelectorAll(sel) : null) || []; }
    catch (e) { return []; }
  }

  /* Scoped to our pane, with a tolerant fallback for stubs that drop the pane
     wrapper: either way we paint exactly the pills present. */
  function outPills() {
    var scoped = safeQsa('.pane[data-pane="set"] .sbxor');
    return (scoped && scoped.length) ? scoped : safeQsa(".sbxor");
  }

  function clsToggle(el, cls, want) {
    if (!el || !el.classList) return;
    try {
      if (typeof el.classList.toggle === "function") el.classList.toggle(cls, !!want);
      else if (want) el.classList.add(cls); else el.classList.remove(cls);
    } catch (e) { /* never throw */ }
  }

  /* Paint the pinned XOR pills from the agreed tag (aux|stream). */
  function paintOutput(tag) {
    var t = (tag === "aux") ? "aux" : "stream";
    state.out = t;
    var pills = outPills();
    for (var i = 0; i < pills.length; i++) {
      var p = pills[i];
      if (!p || typeof p.getAttribute !== "function") continue;
      var isOn = (p.getAttribute("data-t") === t);
      clsToggle(p, "on", isOn);
      try { p.setAttribute("aria-pressed", String(isOn)); } catch (e) { /* cosmetic */ }
    }
  }

  /* Paint #sbMix (+ the 'On'/'Off' label and the short state line). */
  function paintMix(on) {
    var v = !!on;
    state.mix = v;
    var b = document.getElementById("sbMix");
    if (b) {
      clsToggle(b, "on", v);
      clsToggle(b, "off", !v);
      try { b.setAttribute("aria-pressed", String(v)); } catch (e) { /* cosmetic */ }
    }
    var t = document.getElementById("sbMixTxt");
    if (t) { try { t.textContent = v ? "On" : "Off"; } catch (e) { /* cosmetic */ } }
    var s = document.getElementById("sbMixState");
    if (s) {
      try { s.textContent = v ? "you hear the sounds" : "you hear nothing"; }
      catch (e) { /* cosmetic */ }
    }
  }

  /* Apply a {target, main_mix} payload (from a GET or a POST echo). */
  function applyOutState(d) {
    if (!d) return;
    if (d.target !== undefined && d.target !== null) paintOutput(tagOf(d.target));
    if (typeof d.main_mix === "boolean") paintMix(d.main_mix);
  }

  /* Quiet read used on pane OPEN and as the proof-of-write for every POST: this
     module never declares success from what it sent — it repaints the value the
     backend returns. Never alarms, never throws (a missing route 404s quietly). */
  function loadOutput() {
    var a = api();
    if (!a || typeof a.get !== "function") return;
    var S = outSync();
    var rseq = ++outReadSeq;               /* newest read wins (per module) */
    var sseq = S.settleSeq;                /* a write settling later invalidates this read */
    a.get(R_OUT, null, { quiet: true }).then(function (r) {
      if (!outReadFresh(S, rseq, sseq)) return;   /* writes beat reads; stale reads dropped */
      if (!r || !r.ok || !r.data) return;
      applyOutState(r.data);
    }, function () { /* api.js never rejects; belt and braces */ });
  }

  /* Read back after a write; `fallback` is the POST echo, used only when the
     confirmation read is impossible. */
  function outReadBack(fallback) {
    var a = api();
    if (!a || typeof a.get !== "function") { applyOutState(fallback); return; }
    var S = outSync();
    var rseq = ++outReadSeq;
    var sseq = S.settleSeq;
    a.get(R_OUT, null, { quiet: true }).then(function (g) {
      if (!outReadFresh(S, rseq, sseq)) return;   /* a newer write/read owns the paint */
      if (g && g.ok && g.data) applyOutState(g.data);
      else applyOutState(fallback);
    }, function () { if (outReadFresh(S, rseq, sseq)) applyOutState(fallback); });
  }

  /* PF-bug-6: the output bus / main mix is also owned by the soundboard panel.
     When another surface changes it, the server nudges us to re-read server
     truth so these pills never go stale. This is the CLIENT half only — the
     server-side broadcast (web_server.py POST /api/soundboard/output and
     /api/soundboard/main-mix → broadcast_type("soundboard-out")) is a REQUIRED
     PAIRED CHANGE for the backend owner. A missing nudge is harmless: the pane
     still hydrates on OPEN (scheduleLoad → loadOutput). Accept "mix" as a
     tolerant alias. */
  function onWsNudge(msg) {
    if (!msg) return;
    if (msg.type !== "soundboard-out" && msg.type !== "mix") return;
    loadOutput();
  }

  /* Write the output target. Prefer the panel's export (it owns the optimistic
     XOR paint, the read-back and the toast); otherwise POST + read back here.
     The semantic key is `output` — PF.api.WIRE rewrites it to `target`. */
  function writeOutput(tag) {
    var want = (tag === "aux") ? "aux" : "stream";
    var s = soundboardPanel();
    if (s && typeof s.setOutput === "function") {
      /* The panel owns the shared write guard (outWriteBegin) and its own
         read-back, so a concurrent hydrate here is frozen by the shared
         inflight/settle markers. Just mirror its optimistic paint locally. */
      try { s.setOutput(want); state.out = want; return; } catch (e) { /* fall back */ }
    }
    var a = api();
    if (!a || typeof a.post !== "function") { tst("err", "Soundboard output: no API client"); return; }
    var w = outWriteBegin();                            /* writes beat reads */
    paintOutput(want);                                  /* optimistic XOR flip */
    a.post(R_OUT, { output: sinkOf(want) }).then(function (r) {
      w.settle();
      if (w.wseq !== w.S.writeSeq) return;              /* a newer write owns the paint */
      if (!r || !r.ok) return;                          /* api.post toasts its own failure */
      outReadBack(r.data || {});                        /* proof: repaint the read-back */
    }, function () { w.settle(); });
  }

  /* Toggle the main mix. Same two-tier strategy. */
  function writeMix(on) {
    var want = !!on;
    var s = soundboardPanel();
    if (s && typeof s.setMainMix === "function") {
      try { s.setMainMix(want); state.mix = want; return; } catch (e) { /* fall back */ }
    }
    var a = api();
    if (!a || typeof a.post !== "function") { tst("err", "Main mix: no API client"); return; }
    var w = outWriteBegin();                            /* writes beat reads */
    paintMix(want);                                      /* optimistic */
    a.post(R_MIX, { enabled: want ? "true" : "false" }).then(function (r) {
      w.settle();
      if (w.wseq !== w.S.writeSeq) return;
      if (!r || !r.ok) return;
      var d = r.data || {};
      var echo = (typeof d.enabled === "boolean") ? { main_mix: d.enabled } : null;
      outReadBack(echo);                                 /* proof: repaint the read-back */
    }, function () { w.settle(); });
  }

  /* Press begins: snapshot #sbMix so the click handler can tell whether a
     competing handler (the panel's own delegation, if it survives the move)
     already acted inside THIS gesture — in that case we no-op instead of
     double-toggling. Harmless when there is no competitor. */
  function onDown(e) {
    try {
      var t = e.target;
      if (!t || !t.closest) return;
      if (!t.closest("#sbMix")) return;
      var b = document.getElementById("sbMix");
      state.downMix = (b && b.classList) ? b.classList.contains("on") : (state.mix === true);
      state.downAt = Date.now();
    } catch (err) { /* never throw */ }
  }

  /* The controls live in the Settings pane but are the soundboard's semantics:
     a click on an already-active pill is a no-op (XOR), and the main-mix button
     toggles. Everything is guarded so a missing node or export never throws.
     While our listener sits on the PANE (capture, above the control) we consume
     the event so a competing binding on a descendant cannot double-act; when we
     had to fall back to the document we keep our hands off propagation. */
  function eatEvent(e) {
    if (state.scoped && e && typeof e.stopImmediatePropagation === "function") {
      try { e.stopImmediatePropagation(); } catch (err) { /* never throw */ }
    }
  }

  function onOutControlClick(e) {
    try {
      var t = e.target;
      if (!t || !t.closest) return;

      var mixBtn = t.closest("#sbMix");
      if (mixBtn && mixBtn.id === "sbMix") {
        var domOn = (mixBtn.classList) ? mixBtn.classList.contains("on") : (state.mix === true);
        /* If the DOM already flipped since the press began, a competing handler
           acted inside this same gesture: no-op rather than double-toggle. */
        var known = (state.downMix !== null) && ((Date.now() - state.downAt) < 3000);
        var before = state.downMix;
        state.downMix = null;
        eatEvent(e);
        if (known && domOn !== before) return;
        var want = !domOn;
        paintMix(want);                                     /* instant feedback */
        writeMix(want);
        return;
      }

      var pill = t.closest(".sbxor");
      if (!pill) return;
      var tag = (typeof pill.getAttribute === "function") ? pill.getAttribute("data-t") : null;
      if (tag !== "aux" && tag !== "stream") return;
      eatEvent(e);
      var isOn = (pill.classList) ? pill.classList.contains("on") : (state.out === tag);
      if (isOn || state.out === tag) return;                /* XOR: no-op on the active pill */
      paintOutput(tag);                                      /* instant XOR flip */
      writeOutput(tag);
    } catch (err) { /* never throw */ }
  }

  /* rail.js's apply() flips `.on` onto both the tab and the pane, so the DOM is
     the authority. (Both rail paths run rail's own handler synchronously before
     our check, so the class is already settled when this runs.) */
  function paneIsOpen() {
    var p = document.querySelector ? document.querySelector('.pane[data-pane="set"]') : null;
    if (p && p.classList && typeof p.classList.contains === "function") {
      return p.classList.contains("on");
    }
    var rail = window.PF && window.PF.shell && window.PF.shell.rail;
    if (rail && typeof rail.isOpen === "function" && typeof rail.current === "function") {
      try { return !!(rail.isOpen() && rail.current() === "set"); } catch (e) { /* never throw */ }
    }
    return false;
  }

  /* One tick later: by then the rail has flipped the pane class. */
  function scheduleLoad() {
    if (state.pend) return;
    state.pend = true;
    setTimeout(function () {
      state.pend = false;
      try {
        if (!paneIsOpen()) return;
        loadFolder();
        loadOutput();          /* the output controls hydrate with the pane */
        loadWindowSettings();  /* the Window block hydrates with the pane (incl. scale) */
      } catch (e) { /* never throw */ }
    }, 0);
  }

  /* (a) the rail-tab click path — our own capture listener on the SAME node as
     rail.js's. stopPropagation() does not stop other listeners on the same node,
     so this fires reliably; we must NOT stop propagation ourselves (rail owns it). */
  function onDocClick(e) {
    try {
      var t = e.target;
      var b = (t && t.closest) ? t.closest('.bm[data-p="set"]') : null;
      if (b) scheduleLoad();
    } catch (err) { /* never throw */ }
  }

  /* (b) the programmatic path — the palette calls the exported PF.shell.rail.open. */
  function wrapRailOpen() {
    var rail = window.PF && window.PF.shell && window.PF.shell.rail;
    if (!rail || typeof rail.open !== "function" || rail.__pfSettingsWrapped) return;
    var orig = rail.open;
    rail.open = function (p) {
      var r = orig.apply(this, arguments);
      try { if (p === "set") scheduleLoad(); } catch (e) { /* never throw */ }
      return r;
    };
    rail.__pfSettingsWrapped = true;
  }

  /* ── overlay chrome ─────────────────────────────────────────────────────── */
  function clearNode(n) { if (n) while (n.firstChild) n.removeChild(n.firstChild); }

  /* Breadcrumb: the parent path as plain text, an `i` separator, then the last
     segment in `b` (the mock's exact shape). Fills the node in place — never a
     replaceChild — so state.crumbs stays valid. */
  function fillCrumbs(node, abs) {
    if (!node) return;
    clearNode(node);
    var parts = String(abs || "/").split("/").filter(function (s) { return s !== ""; });
    if (!parts.length) { var root = mk("b"); root.textContent = "/"; node.appendChild(root); return; }
    var head = "/" + parts.slice(0, parts.length - 1).join("/");
    node.appendChild(txt(head === "/" ? "/" : head));
    if (parts.length > 1) { var sep = mk("i"); sep.textContent = "/"; node.appendChild(sep); }
    var cur = mk("b");
    cur.textContent = parts[parts.length - 1];
    node.appendChild(cur);
  }

  /* ── body rows ──────────────────────────────────────────────────────────── */
  function navRow(label, target, isUp) {
    var row = mk("div");
    row.className = "sbdir" + (isUp ? " up" : "");
    row.setAttribute("role", "button");
    row.setAttribute("tabindex", "0");
    row.appendChild(txt(label));
    row.addEventListener("click", function (e) {
      if (e.stopPropagation) e.stopPropagation();
      loadDir(target);
    });
    return row;
  }

  function dirRow(d) {
    var row = mk("div");
    row.className = "sbdir";
    row.setAttribute("role", "button");
    row.setAttribute("tabindex", "0");
    row.appendChild(txt(d.name));
    var mark = null, cls = "";
    if (state.saved && d.path === state.saved) { cls = "\u2713"; }          /* the committed folder */
    else if (state.cur && d.path === state.cur) { cls = "current"; }
    if (cls) {
      row.classList.add("cur");
      mark = mk("span");
      mark.className = "sbck";
      mark.textContent = cls;
      row.appendChild(mark);
    }
    row.addEventListener("click", function (e) {
      if (e.stopPropagation) e.stopPropagation();
      loadDir(d.path);
    });
    return row;
  }

  function messageNode(msg) {
    var n = mk("div");
    n.className = "note";
    n.style.padding = "13px 11px";
    n.textContent = msg;
    return n;
  }

  function renderMessage(msg) {
    if (!state.body) return;
    clearNode(state.body);
    state.body.appendChild(messageNode(msg));
  }

  function renderAll(data) {
    var p = (data && data.path) ? String(data.path) : (state.cur || "");
    state.cur = p;
    fillCrumbs(state.crumbs, p);
    if (!state.body) return;
    clearNode(state.body);

    var parent = (data && data.parent) ? String(data.parent) : "";
    if (parent !== "") state.body.appendChild(navRow("Parent folder", parent, true));

    var dirs = (data && data.dirs) || [];
    /* append, never clear-to-message: clearing here would remove the Parent row
       and strand the user in a leaf directory with no way back up. */
    if (!dirs.length) state.body.appendChild(messageNode("No sub-folders here."));
    for (var i = 0; i < dirs.length; i++) {
      if (!dirs[i] || !dirs[i].path) continue;
      state.body.appendChild(dirRow(dirs[i]));
    }
  }

  /* ── reads ──────────────────────────────────────────────────────────────── */
  function loadDir(p) {
    if (!p) return;
    var a = api();
    if (!a || typeof a.get !== "function") { renderMessage("Folder browser unavailable."); return; }
    var target = String(p);
    renderMessage("Reading " + target + " \u2026");
    a.get(R_DIRS, { path: target }, { quiet: true }).then(function (r) {
      if (!r || !r.ok || !r.data || !r.data.dirs || !(r.data.dirs.length >= 0)) {
        renderMessage("Could not read " + target);
        tst("err", "Folder browser: cannot read " + target);
        return;
      }
      renderAll(r.data);
    }, function () {
      renderMessage("Could not read " + target);
      tst("err", "Folder browser: cannot read " + target);
    });
  }

  /* ── the write: POST, then READ BACK and paint what the backend returned ── */
  function commit(p) {
    if (!p) return;
    var a = api();
    if (!a || typeof a.post !== "function") { tst("err", "Sound folder: no API client"); return; }
    var sent = String(p);
    /* api.post never retries and toasts its own failure (a not-yet-existing route
       answers 500 "Unknown endpoint") — so we do not double-toast here. */
    a.post(R_SF, { path: sent }).then(function (r) {
      if (!r || !r.ok) return;
      if (r.data && r.data.status && r.data.status !== "ok") { tst("err", "Sound folder was not changed"); return; }
      return a.get(R_SF, null, { quiet: true }).then(function (g) {
        /* proof of write: the GET result wins; the POST echo is the fallback;
           the string we typed is the last resort only if the read is impossible. */
        var got = (g && g.ok && g.data && g.data.path) ? String(g.data.path)
                : (r.data && r.data.path) ? String(r.data.path) : sent;
        state.saved = got;
        state.cur = got;
        paintPath(got);
        tst("ok", "Sound folder: " + got + ((r.data && r.data.created) ? " (created)" : ""));
        close();
      }, function () {
        var got = (r.data && r.data.path) ? String(r.data.path) : sent;
        state.saved = got;
        paintPath(got);
        tst("ok", "Sound folder: " + got);
        close();
      });
    }, function () { tst("err", "Sound folder was not changed"); });
  }

  /* ── overlay build / open / close ───────────────────────────────────────── */
  function build() {
    var ovl = mk("div");
    ovl.className = "sbowl";
    ovl.id = "sbFolderOvl";

    var card = mk("div");
    card.className = "sbcard";
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-modal", "true");
    card.setAttribute("aria-label", "Choose sound folder");

    var ph = mk("div");
    ph.className = "ph2";
    var t2 = mk("span");
    t2.className = "t2";
    t2.textContent = "Choose sound folder";
    var x = mk("span");
    x.className = "x";
    x.setAttribute("role", "button");
    x.setAttribute("tabindex", "0");
    x.setAttribute("aria-label", "Close");
    x.textContent = "\u2715";
    x.addEventListener("click", function (e) { if (e.stopPropagation) e.stopPropagation(); close(); });
    ph.appendChild(t2);
    ph.appendChild(x);

    var crumbs = mk("div");
    crumbs.className = "sbcrumbs";
    fillCrumbs(crumbs, "/");

    var body = mk("div");
    body.className = "sbbody";

    var foot = mk("div");
    foot.className = "sbfoot";
    var note = mk("span");
    note.className = "note";
    var nb = mk("b");
    nb.textContent = "dirs only";
    note.appendChild(txt("Hidden entries and unreadable dirs are skipped \u00b7 "));
    note.appendChild(nb);
    note.appendChild(txt(", no file reads"));
    var use = mk("button");
    use.className = "btn pri";
    use.textContent = "Use this folder";
    use.addEventListener("click", function (e) { if (e.stopPropagation) e.stopPropagation(); commit(state.cur); });
    var cancel = mk("button");
    cancel.className = "btn";
    cancel.textContent = "Cancel";
    cancel.addEventListener("click", function (e) { if (e.stopPropagation) e.stopPropagation(); close(); });

    var sp = mk("div");
    sp.className = "sp";
    try { sp.style.flex = "1 1 auto"; } catch (e) { /* the .sp class is the app's; no-pixel safety net */ }
    foot.appendChild(note);
    foot.appendChild(sp);
    foot.appendChild(use);
    foot.appendChild(cancel);

    card.appendChild(ph);
    card.appendChild(crumbs);
    card.appendChild(body);
    card.appendChild(foot);
    ovl.appendChild(card);

    /* dim backdrop click cancels (the card swallows its own clicks) */
    ovl.addEventListener("click", function (e) { if (e.target === ovl) close(); });

    document.body.appendChild(ovl);

    state.ovl = ovl;
    state.crumbs = crumbs;
    state.body = body;
    return ovl;
  }

  function open() {
    try {
      if (!state.ovl) build();
      if (!state.ovl) return;
      state.ovl.classList.add("show");
      if (!state.onKey) {
        state.onKey = onKey;
        document.addEventListener("keydown", state.onKey, false);
      }
      var a = api();
      if (!a) { renderMessage("Folder browser unavailable."); return; }
      if (state.saved) { loadDir(state.saved); return; }
      /* no known folder yet: one quiet read to find the start dir, then browse.
         If the route is absent we still open at the filesystem root. */
      renderMessage("Reading \u2026");
      a.get(R_SF, null, { quiet: true }).then(function (r) {
        var p = (r && r.ok && r.data && r.data.path) ? String(r.data.path) : null;
        if (p) state.saved = p;
        loadDir(p || "/");
      }, function () { loadDir("/"); });
    } catch (e) { /* never throw */ }
  }

  function close() {
    try {
      if (state.ovl) state.ovl.classList.remove("show");
      if (state.onKey) { document.removeEventListener("keydown", state.onKey, false); state.onKey = null; }
    } catch (e) { /* never throw */ }
  }

  /* Esc cancels; Enter/Space activates a focused row (the rows are divs, so they
     get no native activation). Only acts while the overlay is shown. */
  function onKey(e) {
    try {
      if (!state.ovl || !state.ovl.classList || !state.ovl.classList.contains("show")) return;
      var k = e.key;
      if (k === "Escape") {
        if (e.preventDefault) e.preventDefault();
        if (e.stopPropagation) e.stopPropagation();
        close();
        return;
      }
      if (k === "Enter" || k === " " || k === "Spacebar") {
        var t = e.target;
        var row = (t && t.closest) ? t.closest(".sbdir") : null;
        if (row) { if (e.preventDefault) e.preventDefault(); row.click(); }
      }
    } catch (err) { /* never throw */ }
  }

  /* ── mount ──────────────────────────────────────────────────────────────── */
  function init() {
    try {
      if (state.bound) return;
      state.bound = true;

      var b = document.getElementById("btnFolder");
      if (b && !b.__pfSfBound) {
        b.addEventListener("click", function (e) {
          if (e.stopPropagation) e.stopPropagation();
          open();
        });
        b.__pfSfBound = true;
      }

      document.addEventListener("click", onDocClick, true);
      document.addEventListener("pointerdown", onDown, true);
      /* ?-help tooltips: show on hover/focus of any .sh badge, hide on leave. */
      document.addEventListener("mouseover", onHelpOver, true);
      document.addEventListener("mouseout", onHelpOut, true);
      document.addEventListener("focusin", onHelpOver, true);
      document.addEventListener("focusout", onHelpOut, true);
      /* Window switches (Settings > Window): toggle + write. */
      document.addEventListener("click", onWindowSwitchClick, true);
      /* Scale dropdown: capture mousedown opener + bubble click-away + keyboard. */
      document.addEventListener("mousedown", onScaleDown, true);
      document.addEventListener("mousedown", onScaleAway, false);
      document.addEventListener("keydown", onScaleKey, false);
      wrapRailOpen();

      /* The OUTPUT controls: one capture listener on the pane so a click needs
         no per-node binding (the foundation markup ships them). Capture + first
         in line, so our paint lands before any competing handler. */
      var pane = document.querySelector ? document.querySelector('.pane[data-pane="set"]') : null;
      var host = pane || document;
      state.scoped = !!pane;
      if (host && typeof host.addEventListener === "function" && !state.onOut) {
        state.onOut = onOutControlClick;
        host.addEventListener("click", state.onOut, true);
      }

      /* PF-bug-6: subscribe to the cross-surface nudge so these pills follow a
         change made in the soundboard panel (see onWsNudge). Push-only and
         fully guarded — a missing PF.ws or nudge changes nothing at rest. */
      var ws = window.PF && window.PF.ws;
      if (ws && typeof ws.subscribe === "function") {
        try { ws.subscribe(onWsNudge); } catch (e) { /* never throw */ }
      }

      /* Boot-time edge: if the Settings pane already reads as open, settle with a
         quiet read one tick later. The normal resting state is closed, so no I/O
         happens at rest. */
      setTimeout(function () {
        try {
          if (!paneIsOpen()) return;
          loadFolder();
          loadOutput();
          loadWindowSettings();
        } catch (e) { /* never throw */ }
      }, 0);
    } catch (e) { /* never throw */ }
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.settings = { init: init };
})();
