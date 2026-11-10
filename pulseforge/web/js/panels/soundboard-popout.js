/* PulseForge panels/soundboard-popout.js — Agent B (SOUNDBOARD-POPOUT-SPEC.md §4.2)

   THE POP-OUT WINDOW SURFACE. The host (`pulseforge/ui_host.py`) creates a REAL,
   separate OS window loading `<base>?popout=1#sb`; `html[data-popout]` hides
   `#app` and `.pop.show` fills the window. This module shows `#popSb` only when
   `location.hash === "#sb"` — the same pattern as editors/clip.js on `#clip`.

   It owns:
     • the BOARD (3x3 pads) — filled pad = play on click; empty pad = long-press
       (>= 650 ms, cancelled on move) -> PF.soundBrowser.open({page,index})
     • the page NAV (`‹ name ›`, N of M · x/9 slots, rename, gated delete, add)
     • the PAGES RAIL (the NEW part): one row per page = grip · name · clip count ·
       ✕. CLICK a row switches page; DRAG THE GRIP reorders (pointer events, NOT
       HTML5 DnD — SPEC §6.8).
     • the DOCK (master vol, Stop all, Close) + the pop-out ✕ semantics.

   FROZEN INTERFACE (SPEC §4.2):
     PF.soundboardPopout.mount(rootEl)   // render + wire into #popSb (idempotent)
     PF.soundboardPopout.refresh()       // re-read tabs + the current page, repaint

   HARD RULES
     • NO AUTO-I/O AT REST. Nothing is fetched at load; `init()` with a hash that
       is not `#sb` touches NO DOM and NO wire. Every read is a gesture, a WS
       nudge or a window focus.
     • POST params in the QUERY STRING; the param NAMES are the handler's exact
       wire names, and PF.api.WIRE is the only encoder (we pass SEMANTIC keys).
     • Every write is proved by READING IT BACK (tabs / slots / master volume).
     • Toast helper is two-tier (PF.shell.toasts -> PF.toasts). No native <select>.
     • A drag must NOT also fire a click (movement threshold, SPEC §6.6).
     • Everything is guarded; nothing throws.

   ROUTES (SPEC §3; semantic key -> WIRE key via core/api.js)
     GET  /api/soundboard/tabs                        ->
     GET  /api/soundboard/slots                       page
     POST /api/soundboard/play                        page,index
     POST /api/soundboard/clear                       page,index
     POST /api/soundboard/tab/add                     ->
     POST /api/soundboard/tab/delete                  index
     POST /api/soundboard/tab/rename                  index,name
     POST /api/soundboard/tab/move                    from,to      (Agent C)
     POST /api/soundboard/master-volume               value -> wire `volume`
     POST /api/soundboard/stop-all                    ->

   SYNC (SPEC §3.3): PF.ws.subscribe(fn) -> {"type":"tabs"} re-reads tabs;
   {"type":"soundboard"} feeds PF.soundAurora.sync(data.playing) AND reflects
   `.play` on this surface's own pads (a separate page instance). Window focus
   re-reads tabs too.

   SHARED RENDERER: the pads are built with PF.panels.soundboard.padHTML /
   padClass (Agent A, SPEC §4.1) when present; otherwise an IDENTICAL local
   fallback is used so the pop-out cannot drift (see PAD_FALLBACK below).

   PLACEMENT / EDIT (CLIP-EDITOR-SPEC §2.21–2.22, §4.4 — the hidden-grid seam):
   this window renders into `#sbpPads` while panels/soundboard.js renders the
   main window's `#sbSlides`. ALL placement / ✎ / overwrite BEHAVIOUR is owned
   by panels/soundboard.js (the ONE writer `placeAt`, the arm `armPlacement`,
   the ✎ `openClipAt`); this surface only DELEGATES each gesture to those frozen
   entry points, so a gesture can never POST twice. It also hands its slot read
   to the shared cache (`loadSlots(page, data)`) and stamps each filled pad with
   the clip's identity atoms, so the shared owner resolves the live surface
   instead of the hidden one.

   Registers: PF.soundboardPopout = { init, mount, show, close, refresh,
     applyHash, onMessage, PAGE_SIZE, MIN_PAGES, MAX_PAGES, HOLD_MS } */
(function () {
  "use strict";

  var PF = window.PF = window.PF || {};

  var HASH = "sb";             /* index.html#sb  ->  #popSb (mirrors clip.js) */
  var PAGE_SIZE = 9;           /* 3x3 (§2.21) */
  var HOLD_MS = 400;           /* empty-pad long press (§2.3) — snappy, still deliberate */
  var MOVE_PX = 8;             /* movement that cancels a long press */
  var DRAG_PX = 5;             /* movement that counts as a drag (not a click) */
  var MIN_PAGES = 3;           /* backend floor */
  var MAX_PAGES = 16;          /* UI ceiling */
  var NAME_MAX = 24;           /* backend MAX_TAB_NAME_LEN */

  var R = {
    TABS:      "/api/soundboard/tabs",
    SLOTS:     "/api/soundboard/slots",
    PLAY:      "/api/soundboard/play",
    CLEAR:     "/api/soundboard/clear",
    TAB_ADD:   "/api/soundboard/tab/add",
    TAB_DEL:   "/api/soundboard/tab/delete",
    TAB_REN:   "/api/soundboard/tab/rename",
    TAB_MOVE:  "/api/soundboard/tab/move",
    MASTER:    "/api/soundboard/master-volume",
    STOP:      "/api/soundboard/stop-all"
  };

  var state = {
    root: null,
    mounted: false,
    hashBound: false,
    page: 0,            /* active page index */
    tabs: null,         /* [{name}] — null => the 3-page floor default */
    slots: {},          /* page -> [9 view-models] */
    playing: {},        /* "page:index" -> true */
    press: null,        /* {pad,page,index,x,y,timer} pending long press */
    reorder: null,      /* {origin,from,moved,startX,startY} rail drag */
    moved: 0,           /* px moved in the last gesture (suppresses the click) */
    swallowUntil: 0,    /* ms deadline: the click after a matured overwrite press */
    rename: null        /* {input,span} while the inline field is open */
  };

  /* ── defensive access (a missing module is never an exception) ──────────── */
  function toasts() {
    return (PF.shell && PF.shell.toasts) || PF.toasts || null;
  }
  /* Two-tier, exactly like core/api.js `toastErr`: `PF.shell.toasts` exposes
     only { init, show }; the typed surface { ok, info, err } lives on
     `PF.toasts`. Resolving only the first makes every toast a silent no-op. */
  function tst(kind, msg) {
    var t = toasts();
    if (t && typeof t[kind] === "function") { try { t[kind](msg); return; } catch (e) {} }
    var t2 = PF.toasts;
    if (t2 && typeof t2[kind] === "function") { try { t2[kind](msg); } catch (e) {} }
  }
  function err(m) { tst("err", m); }
  function ok(m) { tst("ok", m); }
  function info(m) { tst("info", m); }

  function api() { return PF.api; }
  function browser() { return PF.soundBrowser; }
  function shared() {
    var p = PF.panels;
    return (p && p.soundboard) ? p.soundboard : null;
  }
  function byId(id) { try { return document.getElementById(id); } catch (e) { return null; } }
  function qs(sel, root) { try { return (root || document).querySelector(sel); } catch (e) { return null; } }
  function qsa(sel, root) { try { return (root || document).querySelectorAll(sel); } catch (e) { return []; } }

  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function intOf(v, d) { var n = parseInt(v, 10); return isFinite(n) ? n : d; }
  function key(p, i) { return p + ":" + i; }
  function seed(page, index) { return (-(index * 1.7 + page * 0.9)).toFixed(1) + "s"; }

  /* ── wire (query string only; PF.api.WIRE rewrites the KEY, never the value) */
  function getR(path, params) {
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    /* quiet: a read failure must never toast or disturb the resting view
       (the pixel harness serves static files only). */
    try { return a.get(path, params, { quiet: true }); } catch (e) { return null; }
  }
  function postR(path, params) {
    var a = api();
    if (!a || typeof a.post !== "function") return null;
    try { return a.post(path, params); } catch (e) { return null; }
  }
  /* Read: settle silently. */
  function read(r, onOk) {
    if (!r || typeof r.then !== "function") return null;
    return r.then(function (res) {
      if (res && res.ok && onOk) { try { onOk(res); } catch (e) {} }
    }, function () {});
  }
  /* Write: toast on failure (tag), optional onFail. */
  function write(r, onOk, onFail, tag) {
    var fail = function (res) {
      if (onFail) { try { onFail(res); } catch (e) {} }
      if (tag) err(tag + " failed (" + ((res && res.status) || "network") + ")");
    };
    if (!r || typeof r.then !== "function") { fail(null); return null; }
    return r.then(function (res) {
      if (res && res.ok) {
        if (onOk) { try { onOk(res); } catch (e) { if (tag) err(tag + " render failed"); } }
      } else fail(res);
    }, function () { fail(null); });
  }

  /* ── page model ─────────────────────────────────────────────────────────── */
  function defaultTabs() {
    /* the resting view mirrors the foundation markup in index.html ("1 of 3") */
    return [{ name: "Page 1" }, { name: "Page 2" }, { name: "Page 3" }];
  }
  function normTabs(raw) {
    var out = [];
    if (!raw || !raw.length) return out;
    for (var i = 0; i < raw.length; i++) {
      var e = raw[i];
      if (typeof e === "string") out.push({ name: e });
      else if (e && typeof e === "object") out.push({ name: e.name || e.title || ("Page " + (i + 1)) });
      else out.push({ name: "Page " + (i + 1) });
    }
    return out;
  }
  function tabsList() { return (state.tabs && state.tabs.length) ? state.tabs : defaultTabs(); }
  function pageCount() { return tabsList().length; }
  function pageName(i) {
    var t = tabsList()[i];
    var n = t && (t.name || t.title);
    return n || ("Page " + (i + 1));
  }
  function indexOfName(name) {
    var tabs = tabsList();
    for (var i = 0; i < tabs.length; i++) if (pageName(i) === name) return i;
    return -1;
  }
  function clipCount(p) {
    var s = state.slots[p];
    if (!s) {
      /* not loaded yet: fall back to the per-page counts from the tabs read so
         a rail row is never a bare dash for a page the user has not visited. */
      var c = state.counts && state.counts[p];
      return (typeof c === "number") ? c : null;
    }
    var n = 0;
    for (var i = 0; i < s.length; i++) if (s[i] && s[i].set) n++;
    return n;
  }
  function toSlots(json) {
    var m = PF.models;
    if (m && typeof m.slots === "function") { try { return m.slots(json || {}); } catch (e) {} }
    var raw = (json && json.slots) || [];
    var out = [];
    for (var i = 0; i < raw.length; i++) {
      var s = raw[i] || {};
      var name = s.name || "";
      out.push({ name: name, path: s.file_path || "", volume: 1, set: !!name });
    }
    return out;
  }

  /* ── pads ───────────────────────────────────────────────────────────────── */
  /* PAD_FALLBACK — byte-identical to panels/soundboard.js `padEl()` innerHTML
     (Agent A's SPEC §4.1 extraction is not landed yet, so this is the local
     mirror; when `padHTML`/`padClass` appear they take over automatically). */
  function fallbackPadHTML(index, slot, playing) {
    var set = !!(slot && slot.set);
    var h = "";
    if (playing) h += '<div class="aurora-host" aria-hidden="true"><i></i><i></i><i></i><i></i></div>';
    if (set) {
      h += '<div class="ripple"></div>'
        +  '<span class="pk mono">' + (index + 1) + "</span>"
        +  '<span class="ph"><span title="Edit name (Clip Editor owns editing)">\u270e</span>'
        +  '<span title="Clear slot">\u2715</span></span>'
        +  '<span class="pn">' + esc(slot.name) + "</span>";
    } else {
      h += '<span class="pk mono">' + (index + 1) + "</span>"
        +  '<span class="padd"><span class="padk" aria-hidden="true"></span>Press &amp; hold</span>';
    }
    return h;
  }
  function padClassFor(slot, playing) {
    var sb = shared();
    if (sb && typeof sb.padClass === "function") {
      try { var c = sb.padClass(slot, playing); if (c) return String(c); } catch (e) {}
    }
    return "pad" + ((slot && slot.set) ? " set" : "") + (playing ? " play" : "");
  }
  function padInner(page, index, slot, playing) {
    var sb = shared();
    if (sb && typeof sb.padHTML === "function") {
      try { var h = sb.padHTML(page, index, slot, playing); if (h != null) return String(h); } catch (e) {}
    }
    return fallbackPadHTML(index, slot, playing);
  }
  function padOuter(page, index, slot, playing) {
    /* SLOT IDENTITY ATOMS — the same atoms panels/soundboard.js writes in
       `padEl`. A filled pad CARRIES the clip it stands for, so the shared
       owner can resolve ✎ (openClipAt) on THIS surface even though this page
       instance never hydrates the wing's `state.slots` (the hidden-grid seam,
       MAJOR-3). Empty pads carry no clip identity. */
    var atoms = "";
    if (slot && slot.set) {
      if (slot.id) atoms += ' data-id="' + esc(slot.id) + '"';
      if (slot.path) atoms += ' data-path="' + esc(slot.path) + '"';
      if (slot.name) atoms += ' data-name="' + esc(slot.name) + '"';
    }
    return '<div class="' + padClassFor(slot, playing) + '"'
      + atoms
      + ' data-page="' + page + '" data-index="' + index + '"'
      + ' style="--sd:' + seed(page, index) + '">'
      + padInner(page, index, slot, playing) + "</div>";
  }
  function isSet(pad) { return !!(pad && pad.classList && pad.classList.contains("set")); }

  function ensureAuroraHost(pad) {
    if (!pad) return;
    if (qs(".aurora-host", pad)) return;
    var host = document.createElement("div");
    host.className = "aurora-host";
    host.setAttribute("aria-hidden", "true");
    host.innerHTML = "<i></i><i></i><i></i><i></i>";
    try {
      if (pad.insertBefore) pad.insertBefore(host, pad.firstChild || null);
      else pad.appendChild(host);
    } catch (e) {}
  }

  function pads() { return qsa("#sbpPads .pad", state.root || document); }
  function padAt(page, index) {
    return qs('#sbpPads .pad[data-page="' + page + '"][data-index="' + index + '"]', state.root || document);
  }

  /* ── paint (cache only — never a read) ─────────────────────────────────── */
  /* Re-apply the ADDITIVE `.place` drop-target state to THIS surface's pads
     after a repaint: a fresh innerHTML loses the class the soundboard module
     painted at arm time. Armed/not-armed is read from the shared module, which
     OWNS placement — so nothing carries `.place` unless a placement is armed
     and the RESTING render (which the pixel gate freezes) is untouched. */
  function paintPlaceLocal() {
    var sbs = shared();
    var armed = !!(sbs && typeof sbs.placementState === "function" && sbs.placementState());
    var list = pads();
    for (var i = 0; i < list.length; i++) {
      var pad = list[i];
      if (!pad || !pad.classList) continue;
      var want = armed && !isSet(pad);          /* only EMPTY pads are drop targets */
      pad.classList.toggle("place", want);
      if (!pad.setAttribute) continue;
      if (want) pad.setAttribute("aria-label", "Place the clip on pad " + (intOf(pad.getAttribute("data-index"), 0) + 1));
      else pad.removeAttribute("aria-label");
    }
  }

  function paintNav() {
    var nm = byId("sbpName");
    if (nm && !state.rename) nm.textContent = pageName(state.page);
    var sub = byId("sbpSub");
    if (sub) {
      var txt = (state.page + 1) + " of " + pageCount();
      var c = clipCount(state.page);
      if (c != null) txt += " \u00b7 " + c + "/9 slots";
      sub.textContent = txt;
    }
    /* the tools row carries ONLY rename in the pop-out — add/delete live in the
       PAGES rail (per-row ✕ and “New page”), so there is no second control
       surface to keep in sync here (§ REWORK 3). */
  }

  function paintBoard() {
    var host = byId("sbpPads");
    if (!host) return;
    var page = state.page;
    var slots = state.slots[page] || [];
    var h = "";
    for (var i = 0; i < PAGE_SIZE; i++) {
      h += padOuter(page, i, slots[i] || null, !!state.playing[key(page, i)]);
    }
    host.innerHTML = h;
    paintPlaceLocal();                /* survive a repaint while placement is armed */
  }

  function countLabel(p) {
    var c = clipCount(p);
    return (c == null) ? "\u2013" : String(c);
  }

  function paintRail() {
    var host = byId("sbpRail");
    if (!host) return;
    var tabs = tabsList();
    var h = "";
    for (var i = 0; i < tabs.length; i++) {
      var nm = esc(pageName(i));
      var on = (i === state.page) ? " on" : "";
      var dragging = (state.reorder && state.reorder.from === i) ? " dragging" : "";
      h += '<div class="sbp-ritem' + on + dragging + '" data-i="' + i + '">'
        +  '<span class="sbp-handle" data-h="' + i + '" role="button" tabindex="0"'
        +    ' title="Drag to reorder" aria-label="Reorder ' + nm + '">'
        +    "<i></i><i></i><i></i></span>"
        +  '<span class="sbp-rn">' + nm + "</span>"
        +  '<span class="sbp-cnt mono">' + countLabel(i) + "</span>"
        +  '<span class="sbp-rx" data-x="' + i + '" role="button" tabindex="0"'
        +    ' title="Delete page" aria-label="Delete ' + nm + '">\u2715</span>'
        +  "</div>";
    }
    host.innerHTML = h;
    var c = byId("sbpCount");
    if (c) c.textContent = String(tabs.length);
  }

  function paintState() {
    var el = byId("sbpState");
    if (!el) return;
    var n = 0;
    for (var k in state.playing) if (Object.prototype.hasOwnProperty.call(state.playing, k)) n++;
    el.textContent = n ? (n + " playing") : "stopped";
  }

  function paintPlaying(list) {
    var want = {};
    if (list && list.length) {
      for (var i = 0; i < list.length; i++) {
        var it = list[i];
        if (!it) continue;
        var p = parseInt(it.page, 10), ix = parseInt(it.index, 10);
        if (!isFinite(p) || !isFinite(ix) || ix < 0) continue;
        want[key(p, ix)] = true;
      }
    }
    state.playing = want;
    var list2 = pads();
    for (var k = 0; k < list2.length; k++) {
      var pad = list2[k];
      if (!pad || !pad.classList) continue;
      var kk = key(intOf(pad.getAttribute("data-page"), -1), intOf(pad.getAttribute("data-index"), -1));
      if (want[kk]) { ensureAuroraHost(pad); pad.classList.add("play"); }
      else pad.classList.remove("play");
    }
    paintState();
  }

  function markPlaying(page, index, on) {
    var k = key(page, index);
    if (on) state.playing[k] = true; else delete state.playing[k];
    var pad = padAt(page, index);
    if (pad) {
      if (on) { ensureAuroraHost(pad); pad.classList.add("play"); }
      else pad.classList.remove("play");
    }
    paintState();
  }

  function paintAll() {
    paintNav();
    paintBoard();
    paintRail();
    paintPlaying(state.playing);
  }

  /* ── reads (gesture / nudge / focus only) ───────────────────────────────── */
  function readTabs(onDone) {
    return read(getR(R.TABS), function (res) {
      var d = res.data || {};
      var t = normTabs(d.tabs);
      if (t.length) state.tabs = t;
      /* per-page clip counts from the SAME read, so every rail row can show its
         count without loading all 16 pages' slots (additive backend field). */
      if (Array.isArray(d.counts)) state.counts = d.counts.slice();
      /* keep the current page if it still exists */
      var n = pageCount();
      if (state.page > n - 1) state.page = Math.max(0, n - 1);
      paintNav();
      paintRail();
      if (onDone) { try { onDone(); } catch (e) {} }
    });
  }

  function readSlots(page) {
    var p = intOf(page, state.page);
    if (p < 0 || p >= pageCount()) p = state.page;
    return read(getR(R.SLOTS, { page: p }), function (res) {
      var data = res.data || {};
      state.slots[p] = toSlots(data);
      /* FEED THE SHARED CACHE (no second wire call): the shared module owns
         `state.slots` for the placement / ✎ paths, so hand it the page we just
         read. Without this the shared owner read EMPTY slots in the pop-out and
         ✎ / placement resolved nothing (MAJOR-3). */
      var sbs = shared();
      if (sbs && typeof sbs.loadSlots === "function") {
        try { sbs.loadSlots(p, data); } catch (e) {}
      }
      if (p === state.page) { paintBoard(); paintNav(); paintRail(); }
    });
  }

  function refresh() {
    return readTabs(function () { readSlots(state.page); });
  }

  /* switch page: repaint from cache + RE-READ that page's slots (a gesture) */
  function goto(i) {
    var n = pageCount();
    var p = Math.max(0, Math.min(n - 1, intOf(i, 0)));
    state.page = p;
    paintNav();
    paintBoard();
    paintRail();
    readSlots(p);
  }

  /* ── writes ─────────────────────────────────────────────────────────────── */
  function play(page, index) {
    var p = (typeof page === "number") ? page : state.page;
    var i = intOf(index, -1);
    if (i < 0 || i >= PAGE_SIZE) return null;
    markPlaying(p, i, true);                       /* instant feedback */
    return write(postR(R.PLAY, { page: p, index: i }), null, function () {
      markPlaying(p, i, false);                    /* revert on failure */
    }, "Soundboard play");
  }

  function clear(page, index) {
    var p = (typeof page === "number") ? page : state.page;
    var i = intOf(index, -1);
    if (i < 0 || i >= PAGE_SIZE) return null;
    return write(postR(R.CLEAR, { page: p, index: i }), function () {
      ok("Cleared pad " + (i + 1));
      delete state.slots[p];                       /* re-read: proof, not a guess */
      readSlots(p);
    }, null, "Soundboard clear");
  }

  function stopAll() {
    return write(postR(R.STOP, {}), function () {
      state.playing = {};
      var list = pads();
      for (var i = 0; i < list.length; i++) if (list[i] && list[i].classList) list[i].classList.remove("play");
      paintState();
      ok("Stopped all sounds");
    }, null, "Stop all");
  }

  function setMasterVolume(v) {
    var n = parseFloat(v);
    if (!isFinite(n)) return null;
    n = Math.max(0, Math.min(100, Math.round(n)));
    paintMaster(n);                                /* optimistic while in flight */
    return write(postR(R.MASTER, { value: n }), function (res) {
      var d = res.data || {};
      var back = (typeof d.volume === "number") ? d.volume : null;
      var pct = (back == null) ? n : Math.round(back > 1 ? back : back * 100);
      var el = byId("sbpMaster");
      if (el) el.value = String(pct);
      paintMaster(pct);                            /* paint the value READ BACK */
    }, null, "Master volume");
  }
  function paintMaster(v) {
    var lab = byId("sbpMasterV");
    if (!lab) return;
    var n = parseFloat(v);
    if (!isFinite(n)) return;
    lab.textContent = Math.round(n) + "%";
  }

  function addPage() {
    if (pageCount() >= MAX_PAGES) { err("Page limit reached (16)"); return null; }
    return write(postR(R.TAB_ADD, {}), function (res) {
      var d = res.data || {};
      if (d.status && d.status !== "ok") { err("New page refused"); return; }
      var t = normTabs(d.tabs);
      if (t.length) state.tabs = t;
      var idx = intOf(d.index, pageCount() - 1);
      ok("New page created");
      readTabs(function () { goto(idx); });        /* server truth, then switch */
    }, null, "Add page");
  }

  function renameTab(index, name) {
    var i = intOf(index, -1);
    if (i < 0) return null;
    var nm = String(name == null ? "" : name).trim().slice(0, NAME_MAX);
    if (!nm) { err("Page name cannot be empty"); return null; }
    return write(postR(R.TAB_REN, { index: i, name: nm }), function (res) {
      var d = res.data || {};
      if (d.status && d.status !== "ok") { err("Rename refused"); return; }
      var t = normTabs(d.tabs);
      if (t.length) state.tabs = t;
      else if (state.tabs && state.tabs[i]) state.tabs[i].name = d.name || nm;
      paintNav();
      paintRail();
      ok("Page renamed to \u201c" + (d.name || nm) + "\u201d");
      readTabs();
    }, null, "Rename page");
  }

  function performDelete(i) {
    var idx = intOf(i, -1);
    if (idx < 0) return null;
    return write(postR(R.TAB_DEL, { index: idx }), function (res) {
      var d = res.data || {};
      if (d.status && d.status !== "ok") { err("Page not deleted (the backend refused it)"); return; }
      var t = normTabs(d.tabs);
      if (t.length) state.tabs = t;
      state.slots = {};                            /* indices shift */
      state.page = Math.max(0, Math.min(pageCount() - 1, state.page));
      paintNav();
      paintBoard();
      paintRail();
      ok("Page removed");
      readTabs(function () { readSlots(state.page); });
    }, null, "Delete page");
  }

  /* §2.10: an EMPTY page deletes with no confirmation; a page WITH clips asks.
     The emptiness probe is a gesture-driven read; unknown => ask, never guess. */
  function requestDelete(index) {
    var i = intOf(index, -1);
    if (i < 0 || i >= pageCount()) return null;
    if (pageCount() <= MIN_PAGES) { err("Keep at least " + MIN_PAGES + " pages"); return null; }
    var probe = getR(R.SLOTS, { page: i });
    if (!probe || typeof probe.then !== "function") { confirmDelete(i); return null; }
    return probe.then(function (res) {
      if (!res || !res.ok) { confirmDelete(i); return; }
      var slots = toSlots(res.data || {});
      var n = 0;
      for (var k = 0; k < slots.length; k++) if (slots[k] && slots[k].set) n++;
      if (n === 0) { performDelete(i); return; }
      confirmDelete(i);
    }, function () { confirmDelete(i); });
  }

  /* ── in-page confirmation dialog (never a native popup — §6.1) ────────────
     Built with createElement and styled with the template's own
     .pop/.ph2/.pb/.btnrow/.btn classes. Nothing is added to index.html, and at
     rest no node exists (pixel-safe). */
  function el(tag, cls, txt) {
    var e = document.createElement(tag || "div");
    if (cls) e.className = cls;
    if (txt != null) e.textContent = txt;
    return e;
  }

  function showDialog(opts) {
    opts = opts || {};
    var ov = el("div", "pf-confirm");
    ov.style.cssText = "position:fixed;inset:0;z-index:60;display:flex;align-items:center;"
      + "justify-content:center;background:rgba(0,0,0,.5)";

    var card = el("div", "pop show pfc-card");
    card.style.cssText = "position:relative;width:min(420px,92vw)";
    ov.appendChild(card);

    var head = el("div", "ph2");
    head.appendChild(el("span", "t2", opts.title || "Are you sure?"));
    card.appendChild(head);

    var body = el("div", "pb");
    card.appendChild(body);
    if (opts.message) body.appendChild(el("div", "sec", opts.message));
    if (opts.detail) body.appendChild(el("div", "note", opts.detail));

    var btns = el("div", "btnrow");
    btns.appendChild(el("div", "sp"));
    var cancel = el("button", "btn pfc-cancel", opts.cancelText || "Cancel");
    var accept = el("button", "btn pfc-accept" + (opts.danger ? " dng" : ""), opts.confirmText || "OK");

    function close() { if (ov.parentNode) ov.parentNode.removeChild(ov); }
    cancel.addEventListener("click", function (e) {
      if (e && e.preventDefault) e.preventDefault();
      close();
      if (opts.onCancel) { try { opts.onCancel(); } catch (x) {} }
    });
    accept.addEventListener("click", function (e) {
      if (e && e.preventDefault) e.preventDefault();
      close();
      if (opts.onAccept) { try { opts.onAccept(); } catch (x) {} }
    });
    btns.appendChild(cancel);
    btns.appendChild(accept);
    body.appendChild(btns);

    ov.addEventListener("click", function (e) {
      if (e && e.target === ov) {
        close();
        if (opts.onCancel) { try { opts.onCancel(); } catch (x) {} }
      }
    });
    if (document.body) document.body.appendChild(ov);
    return ov;
  }

  function confirmDelete(i) {
    var nm = pageName(i);
    showDialog({
      title: "Delete page?",
      message: "\u201c" + nm + "\u201d holds sounds and will be removed from the soundboard.",
      detail: "The sound files on disk are kept.",
      confirmText: "Delete",
      cancelText: "Cancel",
      danger: true,
      onAccept: function () { performDelete(i); }
    });
  }

  /* ── inline page rename (§2.12) ─────────────────────────────────────────── */
  function startRename() {
    if (state.rename) return;
    var nm = byId("sbpName");
    if (!nm || !nm.parentNode) return;
    var row = nm.parentNode;
    var inp = document.createElement("input");
    inp.type = "text";
    inp.className = "namein";
    inp.setAttribute("maxlength", String(NAME_MAX));
    inp.setAttribute("aria-label", "Page name");
    inp.value = pageName(state.page);
    inp.style.cssText = "font-size:15px;font-weight:750;letter-spacing:.1px;flex:1 1 auto;min-width:0;"
      + "max-width:190px;background:rgba(255,255,255,.05);border:1px solid var(--line2);"
      + "border-radius:8px;color:var(--tx);padding:2px 8px;outline:none";
    nm.style.display = "none";
    try { row.insertBefore(inp, nm.nextSibling); } catch (e) { row.appendChild(inp); }
    state.rename = { input: inp, span: nm };

    inp.addEventListener("keydown", function (e) {
      if (!state.rename) return;
      if (e.key === "Enter") { if (e.preventDefault) e.preventDefault(); commitRename(); }
      else if (e.key === "Escape") { if (e.preventDefault) e.preventDefault(); cancelRename(); }
      if (e.stopPropagation) e.stopPropagation();
    });
    inp.addEventListener("blur", function () { commitRename(); });
    try { inp.focus(); inp.select(); } catch (e) {}
  }

  function cancelRename() {
    var r = state.rename;
    if (!r) return;
    state.rename = null;
    if (r.input && r.input.parentNode) r.input.parentNode.removeChild(r.input);
    if (r.span) r.span.style.display = "";
    paintNav();
  }

  function commitRename() {
    var r = state.rename;
    if (!r) return;
    var v = String((r.input && r.input.value) || "").trim().slice(0, NAME_MAX);
    var was = pageName(state.page);
    var idx = state.page;
    cancelRename();
    if (!v || v === was) return;
    renameTab(idx, v);
  }

  /* ── long press (empty pads) ────────────────────────────────────────────── */
  function cancelPress() {
    var p = state.press;
    if (!p) return;
    state.press = null;
    if (p.timer) { clearTimeout(p.timer); p.timer = null; }
    if (p.pad && p.pad.classList) p.pad.classList.remove("press");
  }

  function openBrowser(page, index) {
    var b = browser();
    if (b && typeof b.open === "function") {
      try { b.open({ page: page, index: index }); return; } catch (e) {}
    }
    info("Sound browser is not available yet");
  }

  function outsidePad(pad, x, y) {
    if (!pad || typeof pad.getBoundingClientRect !== "function") return false;
    if (typeof x !== "number" || typeof y !== "number") return false;
    var r = null;
    try { r = pad.getBoundingClientRect(); } catch (e) { return false; }
    if (!r || (!r.width && !r.height)) return false;
    return (x < r.left || x > r.right || y < r.top || y > r.bottom);
  }

  function onPadsPointerDown(e) {
    if (e.button != null && e.button !== 0) return;
    var t = e.target;
    if (!t || !t.closest) return;
    var pad = t.closest(".pad");
    if (!pad) return;
    var sbs = shared();
    var armed = !!(sbs && typeof sbs.placementState === "function" && sbs.placementState());
    var page = intOf(pad.getAttribute("data-page"), state.page);
    var index = intOf(pad.getAttribute("data-index"), -1);
    cancelPress();

    /* ── PLACEMENT is armed: delegate the gesturing to the SHARED owner ──
       §2.21–22 — an EMPTY pad PLACES on the plain click (handled in
       onPadsClick) and must NOT also arm the browser long-press; an OCCUPIED
       pad is overwritten ONLY on a long-press (≥HOLD_MS, cancelled on move),
       and the WRITE is delegated to the single writer `placeAt`. */
    if (armed) {
      if (!isSet(pad)) return;                  /* empty: the click places */
      var ow = { pad: pad, page: page, index: index, x: e.clientX, y: e.clientY, timer: null };
      ow.timer = setTimeout(function () {
        state.press = null;
        if (pad.classList) pad.classList.remove("press");
        state.moved = 0;                        /* a matured press is not a pan */
        state.swallowUntil = Date.now() + 700;  /* the release must not also PLAY */
        try { sbs.placeAt(page, index, { overwrite: true }); } catch (x) {}
      }, HOLD_MS);
      state.press = ow;
      if (pad.classList) pad.classList.add("press");
      return;
    }

    if (isSet(pad)) return;
    var rec = { pad: pad, page: page, index: index, x: e.clientX, y: e.clientY, timer: null };
    rec.timer = setTimeout(function () {
      state.press = null;
      if (pad.classList) pad.classList.remove("press");
      openBrowser(page, index);                     /* §2.3 long press */
    }, HOLD_MS);
    state.press = rec;
    if (pad.classList) pad.classList.add("press");
  }

  /* ── board clicks ───────────────────────────────────────────────────────── */
  function onPadsClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    /* The release that ENDS a matured overwrite long-press must not also PLAY
       (the drop repaints this board, so the click can land on the FRESH node).
       One short window, set by the matured press, then it clears itself. */
    if (state.swallowUntil && Date.now() < state.swallowUntil) { state.swallowUntil = 0; return; }
    state.swallowUntil = 0;
    var ask = t.closest(".ph span");
    if (ask) {
      var pad0 = ask.closest(".pad");
      var i0 = intOf(pad0 && pad0.getAttribute("data-index"), -1);
      var p0 = intOf(pad0 && pad0.getAttribute("data-page"), state.page);
      if (/clear/i.test(ask.getAttribute("title") || "") || (ask.textContent || "").indexOf("\u2715") >= 0) {
        clear(p0, i0);
      } else {
        /* ✎ = "Edit clip" on the TILES (SPEC §4.4). Delegate to the soundboard
           module's opener, which switches to the Clip Editor tab and hands the
           clip to PF.clipSessions. The clicked pad is passed so the clip is
           resolved from the pad's OWN identity atoms (this page instance never
           hydrates the wing's slot cache — MAJOR-3). */
        var sb = window.PF && window.PF.panels && window.PF.panels.soundboard;
        if (sb && typeof sb.openClipAt === "function") {
          try { sb.openClipAt(p0, i0, pad0); return; } catch (e) { /* fall through */ }
        }
        var cs = window.PF && window.PF.clipSessions;
        var C = window.PF && window.PF.editors && window.PF.editors.clip;
        if (cs && typeof cs.open === "function") { try { cs.open(null); } catch (x) {} }
        if (C && typeof C.show === "function") { try { C.show(); } catch (x) {} }
      }
      return;
    }
    var pad = t.closest(".pad");
    if (!pad) return;
    var page = intOf(pad.getAttribute("data-page"), state.page);
    var index = intOf(pad.getAttribute("data-index"), -1);
    if (!isSet(pad)) {
      /* §2.21–22: while PLACEMENT is armed an EMPTY pad is a DROP TARGET and a
         plain click PLACES there. The write is delegated to the shared single
         writer `placeAt` (exactly one POST per gesture). Otherwise an empty
         pad is inert on a plain click (its gesture is the long-press). */
      var sbs = shared();
      if (sbs && typeof sbs.placementState === "function" && sbs.placementState() &&
          typeof sbs.placeAt === "function" && index >= 0) {
        try { sbs.placeAt(page, index, { overwrite: false }); } catch (e2) {}
      }
      return;
    }
    if (index >= 0) play(page, index);              /* ANY click type plays (§2.6) */
  }

  /* ── rail: click switches, grip drag reorders (POINTER events, §6.8) ────── */
  function onRailClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (state.moved > DRAG_PX) { state.moved = 0; return; }   /* a drag, not a click */
    var x = t.closest(".sbp-rx");
    if (x) {
      if (e.preventDefault) e.preventDefault();
      requestDelete(intOf(x.getAttribute("data-x"), -1));
      return;
    }
    if (t.closest(".sbp-handle")) return;          /* the grip never switches */
    var it = t.closest(".sbp-ritem");
    if (!it) return;
    goto(intOf(it.getAttribute("data-i"), state.page));
  }

  function onRailPointerDown(e) {
    if (e.button != null && e.button !== 0) return;
    var t = e.target;
    if (!t || !t.closest) return;
    var h = t.closest(".sbp-handle");
    if (!h) return;
    var item = h.closest(".sbp-ritem");
    if (!item) return;
    var from = intOf(item.getAttribute("data-i"), -1);
    if (from < 0 || from >= pageCount()) return;
    state.moved = 0;
    state.reorder = { origin: from, from: from, moved: 0, startX: e.clientX, startY: e.clientY };
    if (item.classList) item.classList.add("dragging");
    if (e.preventDefault) e.preventDefault();
    try { if (h.setPointerCapture && e.pointerId != null) h.setPointerCapture(e.pointerId); } catch (x) {}
  }

  /* the mock's algorithm: elementFromPoint -> target row -> splice locally so
     the rail gives live feedback; the COMMIT happens on pointerup. */
  function spliceLocal(from, to) {
    var tabs = tabsList();
    if (from < 0 || to < 0 || from >= tabs.length || to >= tabs.length || from === to) return false;
    /* track the ACTIVE page by IDENTITY so a reorder never silently changes
       which page the user is looking at (mirrors the backend carrying
       last_active_tab with the moved page). */
    var activeName = pageName(state.page);
    var moved = tabs.splice(from, 1)[0];
    tabs.splice(to, 0, moved);
    state.tabs = tabs;
    var idx = indexOfName(activeName);
    state.page = (idx >= 0) ? idx : Math.max(0, Math.min(tabs.length - 1, state.page));
    state.slots = {};                    /* index -> content mapping changed */
    return true;
  }

  function dragMove(e) {
    var r = state.reorder;
    if (!r) return;
    var m = Math.max(Math.abs(e.clientX - r.startX), Math.abs(e.clientY - r.startY));
    if (m > r.moved) r.moved = m;
    state.moved = r.moved;
    if (typeof document.elementFromPoint !== "function") return;
    var el2 = null;
    try { el2 = document.elementFromPoint(e.clientX, e.clientY); } catch (x) { return; }
    var row = (el2 && el2.closest) ? el2.closest(".sbp-ritem") : null;
    if (!row) return;
    var to = intOf(row.getAttribute("data-i"), -1);
    if (to < 0 || to === r.from) return;
    if (spliceLocal(r.from, to)) {
      r.from = to;
      paintNav();
      paintRail();
    }
  }

  function dragCommit() {
    var r = state.reorder;
    state.reorder = null;
    if (!r) return null;
    paintRail();                                    /* clear .dragging */
    state.moved = r.moved;                          /* guard the click that follows */
    if (r.from === r.origin) return null;           /* a plain grip click: nothing to do */
    var from = r.origin, to = r.from;
    return write(postR(R.TAB_MOVE, { from: from, to: to }), function () {
      /* PROVE the move: read the server truth back and repaint from it */
      readTabs(function () { readSlots(state.page); });
      ok("Page reordered");
    }, function () {
      /* the route failed (C not landed / 500): KEEP the local order, never throw */
      err("Reorder not saved \u2014 keeping the local order");
    }, "Reorder pages");
  }

  /* ── nav / dock ─────────────────────────────────────────────────────────── */
  function onNavClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var b = t.closest(".sbarrow[data-nav]");
    if (!b) return;
    var d = b.getAttribute("data-nav");
    if (d === "add") { addPage(); return; }
    var n = pageCount();
    var want = (d === "prev") ? state.page - 1 : state.page + 1;
    if (want < 0 || want > n - 1) want = (d === "prev") ? n - 1 : 0;   /* wrap */
    goto(want);
  }

  function onMasterInput(e) {
    var el2 = e.target;
    if (!el2 || !el2.value) return;
    paintMaster(el2.value);
  }
  function onMasterChange(e) {
    var el2 = e.target;
    if (!el2) return;
    setMasterVolume(el2.value);
  }
  function onStopClick(e) { if (e && e.preventDefault) e.preventDefault(); stopAll(); }
  function onCloseClick(e) { if (e && e.preventDefault) e.preventDefault(); close(); }
  function onAddClick(e) { if (e && e.preventDefault) e.preventDefault(); addPage(); }
  function onRenameClick(e) { if (e && e.preventDefault) e.preventDefault(); startRename(); }

  /* ── document-level pointer plumbing (only ever acts on OUR gestures) ───── */
  function onDocPointerMove(e) {
    if (state.reorder) { dragMove(e); return; }
    var p = state.press;
    if (!p) return;
    if (Math.abs(e.clientX - p.x) > MOVE_PX || Math.abs(e.clientY - p.y) > MOVE_PX) { cancelPress(); return; }
    if (outsidePad(p.pad, e.clientX, e.clientY)) cancelPress();
  }
  function onDocPointerUp() {
    if (state.reorder) { dragCommit(); return; }
    cancelPress();
  }
  function onDocPointerCancel() {
    if (state.reorder) { state.reorder = null; paintRail(); }
    cancelPress();
  }

  /* ── cross-surface sync (SPEC §3.3) ─────────────────────────────────────── */
  function onMessage(msg) {
    if (!msg) return;
    if (msg.type === "tabs") {
      readTabs(function () { readSlots(state.page); });   /* never push the list */
      return;
    }
    /* a slot changed on another surface (assign / clear): re-read THIS page's
       slots so a bind made in the wing shows up here without a reopen. */
    if (msg.type === "slots") {
      readSlots(state.page);
      return;
    }
    if (msg.type === "soundboard") {
      var d = msg.data || {};
      var a = PF.soundAurora;
      if (a && typeof a.sync === "function") { try { a.sync(d.playing || []); } catch (e) {} }
      paintPlaying(d.playing || []);
    }
  }

  function onFocus() {
    if (!state.mounted) return;
    readTabs();                                    /* cheap: covers a pop-out opened later */
  }

  /* ── surface: mount / show / close / hash routing ───────────────────────── */
  function bind(root) {
    if (!root || root.__pfSbPopout) return;
    root.__pfSbPopout = true;

    var padsHost = byId("sbpPads");
    if (padsHost && padsHost.addEventListener) {
      padsHost.addEventListener("click", onPadsClick, true);
      padsHost.addEventListener("pointerdown", onPadsPointerDown);
    }
    var head = qs(".sbhead", root);
    if (head && head.addEventListener) head.addEventListener("click", onNavClick, true);
    var rail = byId("sbpRail");
    if (rail && rail.addEventListener) {
      rail.addEventListener("click", onRailClick, true);
      rail.addEventListener("pointerdown", onRailPointerDown);
    }
    var add = byId("sbpAdd");
    if (add && add.addEventListener) add.addEventListener("click", onAddClick);
    var ren = byId("sbpRename");
    if (ren && ren.addEventListener) ren.addEventListener("click", onRenameClick);
    var master = byId("sbpMaster");
    if (master && master.addEventListener) {
      master.addEventListener("input", onMasterInput);
      master.addEventListener("change", onMasterChange);
    }
    var stop = byId("sbpStop");
    if (stop && stop.addEventListener) stop.addEventListener("click", onStopClick);
    var closeBtn = byId("sbpClose");
    if (closeBtn && closeBtn.addEventListener) closeBtn.addEventListener("click", onCloseClick);
    /* the pop-out ✕ (header `[data-close]`) closes THIS OS window */
    var x = qs("[data-close]", root);
    if (x && x.addEventListener) x.addEventListener("click", onCloseClick);

    if (document.addEventListener) {
      document.addEventListener("pointermove", onDocPointerMove);
      document.addEventListener("pointerup", onDocPointerUp);
      document.addEventListener("pointercancel", onDocPointerCancel);
    }
    var w = PF.ws;
    if (w && typeof w.subscribe === "function") { try { w.subscribe(onMessage); } catch (e) {} }
    if (window.addEventListener) {
      try { window.addEventListener("focus", onFocus); } catch (e) {}
    }
  }

  function mount(rootEl) {
    var root = rootEl || byId("popSb");
    if (!root) return null;
    state.root = root;
    state.mounted = true;
    bind(root);
    paintAll();                       /* instant paint from cache (no blank frame) */
    refresh();                        /* then the one explicit read: OPEN is the gesture */
    try { root.classList.add("show"); } catch (e) {}
    return root;
  }

  function show() { return mount(); }

  function close() {
    /* inside a pop-out OS window the ✕ dismisses that window (the host hides
       it); inline (browser fallback) it just hides the overlay. */
    var w = PF.shell && PF.shell.window;
    if (w && typeof w.isPopout === "function" && w.isPopout() &&
        typeof w.closeSelf === "function" && w.closeSelf()) {
      return null;
    }
    var p = state.root || byId("popSb");
    if (p) { try { p.classList.remove("show"); } catch (e) {} }
    return p;
  }

  function hashRoute() {
    var loc = window.location || {};
    var h = String(loc.hash == null ? "" : loc.hash);
    return h.replace(/^#\/?/, "");
  }

  function applyHash() {
    if (hashRoute() === HASH) show();
  }

  /* ── init (PF.shell.boot calls ONLY this) ───────────────────────────────── */
  function init() {
    try {
      applyHash();
      if (!state.hashBound && window.addEventListener) {
        state.hashBound = true;
        try { window.addEventListener("hashchange", applyHash); } catch (e) {}
      }
    } catch (e) { /* boot must never break */ }
  }

  PF.soundboardPopout = {
    init: init,
    mount: mount,
    show: show,
    close: close,
    refresh: refresh,
    applyHash: applyHash,
    onMessage: onMessage,
    PAGE_SIZE: PAGE_SIZE,
    HOLD_MS: HOLD_MS,
    MIN_PAGES: MIN_PAGES,
    MAX_PAGES: MAX_PAGES
  };
})();
