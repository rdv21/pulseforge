/* PulseForge panels/soundboard.js — REWORK 2: pads · carousel · page nav · master vol
   (SOUNDBOARD-SPEC.md §2.11–21, §4.1, §5).

   Appearance authority: pf-redesign/soundboard-mock.html (approved). This file
   fills the FOUNDATION markup that already lives in index.html — it never edits
   index.html, css/app.css or another module. REWORK 2 markup:
     .pane[data-pane=sb] > .sbhead
                            > .sbnameRow(.sbarrow[data-nav=prev], #sbName,
                                         .sbarrow[data-nav=next])
                            > .sbtools(#sbSub, .sp, #sbRename ✎, #sbDel ✕,
                                       .sbarrow.add[data-nav=add])
                          > .sbset#sbSet > .sbslides#sbSlides   ← we fill this
                          > .sbdock(#sbMaster,#sbMasterV,#btnPopOut,#btnStopAll,#sbPlayState)

   REWORK 2 removed the OLD page-button strip (#sbTrack / .sbpage / .sbpx /
   .sbpagewrap / .sbpages). The page NAME now sits between the ‹ › arrows and
   the BOARD ITSELF is the carousel (drag / wheel / arrows). renderPages() is
   kept exported (SPEC §4 names it) but is now a thin nav re-render — it never
   throws and never builds a strip.

   The OUTPUT TARGET block moved to the SETTINGS pane (Agent D owns those
   controls). PF.panels.soundboard.setOutput/setMainMix stay EXPORTED and paint
   the SETTINGS-pane elements (.sbxor / #sbMix / #sbMixTxt / #sbMixState) by
   selector; this module no longer wires that block's clicks.

   REWORK 3 (CLIP-EDITOR rework, CLIP-EDITOR-SPEC §2.20–2.23, §4.4): this file
   also owns the SOUNDBOARD-SIDE EXPORT AFFORDANCES.
     • ✎ ON A FILLED PAD TILE = "Edit clip" (owner-confirmed 2026-10-17, Round 4;
       the affordance lives ON THE TILES). It switches the pop-out to the Clip
       Editor tab (reusing F's INLINE tab contract — html[data-pfview] + the
       #clip hash — this file never rebuilds the strip) and hands THAT clip to
       PF.clipSessions.open / PF.editors.clip. A plain pad click still PLAYS.
     • PLACEMENT (§2.21–23): armPlacement({id,name}) — called by agent B's
       export flow (or via B's PF.clipSessions.onPlaced(fn), which we subscribe
       to when it exists) — switches to the Soundboard tab and lights every
       EMPTY pad as a drop target with the ADDITIVE `.place` state (css/app.css
       §8; nothing carries it at rest). An empty pad then PLACES on a plain
       click; an OCCUPIED pad overwrites ONLY on a long-press (≥HOLD_MS, no
       movement) — a plain click still plays (§2.22).
     • "SAVE TO FOLDER" (§2.23) is an explicit choice, not a silent fallback:
       offerExportChoice() asks Place-on-board vs Save-to-folder (in-UI dialog,
       never a native popup) and saveToFolder() is the receiver for a save
       choice made in B's own export menu (it defers to B when B owns it).
     • PLACEMENT BANNER (round 8): while a placement is armed a BODY-LEVEL,
       position:fixed banner prompts the user — clip name + hint + ONE button
       ("Don't assign — save file" → saveToFolder, mode=save, no pad touched,
       then disarm). Built dynamically with inline styles + existing tokens, so
       it needs NO index.html / app.css change and shows on BOTH surfaces (the
       pop-out #popSb and the main-window wing pane). One instance max (re-arm
       updates it, never stacks); disarmPlacement() — and therefore a successful
       placeAt() — hides it.

   INVARIANTS
   • #sbSlides is one .sbslides track holding one .sbslide per page. A page
     switch only MOVES THE TRANSFORM (§5): slides/pads/aurora hosts are never
     re-created, so click targets and the animation survive a slide.
   • Filled pad: ANY click plays. Empty pad: long-press ≥650 ms (no movement)
     opens the sound browser for that slot (suppressed while placement is
     armed — there the empty pad PLACES). ✕ clears; ✎ opens the Clip Editor
     on that clip.
   • A press-and-drag (pan) is NOT mistaken for a play click (DRAG_PX guard); a
     tap still plays (§2.6). The board drag works from ANYWHERE in #sbSet, pads
     included (the old strip drag died when the drag started over a button).
   • NO AUTO-I/O at rest: nothing is fetched until the user acts on the pane
     (rail click onto the soundboard, a page/nav/pad gesture, or a write).
     The pixel harness serves static files only, so a resting render must be
     byte-stable and a missing route must never toast or blank the pane.
   • POST params ALWAYS in the query string; PF.api.WIRE is the only encoder —
     this file passes SEMANTIC keys (never a wire key).
   • Every write is proved by reading the value back (§7.4/§7.8).
   • Toast helper is two-tier (PF.shell.toasts → PF.toasts). No native <select>.
   • No waveform anywhere in this pane (§1 "Removed").

   ROUTES (semantic key → WIRE key, js/core/api.js)
     GET  /api/soundboard/tabs                        →
     GET  /api/soundboard/slots                        page
     POST /api/soundboard/play                         page,index
     POST /api/soundboard/clear                        page,index
     POST /api/soundboard/tab/add                      →
     POST /api/soundboard/tab/delete                   index
     POST /api/soundboard/tab/rename                   index,name
     POST /api/soundboard/output                       output   → wire `target`
     POST /api/soundboard/main-mix                     enabled
     POST /api/soundboard/master-volume                value    → wire `volume`
     POST /api/soundboard/stop-all                     →
     POST /api/clip/export                             mode,page,index,id,name
       (mode ∈ place|save|overwrite — SPEC §3.2; WIRE already declares it)

   CONSUMES (frozen, other agents — tolerant when absent, never throws):
     PF.soundBrowser.open({page,index})   (B)   PF.soundAurora.sync(list) (C)
     PF.clipSessions.open(id)             (B)   ← the ✎ hand-off (§4.2)
     PF.clipSessions.onPlaced(fn)         (B)   ← subscribed when it exists (§4.4)
     PF.editors.clip.openEditor()         (A)   ← the editor surface entry
     PF.soundboardPopout.mount()          (B)   ← F's tab contract calls this

   Registers: PF.panels.soundboard = {
     init, loadTabs, loadSlots, renderSlots, play, clear, stopAll, setOutput,
     setMainMix, setMasterVolume, addTab, renameTab, requestDeleteTab, refresh,
     currentPage, renderPages, setActivePage,
     padHTML, padClass,                                  ← SHARED pad renderer (§4.1)
     onPageActivate, onPageDelete, onPageRename, onPageAdd, deleteTab,
     openClipAt, showClipView, showSbView,               ← ✎ / tab switching (§4.4)
     armPlacement, disarmPlacement, placeAt, placementState, placementSupport,
     offerExportChoice, saveToFolder, showBanner, hideBanner }  ← placement (§2.21–23) */
(function () {
  "use strict";

  var PAGE_SIZE = 9;         /* 3×3 (§2.21) */
  var HOLD_MS = 400;         /* empty-pad long press (§2.3) — snappy, still clearly deliberate */
  var MIN_PAGES = 3;         /* backend floor */
  var MAX_PAGES = 16;        /* UI ceiling: ＋ hides at 16 (§2.9) */
  var NAME_MAX = 24;         /* backend MAX_TAB_NAME_LEN (§2.12) */
  var MOVE_PX = 8;           /* movement that cancels a long press */
  var DRAG_PX = 5;           /* movement that counts as a pan/scroll (not a click) */
  var HOLD_MS_GHOST = 1200;  /* "playing" text decay when no WS push arrives */
  var WHEEL_STEP = 40;       /* wheel delta that earns one page step */
  var WHEEL_LOCK = 380;      /* ms after a step before another may fire */

  var SINKS = { aux: "pulseforge_aux", stream: "pulseforge_stream" };

  /* Persisted "don't ask again" for deleting a page WITH clips (§2.10). The
     backend keeps `delete_confirm_disabled` in soundboard.json but exposes no
     route for it, so the preference is stored client-side (PF.store only whitelists
     a few keys, hence the localStorage mirror). */
  var ASK_KEY = "pf-ui-sb-confirm";

  var state = {
    bound: false,
    page: 0,               /* current page (int) */
    tabs: null,            /* [{name}] — null ⇒ the 3-page floor default */
    slots: {},             /* page -> [9 view-models] */
    playing: {},           /* "page:index" -> true */
    output: "stream",      /* 'aux' | 'stream' */
    mix: true,             /* main mix (§2.19 fresh default: Stream + Main ON) */
    hydrated: false,
    slidesPx: null,        /* carousel position while dragging (px) else null */
    drag: null,            /* {x,base,moved} */
    press: null,           /* {pad,page,index,x,y,timer} */
    moved: 0,              /* px moved in the last gesture (suppresses a click) */
    wheelAcc: 0,           /* accumulated wheel delta (px) */
    wheelLock: 0,          /* timestamp: wheel steps ignored until this passes */
    rename: null,          /* {input,span} while the inline field is open */
    place: null,           /* {id,name,onDrop} while PLACEMENT is armed (§2.21) */
    banner: null,          /* the live placement banner element (§2.23, round 8) */
    placedHooked: false,   /* PF.clipSessions.onPlaced subscribed (§4.4) */
    swallowUntil: 0        /* ms deadline: the click after a matured overwrite press */
  };

  var hooks = { act: [], del: [], ren: [], add: [] };

  /* PF-bug-1/6: cross-surface ordering for the output/main-mix state. Both this
     panel and the Settings shell read the same GET /api/soundboard/output, and
     either surface can write it. The WRITE markers therefore live on ONE shared
     object (window.PF.soundboardOutputSync) so a write in either module freezes
     reads in both:
       writeSeq  — monotonic; bumped when a write STARTS (a write's own read-back
                   applies only if no newer write started)
       settleSeq — monotonic; bumped when a write SETTLES (a read issued before the
                   settle must not apply)
       inflight  — writes in flight now (a read must not apply while > 0, because
                   its GET may predate the write it races)
     The newest-READ tracking is PER MODULE (local `outReadSeq`), NOT shared: a
     failed/404 newest read in one module must not discard a valid older read in
     the other, and the two modules' nudge reads must not compete.
     RULE: writes beat reads. A hydrate applies only when it is still the newest
     read in THIS module, no write is in flight, AND no write has settled since
     it was issued. */
  function outSync() {
    var g = window.PF || (window.PF = {});
    var s = g.soundboardOutputSync;
    if (!s || typeof s !== "object") {
      s = g.soundboardOutputSync = { writeSeq: 0, settleSeq: 0, inflight: 0 };
    }
    return s;
  }
  /* Per-module newest-read token (see outReadFresh). */
  var outReadSeq = 0;
  /* A read may apply iff it is the newest read in THIS module, no write is in
     flight, and no write has settled since the read was issued. */
  function outReadFresh(S, rseq, sseq) {
    return rseq === outReadSeq && S.inflight === 0 && sseq === S.settleSeq;
  }
  /* Begin a write: bump writeSeq (so this write's own read-back loses to a newer
     write) and mark it in flight, which freezes reads until `settle()`. */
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
        S.settleSeq++;          /* invalidate any read issued before this settle */
      }
    };
  }

  /* ── shared, defensive access ───────────────────────────────────────────── */
  function toasts() {
    return (window.PF && window.PF.shell && window.PF.shell.toasts) ||
           (window.PF && window.PF.toasts) || null;
  }
  /* Two-tier lookup, exactly like core/api.js `toastErr`: `PF.shell.toasts`
     exposes only { init, show }; the typed surface { ok, info, err } lives on
     `PF.toasts`. Resolving only the first made every panel toast a silent
     no-op, so a helper must fall through to `PF.toasts` before giving up. */
  function tst(kind, msg) {
    var t = toasts();
    if (t && typeof t[kind] === "function") { try { t[kind](msg); return; } catch (e) {} }
    var t2 = window.PF && window.PF.toasts;
    if (t2 && typeof t2[kind] === "function") { try { t2[kind](msg); } catch (e) {} }
  }
  function err(msg) { tst("err", msg); }
  function ok(msg) { tst("ok", msg); }
  function info(msg) { tst("info", msg); }

  function api() { return window.PF && window.PF.api; }
  function models() { var m = window.PF && window.PF.models; return m || {}; }
  function aurora() {
    var a = window.PF && window.PF.soundAurora;
    return (a && typeof a === "object") ? a : null;
  }
  function browser() {
    var b = window.PF && window.PF.soundBrowser;
    return (b && typeof b === "object") ? b : null;
  }
  /* Agent B's session module (SPEC §4.2). TOLERANT: absent until B lands, so
     every call site must typeof-check. The spec name is PF.clipSessions. */
  function sessions() {
    var s = window.PF && window.PF.clipSessions;
    if (s && typeof s === "object") return s;
    var e = window.PF && window.PF.editors;
    var alt = e && e["clip-sessions"];
    return (alt && typeof alt === "object") ? alt : null;
  }
  /* Agent A's editor surface (SPEC §4.1). */
  function clipEditor() {
    var c = window.PF && window.PF.editors && window.PF.editors.clip;
    return (c && typeof c === "object") ? c : null;
  }
  function html() { return document.documentElement || null; }
  function byId(id) { return document.getElementById(id); }
  function qs(sel) { try { return document.querySelector(sel); } catch (e) { return null; } }
  function qsa(sel) { try { return document.querySelectorAll(sel); } catch (e) { return []; } }

  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function intOf(v, d) { var n = parseInt(v, 10); return isFinite(n) ? n : d; }

  /* ── wire (query string only; PF.api.WIRE rewrites the key) ─────────────── */
  function getR(path, params) {
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    /* quiet: a hydration/read failure must never toast or disturb the resting
       view (the pixel harness answers 404 for every /api path). */
    try { return a.get(path, params, { quiet: true }); } catch (e) { return null; }
  }
  function postR(path, params) {
    var a = api();
    if (!a || typeof a.post !== "function") return null;
    try { return a.post(path, params); } catch (e) { return null; }
  }

  /* The editor's LIVE trim window, read from its ONE owner so a pad export can
     never drift from the handles. Returns {start,end} or null when no editor /
     no valid window (the backend then uses the whole snapshot). */
  function editorTrim() {
    try {
      var ed = window.PF && window.PF.editors && window.PF.editors.clip;
      if (ed && typeof ed.currentTrim === "function") {
        var t = ed.currentTrim();
        if (t && isFinite(t.start) && isFinite(t.end) && t.end > t.start) {
          return { start: t.start, end: t.end };
        }
      }
    } catch (e) { /* no editor loaded */ }
    return null;
  }
  /* Read: settle silently. Never throws, never blanks the pane. */
  function read(r, onOk) {
    if (!r || typeof r.then !== "function") return null;
    return r.then(function (res) {
      if (res && res.ok && onOk) { try { onOk(res); } catch (e) {} }
    }, function () {});
  }
  /* Write: toast on failure (tag), optional revert via onFail. */
  function write(r, onOk, onFail, tag) {
    var fail = function (res) {
      if (onFail) { try { onFail(res); } catch (e) {} }
      if (tag) err(tag + " failed (" + ((res && res.status) || "network") + ")");
    };
    if (!r || typeof r.then !== "function") {
      if (onFail) { try { onFail(null); } catch (e) {} }
      if (tag) err(tag + " unavailable");
      return null;
    }
    return r.then(function (res) {
      if (res && res.ok) {
        if (onOk) { try { onOk(res); } catch (e) { if (tag) err(tag + " render failed"); } }
      } else {
        fail(res);
      }
    }, function () { fail(null); });
  }

  /* ── page model ─────────────────────────────────────────────────────────── */
  function defaultTabs() {
    /* the resting view mirrors the foundation markup in index.html ("1 of 3") */
    return [{ name: "Page 1" }, { name: "Page 2" }, { name: "Page 3" }];
  }
  function tabsList() {
    return (state.tabs && state.tabs.length) ? state.tabs : defaultTabs();
  }
  function pageCount() { return tabsList().length; }
  function pageName(i) {
    var t = tabsList()[i];
    var n = t && (t.name || t.title);
    return n || ("Page " + (i + 1));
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
  function slotCount(page) {
    var s = state.slots[page];
    if (!s) return null;
    var n = 0;
    for (var i = 0; i < s.length; i++) if (s[i] && s[i].set) n++;
    return n;
  }

  /* ── pads ───────────────────────────────────────────────────────────────── */
  function seed(page, index) {
    /* per-pad negative animation delay (§4.3): -(index*1.7 + page*0.9)s */
    return (-(index * 1.7 + page * 0.9)).toFixed(1) + "s";
  }
  function key(page, index) { return page + ":" + index; }
  /* ── PAD-HOST RESOLVER — the hidden-grid seam (MAJOR-3) ───────────────────
     TWO live page instances render the SAME widget: the wing grid `#sbSlides`
     (main window) and the pop-out OS window's grid `#sbpPads`
     (panels/soundboard-popout.js). THIS module owns the placement / ✎ /
     overwrite behaviour for BOTH surfaces, so every pad query must resolve on
     whichever surface is LIVE. Querying only `#sbSlides` made all four dead in
     the real pop-out (`http://127.0.0.1:8765/?popout=1#sb`): the pop-out's own
     grid is the one the user sees, while `#sbSlides` sits inside the
     `html[data-popout] #app{display:none}` subtree and is never hydrated there
     (hydration only ran on a rail-bookmark click), so `padAt()` missed,
     `paintPlace()` lit 0 visible pads, an armed empty-pad click placed nothing
     and the long-press overwrite was a no-op.
     ONE OWNER, NO SECOND BINDER: this module keeps binding ONLY `#sbSlides`
     (see init()); the pop-out binds its own grid and DELEGATES every pad
     gesture to the frozen entry points below, so `placeAt` stays the single
     writer and a gesture can never POST twice. */
  function padHost() {
    var isPop = !!(document.documentElement &&
      typeof document.documentElement.hasAttribute === "function" &&
      document.documentElement.hasAttribute("data-popout"));
    /* the real pop-out window paints #sbpPads and leaves #sbSlides hidden */
    if (isPop) return byId("sbpPads") || byId("sbSlides") || null;
    return byId("sbSlides") || byId("sbpPads") || null;
  }
  /* every pad of every LIVE surface (both grids when both exist) — used by the
     paint paths that must light / clear whichever surface the user sees. */
  function allPads() {
    try { return document.querySelectorAll("#sbSlides .pad, #sbpPads .pad"); }
    catch (e) { return []; }
  }
  function padAt(page, index) {
    var root = padHost() || document;
    try {
      return root.querySelector('.pad[data-page="' + page + '"][data-index="' + index + '"]');
    } catch (e) { return null; }
  }
  function isSet(pad) { return !!(pad && pad.classList && pad.classList.contains("set")); }
  /* A pad CARRIES its slot identity as data-* atoms on the element itself, so a
     consumer that has no slot cache (the pop-out's own page instance never
     hydrates the wing's `state.slots`) can still resolve the clip it is looking
     at. Accepts the element or a plain {id,path,name} atom. */
  function atomOf(src) {
    if (!src) return null;
    if (typeof src.getAttribute === "function") {
      return {
        id: src.getAttribute("data-id") || "",
        path: src.getAttribute("data-path") || "",
        name: src.getAttribute("data-name") || ""
      };
    }
    if (typeof src === "object") return src;
    return null;
  }

  function ensureAuroraHost(pad) {
    if (!pad) return;
    var host = pad.querySelector(".aurora-host");
    if (host) return;
    host = document.createElement("div");
    host.className = "aurora-host";
    host.setAttribute("aria-hidden", "true");
    host.innerHTML = "<i></i><i></i><i></i><i></i>";
    pad.insertBefore(host, pad.firstChild || null);
  }

  /* ── the SHARED pad renderer (SPEC §4.1 — FROZEN) ────────────────────────
     padClass(slot, playing) and padHTML(page, index, slot, playing) carry the
     pad markup that USED to be inline in padEl(). They are exported so a second
     surface (the soundboard pop-out, Agent B) can render a byte-identical pad
     and cannot drift from the wing: the pixel gate compares both.

     padEl() remains the DOM builder and now DELEGATES to these two, so there is
     exactly one source of truth for the class string and the inner HTML.

       padClass(slot, playing) -> "pad" | "pad set" | "pad set play" | "pad play"
       padHTML(page, index, slot, playing) -> inner HTML of a .pad (never sets
         data-page/data-index/--sd — padEl owns those on the .pad element)

     Filled  = .ripple + .pk + .ph(✎/✕) + .pn
     Empty   = .pk + .padd(.padk + "Press & hold") and NO .pe
     The .aurora-host appears ONLY while playing. */
  function padClass(slot, playing) {
    var set = !!(slot && slot.set);
    return "pad" + (set ? " set" : "") + (playing ? " play" : "");
  }

  function padHTML(page, index, slot, playing) {
    var set = !!(slot && slot.set);
    var h = "";
    if (playing) h += '<div class="aurora-host" aria-hidden="true"><i></i><i></i><i></i><i></i></div>';
    if (set) {
      h += '<div class="ripple"></div>'
        +  '<span class="pk mono">' + (index + 1) + "</span>"
        +  '<span class="ph"><span title="Edit clip">\u270e</span>'
        +  '<span title="Clear slot">\u2715</span></span>'
        +  '<span class="pn">' + esc(slot.name) + "</span>";
    } else {
      /* REWORK 2: the old "empty" + "hold to add" pair is gone. The empty pad
         shows ONLY the slot number and the centred long-press affordance. */
      h += '<span class="pk mono">' + (index + 1) + "</span>"
        +  '<span class="padd"><span class="padk" aria-hidden="true"></span>Press &amp; hold</span>';
    }
    return h;
  }

  /* PF-ux-2: a descriptive accessible name for a pad, refreshed whenever the
     slot changes (padEl builds it; paintPlace must not clobber it — see below). */
  function padAriaLabel(el) {
    var idx = intOf(el && el.getAttribute && el.getAttribute("data-index"), -1);
    var n = (idx >= 0) ? (idx + 1) : "?";
    if (isSet(el)) {
      var nm = (el && el.getAttribute && el.getAttribute("data-name")) || "";
      return nm ? ("Play " + nm + " on pad " + n) : ("Play pad " + n);
    }
    return "Empty pad " + n + " \u2014 press Enter to browse sounds";
  }
  /* PF-ux-2/4: the ✎/✕ affordances on a FILLED pad are focusable buttons on
     THIS surface. They are decorated here (not in the SHARED padHTML) so the
     pop-out surface, which owns its own binding, is left untouched. */
  function decoratePh(padEl2, index) {
    var ph = padEl2 && padEl2.querySelector ? padEl2.querySelector(".ph") : null;
    if (!ph || !ph.children) return;
    for (var c = 0; c < ph.children.length; c++) {
      var sp = ph.children[c];
      if (!sp || !sp.setAttribute) continue;
      sp.setAttribute("role", "button");
      sp.setAttribute("tabindex", "0");
      sp.setAttribute("aria-label", isClearSpan(sp)
        ? ("Clear pad " + (index + 1))
        : ("Edit clip on pad " + (index + 1)));
    }
  }

  function padEl(page, index, slot) {
    var playing = !!state.playing[key(page, index)];
    var d = document.createElement("div");
    d.className = padClass(slot, playing);      /* SHARED class (SPEC §4.1) */
    d.setAttribute("data-page", String(page));
    d.setAttribute("data-index", String(index));
    /* PF-ux-2: a pad is a keyboard-operable button (Enter/Space, arrows). */
    d.setAttribute("role", "button");
    d.setAttribute("tabindex", "0");
    /* the slot atom: lets the pop-out's ✎ resolve the clip WITHOUT depending on
       this page instance's slot cache (see atomOf / openClipAt). Set pads only
       — an empty pad carries no clip identity. */
    if (slot && slot.set) {
      if (slot.id) d.setAttribute("data-id", String(slot.id));
      if (slot.path) d.setAttribute("data-path", String(slot.path));
      if (slot.name) d.setAttribute("data-name", String(slot.name));
    }
    try { d.style.setProperty("--sd", seed(page, index)); } catch (e) {}
    d.innerHTML = padHTML(page, index, slot, playing);   /* SHARED markup */
    d.setAttribute("aria-label", padAriaLabel(d));       /* PF-ux-2 */
    decoratePh(d, index);                                /* PF-ux-2/4 */
    return d;
  }

  /* Build/refresh the slide containers ONLY when the page count changes. A page
     switch never touches this (§5/§7.6). */
  function ensureTrack(n) {
    var host = byId("sbSlides");
    if (!host) return null;
    var have = host.querySelectorAll(".sbslide");
    if (have.length !== n) {
      host.innerHTML = "";
      for (var p = 0; p < n; p++) {
        var s = document.createElement("div");
        s.className = "sbslide";
        s.setAttribute("data-slide", String(p));
        var g = document.createElement("div");
        g.className = "pads";
        s.appendChild(g);
        host.appendChild(s);
      }
    }
    return host;
  }

  /* PF-ux-2: renderSlots() rebuilds every grid with innerHTML="", which drops
     any focused pad/affordance. Remember where focus was and put it back on the
     equivalent node so a keyboard user is not dumped onto <body> after an async
     slot read (play/clear/place round-trips all land here). */
  function focusDescriptor() {
    var a = null;
    try { a = document.activeElement; } catch (e) {}
    if (!a || !a.closest) return null;
    var pad = a.closest("#sbSlides .pad");
    if (!pad) return null;
    var sub = null;
    var sp = a.closest(".ph span");
    if (sp) sub = isClearSpan(sp) ? "clear" : "edit";
    return {
      page: intOf(pad.getAttribute("data-page"), -1),
      index: intOf(pad.getAttribute("data-index"), -1),
      sub: sub
    };
  }
  function restoreFocus(d) {
    if (!d || d.page < 0 || d.index < 0) return;
    var np = padAt(d.page, d.index);
    if (!np) return;
    var target = np;
    if (d.sub) {
      var spans = np.querySelectorAll(".ph span");
      target = (d.sub === "clear") ? (spans[1] || spans[0] || np) : (spans[0] || np);
    }
    if (target && target.focus) { try { target.focus(); } catch (e) {} }
  }

  function renderSlots() {
    var n = pageCount();
    var host = ensureTrack(n);
    if (!host) return;
    var keep = focusDescriptor();
    for (var p = 0; p < n; p++) {
      var slide = host.children[p];
      var grid = slide && slide.firstChild;
      if (!grid) continue;
      grid.innerHTML = "";
      var slots = state.slots[p] || [];
      for (var i = 0; i < PAGE_SIZE; i++) grid.appendChild(padEl(p, i, slots[i]));
    }
    if (state.place) paintPlace();   /* a repaint while armed re-lights the targets */
    syncBar();
    restoreFocus(keep);              /* PF-ux-2: keep the keyboard's place */
  }

  /* ══ EXPORT AFFORDANCES (CLIP-EDITOR-SPEC §2.20–2.23, §4.4) ═══════════════
     Everything below runs ONLY on a user gesture or on B's own hook call:
     nothing here executes at rest, so the resting render stays byte-stable
     (the pixel harness never sets data-popout and never arms placement).

     TAB SWITCHING — F's INLINE tail script owns the strip and derives its whole
     behaviour from TWO things: html[data-pfview] and the #sb / #clip hash. We
     reuse that contract (never rebuild the strip, never re-register the tab
     handlers): paint the same state and set the same hash, and F's hashchange
     listener performs the surface mount. POPOUT-ONLY — setView() returns false
     on the main window, where F's script is a deliberate no-op.
     ────────────────────────────────────────────────────────────────────── */
  function paintTabs(n) {
    var h = html();
    if (!h) return;
    var tabs = qsa(".pftab[data-tab]");
    for (var i = 0; i < tabs.length; i++) {
      var on = (tabs[i].getAttribute("data-tab") === n);
      if (tabs[i].classList) tabs[i].classList.toggle("on", on);
      try { tabs[i].setAttribute("aria-selected", on ? "true" : "false"); } catch (e) {}
    }
    h.setAttribute("data-pfview", n);
  }
  function idShown(id) {
    var e = byId(id);
    return !!(e && e.classList && e.classList.contains("show"));
  }
  /* Mount the surface behind a tab (idempotent: never re-mounts what is shown). */
  function surfaceOf(n) {
    try {
      var S = window.PF && window.PF.soundboardPopout;
      var C = clipEditor();
      if (n === "clip") { if (!idShown("popClip") && C && typeof C.show === "function") C.show(); }
      else if (n === "sb") { if (!idShown("popSb") && S && typeof S.mount === "function") S.mount(); }
    } catch (e) { /* a surface mount must never break the pane */ }
  }
  function setView(n) {
    if (n !== "sb" && n !== "clip") return false;
    var h = html();
    if (!h || !h.hasAttribute("data-popout")) return false;   /* §2.3 popout-only */
    var cur = String(window.location.hash || "").replace(/^#\/?/, "");
    paintTabs(n);
    if (cur !== n) {
      try { window.location.hash = n; return true; } catch (e) { /* fall through */ }
    }
    surfaceOf(n);                 /* same hash ⇒ no hashchange ⇒ mount it here */
    return true;
  }
  function showClipView() { return setView("clip"); }
  function showSbView() {
    hookPlaced();                 /* B may have registered late; cheap to retry */
    return setView("sb");
  }

  /* ── ✎ on a filled pad = "Edit clip" (§4.4, owner-confirmed on the TILES) ──
     Switches to the Clip Editor tab and hands THAT clip to B's session module;
     falls back to A's editor entry point when B has no `open(id)` yet. The pad
     click itself still PLAYS (the caller routes ✎ here, never a play). */
  function openClipAt(page, index, src) {
    var p = intOf(page, state.page);
    var i = intOf(index, -1);
    if (i < 0) return false;
    var slot = (state.slots[p] || [])[i] || null;
    /* Resolve the clip on WHICHEVER surface is live. `src` is the clicked pad
       element (or a plain atom) as handed over by the pop-out, whose own page
       instance never hydrates this module's `state.slots`; when it is absent we
       read the atom off the resolved live pad. This is what makes ✎ fire
       POST /api/clip/load in the real pop-out instead of reading empty slots. */
    var atom = atomOf(src) || atomOf(padAt(p, i));
    /* the edit target: a session id when the slot carries one, else the file
       path (B's clip/load accepts the id; the path is the fallback handle). */
    var id = (slot && (slot.id || slot.sessionId || slot.path)) ||
             (atom && (atom.id || atom.path)) || null;
    var label = (slot && slot.name) || (atom && atom.name) || ("pad " + (i + 1));

    var switched = showClipView();
    var handed = false;
    var s = sessions();
    if (id && s && typeof s.open === "function") {
      try { s.open(id); handed = true; } catch (e) { handed = false; }
    }
    if (!handed) {
      var c = clipEditor();
      if (c) {
        try {
          if (typeof c.openEditor === "function") { c.openEditor(); handed = true; }
          else if (typeof c.open === "function") { c.open(); handed = true; }
          else if (typeof c.show === "function") { c.show(); handed = true; }
        } catch (e2) { handed = false; }
      }
    }
    if (handed) ok("Editing \u201c" + label + "\u201d in the Clip Editor");
    else info("The Clip Editor is not available yet");
    return switched || handed;
  }

  /* ── PLACEMENT (§2.21–2.22) ───────────────────────────────────────────────
     armPlacement({id,name[,onDrop]}) is the PUBLIC entry B's export flow calls
     after a successful PLACE (either directly, or through PF.clipSessions
     .onPlaced(fn) which we subscribe to below). Arming: switch to the
     Soundboard tab, then light every EMPTY pad with the ADDITIVE `.place`
     state (css/app.css §8 — inert at rest). While armed: an empty pad PLACES
     on a plain click; an OCCUPIED pad is overwritten ONLY on a long-press
     (≥HOLD_MS, no movement) — a plain click on it still PLAYS (§2.22). */
  function placementState() {
    return state.place ? { id: state.place.id, name: state.place.name } : null;
  }
  function paintPlace() {
    var on = !!state.place;
    var pads = allPads();          /* BOTH surfaces — see the resolver above */
    for (var k = 0; k < pads.length; k++) {
      var pad = pads[k];
      if (!pad || !pad.classList) continue;
      var want = on && !isSet(pad);          /* only EMPTY pads are drop targets */
      pad.classList.toggle("place", want);
      if (!pad.setAttribute) continue;
      /* PF-ux-2: restore the descriptive label rather than deleting it —
         disarmPlacement() must not leave a focusable pad unnamed. */
      if (want) pad.setAttribute("aria-label", "Place the clip on pad " + (intOf(pad.getAttribute("data-index"), 0) + 1));
      else pad.setAttribute("aria-label", padAriaLabel(pad));
    }
    /* the BANNER (round 8) lives for exactly as long as placement is armed:
       showing is idempotent, and OFF (disarm / a completed place) removes it. */
    if (on) showBanner(state.place.id, state.place.name);
    else hideBanner();
  }
  function armPlacement(opts) {
    opts = opts || {};
    state.swallowUntil = 0;                  /* a fresh arm starts clean */
    state.place = {
      id: (opts.id == null) ? null : String(opts.id),
      name: (opts.name == null) ? "" : String(opts.name),
      onDrop: (typeof opts.onDrop === "function") ? opts.onDrop : null
    };
    showSbView();                            /* §2.20 — land on the soundboard */
    paintPlace();
    info("Pick a pad to place the clip \u2014 hold on a used pad to replace it");
    return placementState();
  }
  function disarmPlacement(quiet) {
    if (!state.place) return false;
    state.place = null;
    paintPlace();
    if (!quiet) info("Placement cancelled");
    return true;
  }
  function placeResult(drop, res) { try { if (drop) drop(res); } catch (e) {} }

  /* placeAt — the ONE writer. `overwrite` is set only by the matured long-press
     on an occupied pad; a plain click on an occupied pad never reaches here. */
  function placeAt(page, index, opts) {
    opts = opts || {};
    var p = intOf(page, state.page);
    var i = intOf(index, -1);
    if (i < 0 || i >= PAGE_SIZE) return null;
    var pl = state.place;
    if (!pl) return null;                    /* nothing armed ⇒ nothing to place */
    if (state.moved > MOVE_PX) return null;  /* a pan is not a drop */
    var mode = opts.overwrite ? "overwrite" : "place";
    var params = { mode: mode, page: p, index: i };
    if (pl.name) params.name = pl.name;
    if (pl.id) params.id = pl.id;            /* exact wire keys (api.js WIRE) */
    /* #7 (owner): export must write the editor's TRIMMED window, not the whole
       clip. This pad-click path is the REAL export flow (Export → place on a
       pad); it built its params without a trim, so a short selection exported
       the full source. Carry the editor's live trim (single owner). */
    var tr = editorTrim();
    if (tr) { params.trim_start = tr.start; params.trim_end = tr.end; }
    var drop = pl.onDrop;
    state.place = null;                      /* one-shot: placement disarms now */
    paintPlace();
    return write(postR("/api/clip/export", params), function (res) {
      var d = (res && res.data) || {};
      var path = d.path || "";
      var placed = d.placed || null;
      if (!path) {
        err("Place failed \u2014 " + (d.conflict ? "that name is already in use" : "there is nothing to export"));
        placeResult(drop, { ok: false, mode: mode, page: p, index: i, conflict: d.conflict || null });
        return;
      }
      if (placed) {
        ok((mode === "overwrite" ? "Replaced pad " : "Placed on pad ") + (i + 1));
      } else {
        info("Saved, but the pad was not updated");
      }
      loadSlots(p);                          /* prove the write by reading it back */
      placeResult(drop, { ok: true, mode: mode, page: p, index: i, path: path, placed: placed });
    }, function () {
      state.place = { id: pl.id, name: pl.name, onDrop: drop };   /* keep armed: retry */
      paintPlace();
      placeResult(drop, { ok: false, mode: mode, page: p, index: i });
    }, "Place clip");
  }

  /* ── "SAVE TO FOLDER" (§2.23) — an EXPLICIT choice, never a silent fallback.
     offerExportChoice asks Place-on-board vs Save-to-folder with an in-UI
     dialog; saveToFolder is also the receiver for a save choice made in B's own
     export menu. If B owns that menu (PF.clipSessions.exportToFolder) we DEFER
     to it rather than writing a second time. */
  function saveToFolder(clip) {
    clip = clip || {};
    var s = sessions();
    if (s && typeof s.exportToFolder === "function") {
      try { return s.exportToFolder(clip); } catch (e) { /* fall through */ }
    }
    var params = { mode: "save" };
    if (clip.id) params.id = String(clip.id);
    if (clip.name) params.name = String(clip.name);
    var trS = editorTrim();
    if (trS) { params.trim_start = trS.start; params.trim_end = trS.end; }
    return write(postR("/api/clip/export", params), function (res) {
      var d = (res && res.data) || {};
      if (d.path) ok("Saved to the folder \u2014 nothing placed");
      else if (d.conflict) err("That name is already in use \u2014 nothing saved");
      else err("Save returned no path");
      return d;
    }, null, "Save clip");
  }

  function offerExportChoice(clip) {
    clip = clip || {};
    var name = String(clip.name == null ? "" : clip.name);
    var ov = showDialog({
      title: "Export clip",
      message: name ? ("\u201c" + name + "\u201d is ready to export.") : "The clip is ready to export.",
      detail: "Place it on a pad, or save it to the folder without touching the board.",
      confirmText: "Place on board",
      cancelText: "Cancel",
      onAccept: function () {
        armPlacement({ id: clip.id, name: name, onDrop: clip.onDrop });
      }
    });
    /* a third button: the explicit non-placement choice (§2.23) */
    var cancel = ov && ov.querySelector ? ov.querySelector(".pfc-cancel") : null;
    if (cancel && cancel.parentNode && cancel.parentNode.insertBefore) {
      var save = el("button", "btn", "Save to folder");
      save.addEventListener("click", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        /* PF-ux-3: dismiss through close() (not a raw removeChild) so the
           wireModal focus trap + listeners are torn down, not leaked. */
        if (ov && typeof ov.__pfClose === "function") ov.__pfClose();
        else if (ov && ov.parentNode) ov.parentNode.removeChild(ov);
        saveToFolder(clip);
      });
      cancel.parentNode.insertBefore(save, cancel);
    }
    return ov;
  }

  /* ── B's after-PLACE hook (SPEC §4.4) — subscribed when it exists ──────── */
  function onPlacedFromB(clip) {
    clip = clip || {};
    return armPlacement({ id: clip.id, name: clip.name, onDrop: clip.onDrop });
  }
  function hookPlaced() {
    if (state.placedHooked) return true;
    var s = sessions();
    if (!s || typeof s.onPlaced !== "function") return false;
    state.placedHooked = true;
    try { s.onPlaced(onPlacedFromB); } catch (e) { state.placedHooked = false; return false; }
    return true;
  }
  /* What this surface can actually rely on right now (B lands later than D). */
  function placementSupport() {
    var s = sessions();
    return {
      clipSessions: !!s,
      onPlaced: !!(s && typeof s.onPlaced === "function"),
      open: !!(s && typeof s.open === "function"),
      hooked: !!state.placedHooked
    };
  }

  /* ── page nav (REWORK 2 — the strip is GONE, this re-renders the nav chrome) ─
     renderPages() is kept as the ONE exported page renderer others may call
     (SPEC §4): it accepts the legacy (hostEl, {pages, active}) signature but now
     only syncs the page name / sub + the arrows' state — it never builds a
     strip, and it must NEVER throw (a caller may pass the old #sbTrack). */
  function renderPages(hostEl, opts) {
    try {
      var pages = (opts && opts.pages && opts.pages.length) ? opts.pages : null;
      if (pages) state.tabs = normTabs(pages);
      if (opts && typeof opts.active === "number") {
        var n = pageCount();
        state.page = Math.max(0, Math.min(n - 1, intOf(opts.active, 0)));
      }
      syncBar();
      applySlides(false);
    } catch (e) { /* a render must never throw */ }
  }

  /* ── carousel (transform is the single source of truth — §5) ────────────── */
  function slideW() {
    var s = byId("sbSet");
    return (s && s.clientWidth) ? s.clientWidth : 0;
  }
  function applySlides(animate) {
    var sl = byId("sbSlides");
    if (!sl) return;
    var px = (state.slidesPx != null) ? state.slidesPx : (-state.page * slideW());
    sl.style.transform = "translateX(" + px + "px)";
    if (animate) sl.classList.remove("drag");
    else sl.classList.add("drag");
  }

  function syncBar() {
    var nm = byId("sbName");
    if (nm && !state.rename) nm.textContent = pageName(state.page);
    var sub = byId("sbSub");
    if (sub) {
      var txt = (state.page + 1) + " of " + pageCount();
      var c = slotCount(state.page);
      if (c != null) txt += " \u00b7 " + c + "/9 slots";
      sub.textContent = txt;
    }
    /* ✕ deletes the CURRENT page (§2.10) but not below the 3-page floor: hide
       and disable it there so the affordance can never be mis-clicked. */
    var del = byId("sbDel");
    if (del) {
      var locked = pageCount() <= MIN_PAGES;
      del.disabled = locked;
      if (locked) del.setAttribute("aria-disabled", "true");
      else del.removeAttribute("aria-disabled");
    }
    /* ＋ hides at the 16-page ceiling (§2.9). `hidden` alone loses to
       `.sbarrow{display:grid}` in app.css, so set the inline display too. */
    var add = qs(".sbarrow.add");
    if (add) {
      var full = pageCount() >= MAX_PAGES;
      add.style.display = full ? "none" : "";
      if (full) add.setAttribute("aria-hidden", "true");
      else add.removeAttribute("aria-hidden");
    }
  }

  function gotoPage(i, animate) {
    var n = pageCount();
    var p = Math.max(0, Math.min(n - 1, intOf(i, 0)));
    state.page = p;
    state.slidesPx = null;
    applySlides(!!animate);
    syncBar();
  }

  function setActivePage(i, animate) {
    try { gotoPage(i, animate !== false); } catch (e) {}
  }

  function fire(list, a, b) {
    for (var i = 0; i < list.length; i++) { try { list[i](a, b); } catch (e) {} }
  }

  /* page switch + the (gesture-driven) slot read for the newly active page */
  function goTo(i, animate) {
    gotoPage(i, animate !== false);
    loadSlots(state.page);
  }

  /* step by `dir` pages, clamped to the board (used by the wheel) */
  function stepPage(dir) {
    var n = pageCount();
    if (n < 2) return;
    var want = state.page + (dir > 0 ? 1 : -1);
    if (want < 0 || want > n - 1) return;                 /* no wrap on the wheel */
    if (want === state.page) return;
    fire(hooks.act, want);
    goTo(want, true);
  }

  /* ── routes ─────────────────────────────────────────────────────────────── */
  function loadTabs() {
    return read(getR("/api/soundboard/tabs"), function (res) {
      var t = normTabs((res.data || {}).tabs);
      if (!t.length) return;
      state.tabs = t;
      if (state.page > t.length - 1) state.page = t.length - 1;
      renderPages(null, { pages: tabsList(), active: state.page });
      renderSlots();
    });
  }

  /* loadSlots([page][, data]) — load that page's 9 slots into the cache and
     repaint. Does NOT change the active page (a page switch goes through
     goTo).

     `data` is the ALREADY-READ `/api/soundboard/slots` payload: the pop-out
     (panels/soundboard-popout.js) reads its own page and hands the result here
     so the SHARED cache this module's placement / ✎ paths read is fed on the
     pop-out surface too — without a second wire call (the hidden-grid seam,
     MAJOR-3). Passing `data` therefore performs NO fetch. */
  function loadSlots(page, data) {
    var p = intOf(page, state.page);
    if (p < 0 || p >= pageCount()) p = state.page;
    var m = models();
    if (data) {                                  /* pre-read payload: cache only */
      state.slots[p] = (typeof m.slots === "function") ? m.slots(data) : [];
      if (p === state.page) { renderSlots(); syncBar(); }
      return null;
    }
    return read(getR("/api/soundboard/slots", { page: p }), function (res) {
      state.slots[p] = (typeof m.slots === "function") ? m.slots(res.data || {}) : [];
      if (p === state.page) { renderSlots(); syncBar(); }
    });
  }

  function refresh() {
    state.slots = {};
    state.hydrated = true;
    loadTabs();
    return loadSlots(state.page);
  }

  function currentPage() { return state.page; }

  function markPad(page, index, on, ripple) {
    var k = key(page, index);
    if (on) state.playing[k] = true; else delete state.playing[k];
    var d = padAt(page, index);
    if (d) {
      if (on) {
        ensureAuroraHost(d);
        d.classList.add("play");
        if (ripple) {
          var rp = d.querySelector(".ripple");
          if (rp) { rp.style.animation = "none"; void rp.offsetWidth; rp.style.animation = ""; }
        }
      } else {
        d.classList.remove("play");
      }
    }
    paintPlayState();
  }

  function paintPlayState() {
    var el = byId("sbPlayState");
    if (!el) return;
    var n = 0;
    for (var k in state.playing) if (Object.prototype.hasOwnProperty.call(state.playing, k)) n++;
    el.textContent = n ? (n + " playing") : "stopped";
  }

  var lastPlayTimer = null;
  function play(page, index) {
    var p = (typeof page === "number") ? page : state.page;
    var i = intOf(index, -1);
    if (i < 0 || i >= PAGE_SIZE) return null;
    markPad(p, i, true, true);                     /* instant feedback (§2.6) */
    if (lastPlayTimer) clearTimeout(lastPlayTimer);
    lastPlayTimer = setTimeout(paintPlayState, HOLD_MS_GHOST);
    var a = aurora();
    if (a && typeof a.attach === "function") {
      var el2 = padAt(p, i);
      if (el2) { try { a.attach(el2, { seed: seed(p, i) }); } catch (e) {} }
    }
    return write(postR("/api/soundboard/play", { page: p, index: i }), null, function () {
      markPad(p, i, false, false);                 /* revert on failure */
    }, "Soundboard play");
  }

  function clear(page, index) {
    var p = (typeof page === "number") ? page : state.page;
    var i = intOf(index, -1);
    if (i < 0 || i >= PAGE_SIZE) return null;
    return write(postR("/api/soundboard/clear", { page: p, index: i }), function () {
      ok("Cleared pad " + (i + 1));
      delete state.slots[p];                       /* re-read: proof, not a guess */
      loadSlots(p);
    }, null, "Soundboard clear");
  }

  /* PF-ux-11: clearing a pad is destructive and (unlike delete-page) used to
     POST straight away. The UI now routes through this confirm; `clear` stays
     the raw writer for the frozen API. */
  function confirmClear(page, index) {
    var p = (typeof page === "number") ? page : state.page;
    var i = intOf(index, -1);
    if (i < 0 || i >= PAGE_SIZE) return null;
    var pad = padAt(p, i);
    var nm = (pad && pad.getAttribute) ? (pad.getAttribute("data-name") || "") : "";
    showDialog({
      title: "Clear this slot?",
      message: nm ? ("\u201c" + nm + "\u201d will be removed from pad " + (i + 1) + ".")
                  : ("The sound on pad " + (i + 1) + " will be removed."),
      detail: "The sound file on disk is kept.",
      confirmText: "Clear",
      cancelText: "Cancel",
      danger: true,
      onAccept: function () { clear(p, i); }
    });
    return null;
  }

  function stopAll() {
    return write(postR("/api/soundboard/stop-all", {}), function () {
      clearPlayingLocal();
      ok("Stopped all sounds");
    }, null, "Stop all");
  }

  function clearPlayingLocal() {
    state.playing = {};
    var pads = allPads();
    for (var i = 0; i < pads.length; i++) {
      if (pads[i] && pads[i].classList) pads[i].classList.remove("play");
    }
    var a = aurora();
    if (a && typeof a.sync === "function") { try { a.sync([]); } catch (e) {} }
    paintPlayState();
  }

  /* ── output target + main mix (§2.16–19) ─────────────────────────────────
     The markup now lives in the SETTINGS pane (Agent D owns the controls).
     These setters stay exported and paint those elements by selector/id. */
  function sinkOf(targetOrLabel) {
    var s = String(targetOrLabel == null ? "" : targetOrLabel).trim().toLowerCase();
    if (s === "aux" || s === "pulseforge_aux" || s.indexOf("aux") >= 0) return SINKS.aux;
    return SINKS.stream;   /* Stream is the fallback (default target) */
  }
  function tagOf(sink) { return (sink === SINKS.aux) ? "aux" : "stream"; }

  function paintOutput() {
    var aux = qs('.sbxor[data-t="aux"]');
    var st = qs('.sbxor[data-t="stream"]');
    var isAux = (state.output === "aux");
    if (aux) {
      aux.classList.toggle("on", isAux);
      aux.setAttribute("aria-pressed", String(isAux));
    }
    if (st) {
      st.classList.toggle("on", !isAux);
      st.setAttribute("aria-pressed", String(!isAux));
    }
  }

  function setOutput(targetOrLabel) {
    var sink = sinkOf(targetOrLabel);
    var tag = tagOf(sink);
    /* PF-bug-1: NO speculative `tag === state.output` no-op. state.output used to
       never be hydrated from the server, so that early return silently swallowed
       the first switch after a restart (the server stayed on Aux while the pill
       flipped back on the next pane open). The POST is idempotent; read back the
       server's truth instead. */
    var w = outWriteBegin();        /* PF-bug-1: writes beat reads + newer write wins */
    var prev = state.output;
    state.output = tag;
    paintOutput();                                  /* optimistic XOR flip */
    return write(postR("/api/soundboard/output", { output: sink }), function (res) {
      w.settle();
      if (w.wseq !== w.S.writeSeq) return;          /* a newer write already repainted */
      var d = res.data || {};
      if (d.target) state.output = tagOf(sinkOf(d.target));   /* read back (§7.4) */
      paintOutput();
      ok("Output: " + (state.output === "aux" ? "Aux" : "Stream"));
    }, function () {
      w.settle();
      if (w.wseq !== w.S.writeSeq) return;          /* a newer write owns the paint */
      state.output = prev;
      paintOutput();
    }, "Soundboard output");
  }

  function paintMix() {
    var b = byId("sbMix");
    if (b) {
      b.classList.toggle("on", !!state.mix);
      b.classList.toggle("off", !state.mix);
      b.setAttribute("aria-pressed", String(!!state.mix));
    }
    var t = byId("sbMixTxt");
    if (t) t.textContent = state.mix ? "On" : "Off";
    var s = byId("sbMixState");
    if (s) s.textContent = state.mix ? "on \u2014 you hear the sounds" : "off \u2014 you hear nothing";
  }

  function setMainMix(enabled) {
    var want = !!enabled;
    var w = outWriteBegin();        /* PF-bug-6: writes beat reads + newer write wins */
    var prev = state.mix;
    state.mix = want;
    paintMix();
    return write(postR("/api/soundboard/main-mix", { enabled: want ? "true" : "false" }), function (res) {
      w.settle();
      if (w.wseq !== w.S.writeSeq) return;        /* a newer write already repainted */
      var d = res.data || {};
      if (typeof d.enabled === "boolean") state.mix = d.enabled;   /* read back */
      paintMix();
      ok("Main mix " + (state.mix ? "on" : "off"));
    }, function () {
      w.settle();
      if (w.wseq !== w.S.writeSeq) return;
      state.mix = prev;
      paintMix();
    }, "Main mix");
  }

  /* ── master volume (§2.20, §7.8) ────────────────────────────────────────── */
  function paintMaster(v) {
    var lab = byId("sbMasterV");
    if (!lab) return;
    var n = parseFloat(v);
    if (!isFinite(n)) return;
    lab.textContent = Math.round(n) + "%";
  }

  function setMasterVolume(v) {
    var n = parseFloat(v);
    if (!isFinite(n)) return null;
    n = Math.max(0, Math.min(100, Math.round(n)));
    paintMaster(n);                                  /* optimistic while in flight */
    return write(postR("/api/soundboard/master-volume", { value: n }), function (res) {
      var d = res.data || {};
      var back = (typeof d.volume === "number") ? d.volume : null;
      var pct = (back == null) ? n : Math.round(back > 1 ? back : back * 100);
      var el = byId("sbMaster");
      if (el) el.value = String(pct);
      paintMaster(pct);                              /* paints the value SENT */
    }, null, "Master volume");
  }

  /* ── pages: add / rename / delete ───────────────────────────────────────── */
  function addTab() {
    if (pageCount() >= MAX_PAGES) { err("Page limit reached (16)"); return null; }
    return write(postR("/api/soundboard/tab/add", {}), function (res) {
      var d = res.data || {};
      if (d.status && d.status !== "ok") { err("New page refused"); return; }
      var t = normTabs(d.tabs);
      if (t.length) state.tabs = t;
      var idx = intOf(d.index, pageCount() - 1);
      fire(hooks.add);
      renderPages(null, { pages: tabsList(), active: idx });
      goTo(idx, true);
      ok("New page created");
    }, null, "Add page");
  }

  function renameTab(index, name) {
    var i = intOf(index, -1);
    if (i < 0) return null;
    var nm = String(name == null ? "" : name).trim().slice(0, NAME_MAX);
    if (!nm) { err("Page name cannot be empty"); return null; }
    return write(postR("/api/soundboard/tab/rename", { index: i, name: nm }), function (res) {
      var d = res.data || {};
      if (d.status && d.status !== "ok") { err("Rename refused"); return; }
      var final = d.name || nm;
      var t = normTabs(d.tabs);
      if (t.length) state.tabs = t;
      else if (state.tabs && state.tabs[i]) state.tabs[i].name = final;
      fire(hooks.ren, i, final);
      renderPages(null, { pages: tabsList(), active: state.page });
      syncBar();
      ok("Page renamed to \u201c" + final + "\u201d");
    }, null, "Rename page");
  }

  function askDisabled() {
    var s = window.PF && window.PF.store;
    if (s && typeof s.get === "function") {
      try {
        var v = s.get();
        if (v && typeof v.sbConfirm === "boolean") return v.sbConfirm;
      } catch (e) {}
    }
    try { return localStorage.getItem(ASK_KEY) === "1"; } catch (e) { return false; }
  }
  function setAskDisabled(v) {
    var s = window.PF && window.PF.store;
    if (s && typeof s.set === "function") { try { s.set({ sbConfirm: !!v }); } catch (e) {} }
    try { localStorage.setItem(ASK_KEY, v ? "1" : "0"); } catch (e) {}
  }

  /* Low-level writer; `deleteTab` keeps this raw behaviour for old callers. */
  function performDeleteTab(index) {
    var i = intOf(index, -1);
    if (i < 0) return null;
    return write(postR("/api/soundboard/tab/delete", { index: i }), function (res) {
      var d = res.data || {};
      if (d.status && d.status !== "ok") {
        err("Page not deleted (the backend refused it)");
        return;
      }
      var t = normTabs(d.tabs);
      if (t.length) state.tabs = t;
      fire(hooks.del, i);
      state.slots = {};                              /* indices shift */
      var p = Math.max(0, Math.min(pageCount() - 1, state.page));
      renderPages(null, { pages: tabsList(), active: p });
      goTo(p, true);
      ok("Page removed");
    }, null, "Delete page");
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
      dontAsk: true,
      onAccept: function () { performDeleteTab(i); }
    });
  }

  /* §2.10: an EMPTY page deletes with no confirmation; a page WITH clips asks
     (with "Don't ask again"). The emptiness probe is a gesture-driven read. */
  function requestDeleteTab(index) {
    var i = intOf(index, -1);
    if (i < 0 || i >= pageCount()) return null;
    if (pageCount() <= MIN_PAGES) { err("Keep at least " + MIN_PAGES + " pages"); return null; }
    var probe = getR("/api/soundboard/slots", { page: i });
    if (!probe || typeof probe.then !== "function") { confirmDelete(i); return null; }
    return probe.then(function (res) {
      var m = models();
      var slots = (res && res.ok && typeof m.slots === "function") ? m.slots(res.data || {}) : null;
      if (!slots) { confirmDelete(i); return; }      /* unknown ⇒ ask, never guess */
      var n = 0;
      for (var k = 0; k < slots.length; k++) if (slots[k] && slots[k].set) n++;
      if (n === 0) { performDeleteTab(i); return; }
      if (askDisabled()) { performDeleteTab(i); return; }
      confirmDelete(i);
    }, function () { confirmDelete(i); });
  }

  /* ── in-UI confirmation dialog (never a native popup — SPEC §7.1) ─────────
     Reuses the template's own .pop/.ph2/.pb/.btnrow/.btn/.ck classes. Nothing
     is added to index.html; at rest no node exists (pixel-safe). */
  function el(tag, cls, txt) {
    var e = document.createElement(tag || "div");
    if (cls) e.className = cls;
    if (txt != null) e.textContent = txt;
    return e;
  }

  /* ── PLACEMENT BANNER (round 8, SPEC §2.21–2.23) ─────────────────────────
     A BODY-LEVEL, position:fixed prompt shown while a placement is armed. It is
     built DYNAMICALLY with inline styles + existing tokens/classes — exactly
     like showDialog() builds its overlay — so it needs NO index.html or app.css
     change and works on BOTH live surfaces: the pop-out OS window (#popSb) and
     the main-window wing pane. It shows the clip name, the placement hint, and
     ONE button — the explicit non-placement choice (§2.23): it saves the audio
     file to the folder (mode=save, no pad touched) and then disarms.
     ONE instance max: re-arming UPDATES the same node, never stacks.
     Showed/hidden by paintPlace(), so disarmPlacement() hides it and a
     successful placeAt() (which disarms) hides it too. */
  function hideBanner() {
    var b = state.banner;
    if (b && b.parentNode) b.parentNode.removeChild(b);
    state.banner = null;
  }
  function showBanner(id, name) {
    var b = state.banner;
    if (!b || !b.parentNode) {
      b = el("div", "pf-place-banner");
      b.id = "sbPlaceBanner";
      b.setAttribute("role", "status");
      b.setAttribute("aria-live", "polite");
      b.style.cssText = "position:fixed;left:50%;bottom:18px;transform:translateX(-50%);"
        + "z-index:65;display:flex;align-items:center;gap:12px;"
        + "max-width:min(680px,92vw);padding:10px 12px;border:1px solid var(--line2);"
        + "border-radius:12px;background:linear-gradient(180deg,var(--s1),var(--win));"
        + "box-shadow:0 14px 34px -14px rgba(0,0,0,.9);color:var(--tx)";
      var txt = el("div", "pf-place-txt");
      txt.style.cssText = "display:flex;flex-direction:column;gap:2px;min-width:0";
      var nm = el("div", "pf-place-name");
      nm.style.cssText = "font-size:12px;font-weight:700;white-space:nowrap;"
        + "overflow:hidden;text-overflow:ellipsis";
      var hint = el("div", "pf-place-hint");
      hint.style.cssText = "font-size:11px;color:var(--txd)";
      hint.textContent = "Click an empty pad to assign \u00b7 hold a used pad to replace";
      txt.appendChild(nm);
      txt.appendChild(hint);
      var save = el("button", "btn pfc-save", "Don't assign \u2014 save file");
      save.type = "button";
      save.addEventListener("click", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        var pl = state.place || {};
        var clip = { id: pl.id, name: pl.name };   /* the armed clip, verbatim */
        hideBanner();                              /* instant: it is going away */
        saveToFolder(clip);                        /* mode=save — no pad touched */
        disarmPlacement(true);                     /* hide lighting; already saved */
      });
      b.appendChild(txt);
      b.appendChild(save);
      b.__pfNm = nm;                               /* keep the name node (no re-query) */
      state.banner = b;
    }
    if (b.__pfNm) b.__pfNm.textContent = (name && String(name)) ? String(name) : "Untitled clip";
    if (document.body && b.parentNode !== document.body) document.body.appendChild(b);
    return b;
  }

  /* PF-ux-3: dialog semantics + focus management for the in-UI confirms
     (sound-browser's modal is the reference pattern). Sets role=dialog /
     aria-modal, moves focus to the first control, traps Tab inside the card,
     closes on Escape (the cancel path), and restores focus on close.
     The keydown handler SELF-DETACHES the moment its overlay leaves the
     document, so any caller that removes the node without calling teardown()
     cannot leak a global Tab trap. */
  var modalSeq = 0;
  function wireModal(ov, card, onCancel) {
    modalSeq++;
    card.setAttribute("role", "dialog");
    card.setAttribute("aria-modal", "true");
    var t2 = card.querySelector(".t2");
    if (t2) {
      if (!t2.id) t2.id = "pf-modal-title-" + modalSeq;
      card.setAttribute("aria-labelledby", t2.id);
    }
    var prevFocus = null;
    try { prevFocus = document.activeElement; } catch (e) {}

    function attached() {
      try {
        if (ov && typeof ov.isConnected === "boolean") return ov.isConnected;
        return !!(document.documentElement && document.documentElement.contains(ov));
      } catch (e) { return false; }
    }
    function focusables() {
      var list = card.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])');
      var out = [];
      for (var i = 0; i < list.length; i++) if (!list[i].disabled) out.push(list[i]);
      return out;
    }
    function teardown() {
      try { document.removeEventListener("keydown", onKey, true); } catch (e) {}
      if (prevFocus && prevFocus.focus) { try { prevFocus.focus(); } catch (e) {} }
    }
    function onKey(e) {
      /* the overlay was torn out by a caller that bypassed close(): stop
         trapping Tab (and drop the listener) immediately. */
      if (!attached()) { teardown(); return; }
      var k = e && e.key;
      if (k === "Escape" || k === "Esc") {
        if (e.preventDefault) e.preventDefault();
        if (e.stopPropagation) e.stopPropagation();
        if (onCancel) { try { onCancel(); } catch (x) {} }
        return;
      }
      if (k !== "Tab") return;
      var f = focusables();
      if (!f.length) { if (e.preventDefault) e.preventDefault(); return; }
      var first = f[0], last = f[f.length - 1];
      var active = document.activeElement;
      var inside = !!(card.contains && active && card.contains(active));
      if (e.shiftKey) {
        if (!inside || active === first) { if (e.preventDefault) e.preventDefault(); last.focus(); }
      } else if (!inside || active === last) {
        if (e.preventDefault) e.preventDefault(); first.focus();
      }
    }
    document.addEventListener("keydown", onKey, true);
    try { var f0 = focusables(); if (f0.length) f0[0].focus(); } catch (e) {}
    return { teardown: teardown };
  }

  function showDialog(opts) {
    opts = opts || {};
    var modal = null;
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

    var row = null;
    if (opts.dontAsk) {
      row = el("label", "ck pfc-dontask");
      row.appendChild(el("span", "box", "\u2713"));
      row.appendChild(el("span", "nm", "Don't ask again"));
      row.addEventListener("click", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        row.classList.toggle("on");
        setAskDisabled(row.classList.contains("on"));
      });
      body.appendChild(row);
    }

    var btns = el("div", "btnrow");
    btns.appendChild(el("div", "sp"));
    var cancel = el("button", "btn pfc-cancel", opts.cancelText || "Cancel");
    var accept = el("button", "btn pfc-accept" + (opts.danger ? " dng" : ""), opts.confirmText || "OK");
    cancel.addEventListener("click", function (e) {
      if (e && e.preventDefault) e.preventDefault();
      close();
      if (opts.onCancel) { try { opts.onCancel(); } catch (x) {} }
    });
    accept.addEventListener("click", function (e) {
      if (e && e.preventDefault) e.preventDefault();
      if (opts.dontAsk && row) setAskDisabled(row.classList.contains("on"));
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

    function close() {
      if (modal) { modal.teardown(); modal = null; }
      if (ov.parentNode) ov.parentNode.removeChild(ov);
    }

    if (document.body) document.body.appendChild(ov);
    modal = wireModal(ov, card, function () {
      close();
      if (opts.onCancel) { try { opts.onCancel(); } catch (x) {} }
    });
    /* PF-ux-3: a caller may add its own controls and dismiss the overlay itself
       (see offerExportChoice) — exposing close() lets it tear the trap down. */
    ov.__pfClose = close;
    return ov;
  }

  /* ── inline page rename (§2.12) ─────────────────────────────────────────── */
  function startRename() {
    if (state.rename) return;
    var nm = byId("sbName");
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
    row.insertBefore(inp, nm.nextSibling);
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
    syncBar();
  }

  function commitRename() {
    var r = state.rename;
    if (!r) return;
    var v = String(r.input && r.input.value || "").trim().slice(0, NAME_MAX);
    var was = pageName(state.page);
    cancelRename();
    if (!v || v === was) return;
    renameTab(state.page, v);
  }

  /* ── pointer: long press (empty pads) + BOARD-drag/pan (§2.14, §5) ──────── */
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

  function onSetPointerDown(e) {
    if (e.button != null && e.button !== 0) return;
    var t = e.target;
    if (!t || !t.closest) return;
    var pad = t.closest(".pad");
    /* ── placement long-press (§2.22) ───────────────────────────────────────
       While PLACEMENT is armed, an OCCUPIED pad is overwritten ONLY on a
       long-press (≥HOLD_MS, cancelled on MOVE_PX movement); a plain click on
       it still PLAYS. An EMPTY pad PLACES on the plain click (handled in
       onSlidesClick) and is NOT a browser long-press while armed. */
    if (pad && state.place) {
      if (!isSet(pad)) {
        /* the empty-pad browser long-press is suppressed: that click places */
        cancelPress();
      } else {
        var pp = intOf(pad.getAttribute("data-page"), state.page);
        var pi = intOf(pad.getAttribute("data-index"), -1);
        cancelPress();
        var rec2 = { pad: pad, page: pp, index: pi, x: e.clientX, y: e.clientY, timer: null };
        rec2.timer = setTimeout(function () {
          state.press = null;
          if (pad.classList) pad.classList.remove("press");
          state.moved = 0;                       /* a matured press is not a pan */
          state.swallowUntil = Date.now() + 700;  /* the release must not play */
          placeAt(pp, pi, { overwrite: true });   /* overwrite on long-press */
        }, HOLD_MS);
        state.press = rec2;
        if (pad.classList) pad.classList.add("press");
      }
    } else if (pad && !isSet(pad)) {
      var page = intOf(pad.getAttribute("data-page"), state.page);
      var index = intOf(pad.getAttribute("data-index"), -1);
      cancelPress();
      var rec = { pad: pad, page: page, index: index, x: e.clientX, y: e.clientY, timer: null };
      rec.timer = setTimeout(function () {
        state.press = null;
        if (pad.classList) pad.classList.remove("press");
        openBrowser(page, index);                    /* §2.3 long press */
      }, HOLD_MS);
      state.press = rec;
      if (pad.classList) pad.classList.add("press");
    }
    /* REWORK 2: the BOARD is the carousel — a press ANYWHERE inside #sbSet
       (pads included) starts the pan. The old strip drag lived on the page
       button, so a drag that began over a button died; this one cannot. */
    state.moved = 0;
    state.drag = {
      x: e.clientX,
      base: (state.slidesPx != null) ? state.slidesPx : (-state.page * slideW()),
      moved: 0
    };
    var sl = byId("sbSlides");
    if (sl) sl.classList.add("drag");
  }

  function onPointerMove(e) {
    var d = state.drag;
    if (d) {
      var dx = e.clientX - d.x;
      var ad = Math.abs(dx);
      if (ad > d.moved) d.moved = ad;
      state.slidesPx = d.base + dx;
      var sl = byId("sbSlides");
      if (sl) {
        sl.style.transform = "translateX(" + state.slidesPx + "px)";
        sl.classList.add("drag");
      }
    }
    var p = state.press;
    if (p && (Math.abs(e.clientX - p.x) > MOVE_PX || Math.abs(e.clientY - p.y) > MOVE_PX)) { cancelPress(); return; }
    /* a pointer that leaves the pad also cancels (§2.3: no movement ⇒ still a press) */
    if (p && outsidePad(p.pad, e.clientX, e.clientY)) cancelPress();
  }

  function outsidePad(pad, x, y) {
    if (!pad || typeof pad.getBoundingClientRect !== "function") return false;   /* unknown ⇒ don't cancel */
    if (typeof x !== "number" || typeof y !== "number") return false;
    var r = null;
    try { r = pad.getBoundingClientRect(); } catch (e) { return false; }
    if (!r || (!r.width && !r.height)) return false;                            /* unmeasurable ⇒ don't cancel */
    return (x < r.left || x > r.right || y < r.top || y > r.bottom);
  }

  function onPointerUp() {
    /* release always ends a pending long press (a press that MATURED already
       cleared itself in its own timer) */
    cancelPress();
    var d = state.drag;
    if (!d) return;
    state.drag = null;
    state.moved = d.moved;                           /* click guard (§2.6) */
    var sl = byId("sbSlides");
    if (sl) sl.classList.remove("drag");
    var px = state.slidesPx;
    state.slidesPx = null;
    if (px == null) { applySlides(true); return; }   /* no movement: never re-target */
    var w = slideW();
    var idx = w ? Math.round(-px / w) : state.page;
    idx = Math.max(0, Math.min(pageCount() - 1, idx));
    if (idx !== state.page) { fire(hooks.act, idx); goTo(idx, true); }
    else applySlides(true);
  }

  function onPointerCancel() {
    state.drag = null;
    cancelPress();
    applySlides(true);
  }

  /* WHEEL over the board switches page: accumulate so a trackpad flick is one
     deliberate step, then lock briefly (never jittery). */
  function onWheel(e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest("#sbSet")) return;
    if (e.ctrlKey) return;                            /* let the OS zoom */
    var now = Date.now();
    if (now < state.wheelLock) { if (e.preventDefault) e.preventDefault(); return; }
    state.wheelAcc += (e.deltaY || 0);
    if (e.preventDefault) e.preventDefault();
    if (Math.abs(state.wheelAcc) >= WHEEL_STEP) {
      var dir = state.wheelAcc > 0 ? 1 : -1;
      state.wheelAcc = 0;
      state.wheelLock = now + WHEEL_LOCK;
      stepPage(dir);
    }
  }

  /* ── clicks ─────────────────────────────────────────────────────────────── */
  function onSlidesClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (state.moved > DRAG_PX) { state.moved = 0; return; }   /* a pan, not a click */
    /* The release that ENDS a matured overwrite long-press must not also PLAY
       the pad it just replaced (the drop repaints the board, so the click can
       land on the FRESH node). One short window, then it clears itself. */
    if (state.swallowUntil && Date.now() < state.swallowUntil) { state.swallowUntil = 0; return; }
    state.swallowUntil = 0;
    var ask = t.closest(".ph span");
    if (!ask) ask = t.closest(".ph");          /* tolerate a click on the .ph wrapper */
    if (ask) {
      var pad0 = ask.closest(".pad");
      var p0 = intOf(pad0 && pad0.getAttribute("data-page"), state.page);
      var i0 = intOf(pad0 && pad0.getAttribute("data-index"), -1);
      if (isClearSpan(ask)) {
        confirmClear(p0, i0);                   /* PF-ux-11: destructive ⇒ confirm */
      } else {
        openClipAt(p0, i0);                     /* ✎ = "Edit clip" (§4.4) */
      }
      return;
    }
    var pad = t.closest(".pad");
    if (!pad) return;
    var page = intOf(pad.getAttribute("data-page"), state.page);
    var index = intOf(pad.getAttribute("data-index"), -1);
    if (!isSet(pad)) {
      /* §2.21–22: while placement is armed an EMPTY pad is a drop target; a
         plain click PLACES there. Otherwise the empty pad is inert on a plain
         click (its gesture is the long-press → sound browser). */
      if (state.place && index >= 0) placeAt(page, index, { overwrite: false });
      return;
    }
    if (index >= 0) play(page, index);              /* ANY click type plays (§2.6) */
  }

  /* Which .ph affordance is this? ✕ = clear, ✎ = edit clip. Prefer the title,
     then the glyph, then fall back to the position (the markup ships ✎ then ✕). */
  function isClearSpan(span) {
    if (!span) return false;
    if (/clear/i.test(span.getAttribute("title") || "")) return true;
    if ((span.textContent || "").indexOf("\u2715") >= 0) return true;
    if (/edit|rename/i.test(span.getAttribute("title") || "")) return false;
    var sibs = span.parentNode ? span.parentNode.querySelectorAll("span") : [];
    if (sibs && sibs[1] === span) return true;
    return false;
  }

  /* PF-ux-2/4: keyboard parity for the board. Enter/Space on a pad plays it
     (or opens the browser on an empty pad, or places while armed); Enter/Space
     on ✎/✕ edits/clears; Left/Right step pages (the keyboard equivalent of the
     wheel/pan). Bound on #sbSet so it runs before the generic shell handler. */
  function onSetKeyDown(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var k = e.key;
    var activate = (k === "Enter" || k === " " || k === "Spacebar");

    var ask = t.closest(".ph span");
    if (ask) {
      if (!activate) return;
      if (e.preventDefault) e.preventDefault();
      if (e.stopPropagation) e.stopPropagation();
      var padA = ask.closest(".pad");
      var pA = intOf(padA && padA.getAttribute("data-page"), state.page);
      var iA = intOf(padA && padA.getAttribute("data-index"), -1);
      if (isClearSpan(ask)) confirmClear(pA, iA);
      else openClipAt(pA, iA);
      return;
    }

    var pad = t.closest(".pad");
    if (!pad) return;
    var p = intOf(pad.getAttribute("data-page"), state.page);
    var i = intOf(pad.getAttribute("data-index"), -1);

    if (activate) {
      if (e.preventDefault) e.preventDefault();
      if (e.stopPropagation) e.stopPropagation();
      if (!isSet(pad)) {
        if (state.place && i >= 0) placeAt(p, i, { overwrite: false });
        else openBrowser(p, i);                 /* empty pad ⇒ browse (PF-ux-2) */
      } else if (i >= 0) {
        play(p, i);                             /* filled pad ⇒ play */
      }
      return;
    }
    if (k === "ArrowLeft" || k === "ArrowRight") {
      if (e.preventDefault) e.preventDefault();
      if (e.stopPropagation) e.stopPropagation();
      var before = state.page;
      stepPage(k === "ArrowRight" ? 1 : -1);
      if (state.page !== before && i >= 0) {    /* keep focus on the same slot */
        var np = padAt(state.page, i);
        if (np && np.focus) { try { np.focus(); } catch (x) {} }
      }
    }
  }

  /* page nav: ‹ › step (wrapping a page-step naturally), ＋ adds, ✕ deletes the
     CURRENT page through the existing gated path. */
  function onNavClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var b = t.closest(".sbarrow[data-nav]");
    if (!b) return;
    var d = b.getAttribute("data-nav");
    if (d === "add") { addTab(); return; }
    var n = pageCount();
    var want = (d === "prev") ? state.page - 1 : state.page + 1;
    if (want < 0 || want > n - 1) {                    /* wrap-around for the arrows */
      want = (d === "prev") ? n - 1 : 0;
    }
    fire(hooks.act, want);
    goTo(want, true);
  }

  function onDeleteClick(e) {
    if (e && e.preventDefault) e.preventDefault();
    requestDeleteTab(state.page);                      /* current page, gated (§2.10) */
  }

  function onMasterInput(e) {
    var el2 = e.target;
    if (!el2 || !el2.value) return;
    paintMaster(el2.value);                            /* live label while sliding */
  }
  function onMasterChange(e) {
    var el2 = e.target;
    if (!el2) return;
    setMasterVolume(el2.value);
  }

  /* ── hydrate + live state ───────────────────────────────────────────────── */
  /* PF-bug-1/PF-bug-6: the output target + main-mix live on the server. The GET
     route is `GET /api/soundboard/output` (web_server.py) and returns
     {"target": "pulseforge_aux|pulseforge_stream", "main_mix": bool} — one read
     yields both writes. This module keeps its own copy because setOutput's
     optimistic XOR paint and the pills depend on it, so it MUST be hydrated
     from that endpoint on load and re-read when the server nudges a changed
     surface. Quiet: a missing route (the pixel harness 404s every /api path)
     must never toast or blank the pane. */
  function loadOutputState() {
    var S = outSync();
    var rseq = ++outReadSeq;    /* PF-bug-1: newest read wins (per module) */
    var sseq = S.settleSeq;     /* writes that settle after this read invalidate it */
    return read(getR("/api/soundboard/output"), function (res) {
      if (!outReadFresh(S, rseq, sseq)) return;   /* writes beat reads; stale reads are dropped */
      var d = res.data || {};
      if (d.target !== undefined && d.target !== null) state.output = tagOf(sinkOf(d.target));
      if (typeof d.main_mix === "boolean") state.mix = d.main_mix;
      paintOutput();
      paintMix();
    });
  }

  function hydrate() {
    state.hydrated = true;
    hookPlaced();
    loadTabs();
    loadSlots(state.page);
    loadOutputState();          /* PF-bug-1: hydrate the real output/main-mix (was never read) */
  }

  var hydratedOnce = false;
  function onRailClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (!t.closest('.bm[data-p="sb"]')) return;
    if (hydratedOnce) return;                          /* reads on gesture only */
    hydratedOnce = true;
    hydrate();
  }

  function syncPads(list) {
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
    var pads = allPads();          /* paint whichever surface is live */
    for (var k = 0; k < pads.length; k++) {
      var pad = pads[k];
      if (!pad || !pad.classList) continue;
      var kk = key(intOf(pad.getAttribute("data-page"), -1), intOf(pad.getAttribute("data-index"), -1));
      if (want[kk]) { ensureAuroraHost(pad); pad.classList.add("play"); }
      else pad.classList.remove("play");
    }
    paintPlayState();
  }

  function onWs(msg) {
    if (!msg) return;
    /* a tab mutation anywhere (add/delete/rename/MOVE, from the pop-out or the
       other surface) nudges `tabs`. The wing must follow, or a reorder made in
       the pop-out leaves the wing showing the stale order. Re-read server truth
       and KEEP the same page selected (found by name, since indices shift). */
    if (msg.type === "tabs") {
      var wasName = pageName(state.page);
      return read(getR("/api/soundboard/tabs"), function (res) {
        var t = normTabs((res.data || {}).tabs);
        if (!t.length) return;
        state.tabs = t;
        var n = t.length;
        var still = -1;
        for (var i = 0; i < t.length; i++) {
          var nmn = (t[i] && (t[i].name || t[i].title)) || "";
          if (nmn === wasName) { still = i; break; }
        }
        state.page = (still >= 0) ? still : Math.max(0, Math.min(n - 1, state.page));
        renderPages(null, { pages: tabsList(), active: state.page });
        renderSlots();
        syncBar();
        applySlides(false);
      });
    }
    if (msg.type === "slots") {
      /* a slot changed on ANOTHER surface (assign / clear): re-read this page's
         slots so a bind made in the pop-out appears here without a reopen. */
      return loadSlots(state.page);
    }
    /* PF-bug-6: the output bus / main mix changed on ANOTHER surface — re-read
       server truth so this surface's pills never go stale. The server-side
       broadcast that fires this is a REQUIRED PAIRED CHANGE (web_server.py POST
       /api/soundboard/output + /api/soundboard/main-mix must call broadcast_type
       ("soundboard-out")); until it lands the client is unaffected because it
       also hydrates on hydrate()/pane open. Accept "mix" as a tolerant alias. */
    if (msg.type === "soundboard-out" || msg.type === "mix") {
      return loadOutputState();
    }
    if (msg.type !== "soundboard") return;
    var d = msg.data || {};
    var a = aurora();
    if (a && typeof a.sync === "function") { try { a.sync(d.playing || []); } catch (e) {} }
    syncPads(d.playing || []);
  }
  /* ── init (PF.shell.boot calls ONLY this) ───────────────────────────────── */
  function init() {
    if (state.bound) return;
    state.bound = true;
    try {
      /* 1. resting structure: 3 slides × 9 empty pads, no I/O at all */
      state.page = intOf(state.page, 0);
      renderPages(null, { pages: tabsList(), active: state.page });
      renderSlots();
      paintOutput();
      paintMix();
      paintPlayState();
    } catch (e) { /* a resting render must never break boot */ }

    try {
      var slides = byId("sbSlides");
      if (slides && slides.addEventListener) slides.addEventListener("click", onSlidesClick, true);

      /* page nav (arrows + ＋) lives in the head — wire the HEAD once so both
         the name row and the tools row are covered. */
      var head = qs(".sbhead");
      if (head && head.addEventListener) head.addEventListener("click", onNavClick, true);

      /* ✕ = delete the CURRENT page through the gated path (§2.10) */
      var del = byId("sbDel");
      if (del && del.addEventListener) del.addEventListener("click", onDeleteClick);

      /* the BOARD is the carousel: drag from anywhere inside #sbSet (§5). */
      var set = byId("sbSet");
      if (set && set.addEventListener) {
        set.addEventListener("pointerdown", onSetPointerDown);
        set.addEventListener("keydown", onSetKeyDown);   /* PF-ux-2/4 */
        set.addEventListener("wheel", onWheel, { passive: false });
      }

      document.addEventListener("pointermove", onPointerMove);
      document.addEventListener("pointerup", onPointerUp);
      document.addEventListener("pointercancel", onPointerCancel);

      var ren = byId("sbRename");
      if (ren && ren.addEventListener) ren.addEventListener("click", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        startRename();
      });
      var nm = byId("sbName");
      if (nm && nm.addEventListener) nm.addEventListener("dblclick", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        startRename();
      });

      var master = byId("sbMaster");
      if (master && master.addEventListener) {
        master.addEventListener("input", onMasterInput);
        master.addEventListener("change", onMasterChange);
      }

      var stop = byId("btnStopAll");
      if (stop && stop.addEventListener) stop.addEventListener("click", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        stopAll();
      });

      /* Pop out (SPEC §4.3): ask the desktop host for a real OS window on the
         `sb` route. In a plain browser (or the pixel harness) there is no host
         bridge, so openPopout() returns false and we fall back to the info
         toast. Never throw: the whole call is guarded. */
      var pop = byId("btnPopOut");
      if (pop && pop.addEventListener) pop.addEventListener("click", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        var w = window.PF && window.PF.shell && window.PF.shell.window;
        var opened = false;
        if (w && typeof w.openPopout === "function") {
          try { opened = (w.openPopout("sb") === true); } catch (x) { opened = false; }
        }
        if (!opened) {
          info("Pop-out is a real OS window in the Qt host \u2014 not available in this browser view");
        }
      });

      /* the pane is opened by a rail bookmark click: that gesture hydrates */
      document.addEventListener("click", onRailClick, true);

      /* B's after-PLACE hook (§4.4). B lands later than D, so this is a
         TOLERANT reader: unavailable now, retried on every gesture that could
         discover it (tab switch, placement arm, hydration). */
      hookPlaced();

      /* an armed PLACEMENT must be escapable — Escape disarms it and clears the
         drop-target lighting. Binds only when placement is live, so it is inert
         at rest and adds no resting pixels. */
      document.addEventListener("keydown", function (e) {
        if (!state.place) return;
        if (e.key === "Escape" || e.keyCode === 27) {
          if (e.preventDefault) e.preventDefault();
          if (e.stopPropagation) e.stopPropagation();
          disarmPlacement(false);
        }
      }, true);

      /* live playing state (pads + counter) — a push-only subscriber */
      var w = window.PF && window.PF.ws;
      if (w && typeof w.subscribe === "function") { try { w.subscribe(onWs); } catch (e) {} }

      /* the carousel is measured in px: re-apply on resize (transform only) */
      window.addEventListener("resize", function () {
        if (state.drag) return;
        applySlides(true);
      });
    } catch (e) { /* wiring must never break boot */ }
  }

  /* ── frozen surface ─────────────────────────────────────────────────────── */
  window.PF = window.PF || {};
  window.PF.panels = window.PF.panels || {};
  window.PF.panels.soundboard = {
    init: init,
    loadTabs: loadTabs,
    loadSlots: loadSlots,
    renderSlots: renderSlots,
    padHTML: padHTML,
    padClass: padClass,
    play: play,
    clear: clear,
    stopAll: stopAll,
    setOutput: setOutput,
    setMainMix: setMainMix,
    setMasterVolume: setMasterVolume,
    addTab: addTab,
    renameTab: renameTab,
    requestDeleteTab: requestDeleteTab,
    refresh: refresh,
    currentPage: currentPage,
    renderPages: renderPages,
    setActivePage: setActivePage,
    onPageActivate: function (fn) { if (typeof fn === "function") hooks.act.push(fn); },
    onPageDelete: function (fn) { if (typeof fn === "function") hooks.del.push(fn); },
    onPageRename: function (fn) { if (typeof fn === "function") hooks.ren.push(fn); },
    onPageAdd: function (fn) { if (typeof fn === "function") hooks.add.push(fn); },
    deleteTab: performDeleteTab,
    /* ── export/placement surface (CLIP-EDITOR-SPEC §2.20–2.23, §4.4) ── */
    openClipAt: openClipAt,          /* ✎ on a filled pad → editor on THAT clip */
    showClipView: showClipView, showSbView: showSbView,
    armPlacement: armPlacement, disarmPlacement: disarmPlacement,
    placeAt: placeAt, placementState: placementState,
    placementSupport: placementSupport,
    offerExportChoice: offerExportChoice, saveToFolder: saveToFolder,
    showBanner: showBanner, hideBanner: hideBanner,   /* placement banner (§2.23) */
    SINKS: SINKS
  };
})();
