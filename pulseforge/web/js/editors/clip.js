/* PulseForge editors/clip.js — CLIP EDITOR REWORK (SPEC §4.1, §2.6–2.12, §2.27).

   SINGLE OWNER OF THE EDITOR (§4.1). panels/capture.js no longer reaches into
   `#popClip` (agent C deleted its takeover in parallel), so this module is the
   one and only owner of every editor target. `panelOwns()` is kept ONLY as a
   transitional no-op that always returns false — it exists so a stale sibling
   cannot resurrect the old "defer" branch, and it is never used to skip a
   handler. No editor target is registered twice.

   SURFACE: the pop-out (`#popClip`) mounted by hash `#clip`, in BOTH the main
   window (inline overlay) and the soundboard pop-out tab (the frozen shell's
   tab strip calls PF.editors.clip.show()). Pop-out surface (show/close/drag) is
   unchanged from the previous revision.

   NO AUTO-I/O AT REST (§6.2): init()/show()/openEditor() perform ZERO network
   calls — the resting render is byte-identical whether or not the backend
   answers. An EXPLICIT open (open(), or the tab strip / capture hand-off) does
   ONE quiet hydrate read so the surface shows real data (web-ui.md: a lazily
   opened surface loads on open); that read is absent in the resting harness.
   Every read happens on an explicit gesture, a tab/session open, or a WS nudge.

   REDESIGN (2026-10-19) — RESILIENT EDIT PATH (EDITOR-CONTRACTS.md §1, spec §5/§8):
   The editor's canonical state is now the shared `PF.editorDoc` store
   (core/editorDoc.js). Every MUTATING control applies LOCALLY FIRST through the
   store (`entry.local(patch)` at gesture start → `entry.commit()`), so the whole
   document is posted to `POST /api/edit/state` (subject + rev + op_id + trim +
   gain + ceiling_db + channels + solo_bank) and the server echo RECONCILES. The
   store coalesces, retries once, rev-guards, and drives undo/redo. This module
   subscribes to the store and repaints the DOM from the reconciled/optimistic
   doc on every change — so a failed or late response can no longer corrupt the
   surface (RC1/RC2), and there is NO state written inside a POST success callback.
   When the store is absent (a bare test harness), the legacy per-facet route is
   used as a tolerant fallback so nothing silently no-ops.

   ROUTES (all `/api/…`, POST params in the QUERY STRING, keys are the handler's
   exact names — the WIRE map in core/api.js is the single encoder):
     editor doc     POST /api/edit/state {doc}                 (THE write path)
     clip meta      GET  /api/soundboard/clip/info
     mix info       GET  /api/soundboard/mix/info
     waveform       GET  /api/soundboard/clip/waveform        → {peaks:[{peak,rms}]}
     trim (legacy)  POST /api/soundboard/clip/trim {start,end}   (test/legacy alias)
     mix trim       POST /api/soundboard/mix/trim {start?,end?,gain?,ceiling?}
     normalize      POST /api/clip/normalize {kind,id}        (SUBJECT-scoped → {gain})
     session load   POST /api/clip/load {id|path}             (via PF.clipSessions)
     preview/stop   POST /api/soundboard/clip/{play,stop}  ·  GET clip/playing
     audition       POST /api/soundboard/channel/{start,stop} {channel}
     publish        POST /api/soundboard/mix/publish {channels,name,overwrite,trim_start,trim_end,gain}
     discard        POST /api/soundboard/clip/clear
     assign         POST /api/soundboard/clip/assign {page,index}
     open file      POST /api/host/open-file                  (clip-sessions.js)

   CONTROL → STATE ROUTE (redesign; params ride the QUERY STRING):
     · trim drag / numeric / reset  → doc.trim          → POST /api/edit/state
     · level slider                 → doc.channels[ch].level   → POST /api/edit/state
     · IN / exclude toggle          → doc.channels[ch].excluded → POST /api/edit/state
     · S solo (a BANK)              → doc.channels + doc.solo_bank → POST /api/edit/state
     · mix/single gain slider       → doc.gain          → POST /api/edit/state
     · limiter ceiling slider       → doc.ceiling_db    → POST /api/edit/state
     · Normalize                    → POST /api/clip/normalize {kind,id}; the applied
                                      {gain} is routed back through the STORE.
     · transport / export / discard / open: legacy routes; state re-read via store.

   SUBJECT (P4): the doc's subject is `{kind:"mix"|"clip", id}` derived from the
   LOADED surface (`state.mode`), and hydrate is scoped to that subject — the
   incidental `user→pf` flip on a mix read is REMOVED.

   RC5: `state.mix` is NULLED on any non-mix load, so a single-clip trim can
   never operate on the previous mix's bounds.

   D8: the dead `#btnAudition` dispatcher branch and the unreferenced-but-exported
   `trimCommit` helper are DELETED. (D7: this comment no longer claims the level
   slider has no route or that loop is unimplemented — both are wired below.)

   R1 (2026-10-18): the SEEK BAR / playhead is REMOVED. Preview plays ONLY the
   audio between the trim handles (the backend `play_clip_preview()` renders
   `trimmed_frames`); Preview/ToggleLoop post NO `offset` param.

   Registers:  PF.editors.clip = { init, open, show, close, openEditor, applyShape,
                 setMode, loadClipInfo, loadMixInfo, loadWaveform, trim, mixTrim,
                 commitTrim, resetTrim, previewStart, previewStop, audition, clearClip,
                 discard, normalizeMix, revertGain, toggleLoop, assign,
                 publishClip, publishMix, resolveName, clipVM, mixVM, updateMix,
                 wireRack, wireTrim, undo, redo, currentTrim, subjectOf,
                 CHANNELS, GROUPS, ROUTES } */
(function () {
  "use strict";

  var NAME = "clip";
  var HASH = "clip";

  var CHANNELS = [
    { label: "Game", channel: "game" },
    { label: "Chat", channel: "chat" },
    { label: "Media", channel: "media" },
    { label: "Aux", channel: "aux" },
    { label: "Mic", channel: "mic" }
  ];
  var GROUPS = ["game", "chat", "media", "aux"];

  var ROUTES = {
    editState: "/api/edit/state",               /* the canonical write path (store) */
    clipInfo: "/api/soundboard/clip/info",
    mixInfo: "/api/soundboard/mix/info",
    waveform: "/api/soundboard/clip/waveform",
    waveforms: "/api/soundboard/clip/waveforms",
    clipTrim: "/api/soundboard/clip/trim",
    mixTrim: "/api/soundboard/mix/trim",
    trim: "/api/clip/trim",                    /* unified mix-aware trim (legacy/fallback) */
    normalize: "/api/clip/normalize",
    play: "/api/soundboard/clip/play",
    stop: "/api/soundboard/clip/stop",
    playing: "/api/soundboard/clip/playing",
    chanStart: "/api/soundboard/channel/start",
    chanStop: "/api/soundboard/channel/stop",
    mixChannel: "/api/soundboard/mix/channel",   /* legacy per-channel route (fallback) */
    mixPublish: "/api/soundboard/mix/publish",
    clipPublish: "/api/soundboard/clip/publish",
    resolve: "/api/soundboard/clip/publish/resolve",
    assign: "/api/soundboard/clip/assign",
    /* SPEC §2.27 — the Discard route. It clears what the editor is SHOWING
       (the mix), not merely the single clip; that is E2's change to this same
       route (`clear_multi_clip()` has no caller otherwise). */
    clearClip: "/api/soundboard/clip/clear"
  };

  /* mode: "cap" (fresh capture) | "pf" (PF multichannel session) | "user" (single) */
  var state = {
    clip: null, mix: null, mode: "cap", kind: "",
    auditioning: null, bound: false, wired: false,
    waveform: { key: "", peaks: null },
    preNorm: null,            /* one-step revert target for Normalize (§2.9) */
    loop: false,
    refMax: 0,                /* R3 stable normalisation: unity sum of ALL
                                 loaded channels, computed ONCE per clip */
    gain: 1,                  /* mix gain (0..2) — scales the drawn mix (R3) */
    hydrated: false,          /* one quiet read per open transition (web-ui.md) */
    readGen: 0,               /* #repro — monotonic SUBJECT generation. Bumped on
                                 every explicit subject change (load/shape/clear/
                                 capture). A read captures it at REQUEST time and
                                 DROPS its response if the gen moved meanwhile, so
                                 a late loadClipInfo can never clobber a newer mix
                                 (the reported "stays on User clips"). */
    metaName: "",             /* §2.6b — the last REAL name painted into #clName */
    metaFor: "",              /* §2.6b — the clip identity that metaName belongs to */
    warnedNoRoute: false,     /* a one-time warning when /api/edit/state is absent */
    /* ── REDESIGN VERIFY-PASS FIX 1 (self-nudge) ────────────────────────────
       Every /api/edit/state write fires the WS `editor` nudge. The editor
       subscribes to it and used to re-`open()` its OWN document — wiping the
       undo stack and resetting rev. These two fields make the surface ignore
       the echo of its OWN write: while a doc commit is in flight (or within a
       short settle window after it), an `editor` nudge is suppressed. A nudge
       from ANOTHER surface (not while we are writing) still refreshes. */
    inFlightWrites: 0,        /* doc commits currently in flight */
    nudgeIgnoreUntil: 0,      /* ms timestamp: ignore editor nudges until then */
    diffName: false,          /* suppresses the #fs/#fe repaint while typing */
    /* ── the drawn-waveform controls (§3.4) ──────────────────────────────── */
    snap: false,              /* #snap — snap the trim to the envelope */
    zoom: "fit",              /* #zoom — fit|1|2|4 re-bucket of the drawn wave */
    win: { start: 0, end: 0 },/* the drawn time window (from duration + zoom) */
    playheadTimer: null,      /* #ph — advanced only during playback */
    playheadT0: 0,            /* #2 — wall-clock anchor for real-time advance */
    playStart: 0, playEnded: 0,
    clipLevel: false          /* #led — computed from the drawn envelope */
  };

  /* ── core accessors (all tolerant: a missing module is not an exception) ── */
  function toasts() { return (window.PF && window.PF.shell && window.PF.shell.toasts) || (window.PF && window.PF.toasts) || null; }
  /* Two-tier toast helper (§6.5): PF.shell.toasts has {init,show}, the typed
     surface {ok,info,err} lives on PF.toasts. Mirror core/api.js toastErr. */
  function say(kind, msg) {
    var p = window.PF || {};
    var t = p.shell && p.shell.toasts;
    if (t && typeof t[kind] === "function") { try { t[kind](msg); return; } catch (e) {} }
    var t2 = p.toasts;
    if (t2 && typeof t2[kind] === "function") { try { t2[kind](msg); return; } catch (e) {} }
  }
  function err(msg) { say("err", msg); }
  function ok(msg) { say("ok", msg); }
  function api() { return window.PF && window.PF.api; }
  function models() { return (window.PF && window.PF.models) || {}; }
  function view() { return window.PF && window.PF.view; }
  function clamp(v, lo, hi) {
    var vw = view();
    if (vw && typeof vw.clamp === "function") { try { return vw.clamp(v, lo, hi); } catch (e) {} }
    return v < lo ? lo : (v > hi ? hi : v);
  }
  function pop() { return document.getElementById("popClip"); }
  function byId(id) { return document.getElementById(id); }
  function numArg(v, d) { var n = parseFloat(v); return isFinite(n) ? n : d; }
  function mk(tag) {
    var vw = view();
    if (vw && typeof vw.el === "function") { try { return vw.el(tag); } catch (e) {} }
    return document.createElement(tag);
  }

  /* ── the shared editor-document store (core/editorDoc.js) ─────────────────
     READ-ONLY dependency: this module never edits the store; it drives it. All
     mutation flows local-first → commit → reconcile (EDITOR-CONTRACTS §1). */
  function doc() { return window.PF && window.PF.editorDoc; }
  function haveDoc() { var d = doc(); return !!(d && typeof d.local === "function" && typeof d.commit === "function"); }
  function cloneObj(o) { return o == null ? o : JSON.parse(JSON.stringify(o)); }
  function mergeDoc(a, b) {
    if (!b) return a;
    var out = a || {};
    for (var k in b) { if (Object.prototype.hasOwnProperty.call(b, k)) out[k] = b[k]; }
    return out;
  }
  /* A one-time, truthful warning: the shared write route did not apply. Never
     fake success; never silently no-op. */
  function warnNoRoute() {
    if (state.warnedNoRoute) return;
    state.warnedNoRoute = true;
    try {
      if (window.console && typeof console.warn === "function") {
        console.warn("PF.editor: a committed edit did not apply — POST /api/edit/state " +
          "returned no new revision (route missing or backend not yet updated). The " +
          "control is wired to the store; the state is NOT persisted.");
      }
    } catch (e) {}
  }

  /* The subject the surface is currently editing (P4). */
  function subjectOf() {
    var kind = (state.mode === "user") ? "clip" : "mix";
    var id = (kind === "clip") ? ((state.clip && state.clip.id) || "") : ((state.mix && state.mix.id) || "");
    return { kind: kind, id: String(id || "") };
  }

  /* Build the applied doc for a freshly-loaded subject so the store mirrors the
     model state WITHOUT pushing an undo entry (reconcile, not local). */
  function docFromClipVM(vm) {
    var dur = numArg(vm && vm.duration, 0);
    return {
      subject: { kind: "clip", id: String((vm && vm.id) || "") }, rev: 0, op_id: null,
      trim: { start: numArg(vm && vm.trimStart, 0), end: numArg(vm && vm.trimEnd, dur) },
      gain: numArg(vm && vm.gain, 1),
      ceiling_db: null, channels: null, solo_bank: null
    };
  }
  function docFromMixVM(vm) {
    var dur = numArg(vm && vm.duration, 0);
    var levels = (vm && vm.levels) || {}, excluded = (vm && vm.excluded) || {}, soloed = (vm && vm.soloed) || {};
    var channels = {}, keys = {}, i;
    var kk = Object.keys(levels).concat(Object.keys(excluded), Object.keys(soloed));
    for (i = 0; i < kk.length; i++) { if (kk[i]) keys[kk[i]] = 1; }
    var sb = null;
    for (var key in keys) {
      if (!Object.prototype.hasOwnProperty.call(keys, key)) continue;
      channels[key] = {
        level: numArg(levels[key], 1),
        excluded: !!excluded[key],
        soloed: !!soloed[key]
      };
      if (channels[key].soloed) sb = key;
    }
    return {
      subject: { kind: "mix", id: String((vm && vm.id) || "") }, rev: 0, op_id: null,
      trim: { start: numArg(vm && vm.trimStart, 0), end: numArg(vm && vm.trimEnd, dur) },
      gain: numArg(vm && vm.gain, 1),
      ceiling_db: null,
      channels: (Object.keys(channels).length ? channels : null),
      solo_bank: sb
    };
  }
  /* Seed the store from a freshly-loaded subject. VERIFY-PASS FIX 1: a
     hydrate/rehydrate of the SAME subject must NOT call `open()` — `open()`
     resets rev=0 and clears the undo stack, and the `editor` WS nudge (fired by
     every write) routes straight through here. So a re-read of the subject we
     are already editing only RECONCILES (rev preserved, history preserved); only
     a genuinely DIFFERENT subject resets the document. */
  function seedDoc(kind, vm) {
    var d = doc();
    if (!d || typeof d.open !== "function" || typeof d.reconcile !== "function") return null;
    var nextId = String((vm && vm.id) || "");
    var cur = (typeof d.subject === "function") ? (d.subject() || null) : null;
    var same = !!(cur && cur.kind === kind && String(cur.id || "") === nextId);
    if (!same) d.open({ kind: kind, id: nextId });
    var applied = (kind === "clip") ? docFromClipVM(vm) : docFromMixVM(vm);
    return d.reconcile(applied, d.rev() || 0);
  }

  /* Apply a patch locally at gesture START, then commit the whole doc. */
  function writeDoc(patch) {
    var d = doc();
    if (!d || typeof d.local !== "function" || typeof d.commit !== "function") {
      warnNoRoute();
      return null;
    }
    var beforeRev = (typeof d.rev === "function") ? d.rev() : 0;
    d.local(patch);
    /* FIX 1: mark our OWN write in flight so the `editor` nudge it fires is
       ignored (the surface reconciles from the response, never re-opens). */
    state.inFlightWrites = (state.inFlightWrites || 0) + 1;
    var settle = function () {
      state.inFlightWrites = Math.max(0, (state.inFlightWrites || 0) - 1);
      state.nudgeIgnoreUntil = Date.now() + 400;
    };
    var chain = d.commit();
    if (chain && typeof chain.then === "function") {
      chain.then(function () {
        settle();
        if (typeof d.rev === "function" && d.rev() === beforeRev) warnNoRoute();
      }, function () { settle(); warnNoRoute(); });
    } else { settle(); }
    return chain;
  }

  /* Route a server-derived applied value (e.g. Normalize's gain) back through
     the STORE without a write — the store then repaints the surface. */
  function routeState(patch) {
    var d = doc();
    if (!d || typeof d.reconcile !== "function") {
      if (patch && typeof patch.gain === "number") { paintGain(patch.gain * 100); updateMix(); }
      return null;
    }
    var next = mergeDoc(d.get() || {}, patch);
    return d.reconcile(next, (typeof d.rev === "function") ? d.rev() : 0);
  }

  /* ── repaint the surface from the doc on every store change ───────────────
     Also consumes the CHANNEL read-back (RC4): the applied doc's `channels`
     replaces the DOM toggles/levels/solo, so a refused write cannot leave the
     UI out of sync with the audio. */
  function paintChannels(channels) {
    if (!channels) return;
    var rows = rackRows();
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i], key = rowChannel(row);
      if (!key || !Object.prototype.hasOwnProperty.call(channels, key)) continue;
      var c = channels[key] || {};
      if (typeof c.level === "number") {
        var pct = Math.round(clamp(c.level * 100, 0, 200));
        var sl = rowLevelInput(row); if (sl) sl.value = String(pct);
        var lab = row.querySelector(".rlv") || row.querySelector(".lvn"); if (lab) lab.textContent = levLabel(pct);
      }
      if (typeof c.excluded === "boolean") {
        var inc = !c.excluded, tog = rowToggle(row);
        if (tog) {
          tog.classList.toggle("on", inc);
          tog.classList.toggle("off", !inc);
          try { tog.setAttribute("aria-pressed", inc ? "true" : "false"); } catch (e) {}
        }
        if (row.classList) row.classList.toggle("off", !inc);
      }
      if (typeof c.soloed === "boolean") {
        var sbtn = rowSoloBtn(row);
        if (sbtn) {
          sbtn.classList.toggle("on", !!c.soloed);
          try { sbtn.setAttribute("aria-pressed", c.soloed ? "true" : "false"); } catch (e) {}
        }
      }
    }
  }
  function paintFromDoc(d) {
    if (!d) return;
    if (typeof d.gain === "number" && isFinite(d.gain)) paintGain(clamp(d.gain, 0, 2) * 100);
    if (d.channels) paintChannels(d.channels);
    /* FIX 1: reconcile the LOADED subject's own state from the echoed doc too —
       the perceived "reset" was the nudge re-open()ing the doc. A reconcile now
       flows straight into the readouts, and a re-read (rehydrate) is reconciled
       without an open(), so undo + rev survive a write. */
    if (d.subject && typeof d.subject.kind === "string") {
      if (d.subject.kind === "clip" && state.clip && d.trim) {
        state.clip.trimStart = numArg(d.trim.start, state.clip.trimStart);
        state.clip.trimEnd = numArg(d.trim.end, state.clip.trimEnd);
        if (typeof d.gain === "number" && isFinite(d.gain)) state.clip.gain = d.gain;
      } else if (d.subject.kind === "mix" && state.mix && d.trim) {
        state.mix.trimStart = numArg(d.trim.start, state.mix.trimStart);
        state.mix.trimEnd = numArg(d.trim.end, state.mix.trimEnd);
      }
    }
    paintTrim();
    paintLed();
    updateMix();
  }
  function subscribeDoc() {
    var d = doc();
    if (!d || typeof d.subscribe !== "function" || state.__docSubscribed) return;
    state.__docSubscribed = true;
    try {
      d.subscribe(function (docNow) {
        try { paintFromDoc(docNow); } catch (e) {}
        /* FIX 1: record the rev the surface has painted, so a later `editor`
           nudge can tell our OWN echo from a genuine cross-surface change. */
        try { state.__docPaintRev = (typeof d.rev === "function") ? d.rev() : 0; } catch (e2) {}
      });
    } catch (e) {}
  }

  /* ── in-UI confirmation dialog (QML parity, SPEC §0.1/§9.5) ───────────────
     Native system popups are forbidden. Built with createElement, styled with
     the template's own classes — no markup is added to index.html, and no node
     exists at rest. */
  /* PF-ux-3: shared modal behaviour (the sound-browser modal is the reference
     pattern) — role=dialog/aria-modal, focus the first control, trap Tab,
     close on Escape via the cancel path, restore focus on close. The keydown
     handler SELF-DETACHES once its overlay leaves the document so a caller
     that removes the node early cannot leak a global Tab trap. */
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
      if (!attached()) { teardown(); return; }   /* overlay gone: stop trapping */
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

  function confirmDialog(opts) {
    opts = opts || {};
    var modal = null;
    var ov = mk("div");
    ov.className = "pf-confirm";
    ov.style.cssText = "position:fixed;inset:0;z-index:60;display:flex;align-items:center;"
      + "justify-content:center;background:rgba(0,0,0,.5)";

    var card = mk("div");
    card.className = "pop show pfc-card";
    card.style.cssText = "position:relative;width:min(420px,92vw)";
    ov.appendChild(card);

    var head = mk("div"); head.className = "ph2";
    var title = mk("span"); title.className = "t2"; title.textContent = opts.title || "Are you sure?";
    head.appendChild(title);
    card.appendChild(head);

    var body = mk("div"); body.className = "pb";
    card.appendChild(body);
    if (opts.message) { var mm = mk("div"); mm.className = "sec"; mm.textContent = opts.message; body.appendChild(mm); }
    if (opts.detail) { var dd = mk("div"); dd.className = "note"; dd.textContent = opts.detail; body.appendChild(dd); }

    var btns = mk("div"); btns.className = "btnrow";
    var sp = mk("div"); sp.className = "sp"; btns.appendChild(sp);
    var cancel = mk("button"); cancel.className = "btn pfc-cancel";
    cancel.textContent = opts.cancelText || "Cancel";
    var accept = mk("button"); accept.className = "btn pfc-accept" + (opts.danger ? " dng" : "");
    accept.textContent = opts.confirmText || "OK";

    function close() {
      if (modal) { modal.teardown(); modal = null; }
      if (ov.parentNode) ov.parentNode.removeChild(ov);
    }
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
    btns.appendChild(cancel); btns.appendChild(accept);
    body.appendChild(btns);
    ov.addEventListener("click", function (e) {
      if (e && e.target === ov) { close(); if (opts.onCancel) { try { opts.onCancel(); } catch (x) {} } }
    });
    document.body.appendChild(ov);
    modal = wireModal(ov, card, function () {
      close();
      if (opts.onCancel) { try { opts.onCancel(); } catch (x) {} }
    });
    return ov;
  }

  /* Overwrite-confirm gate for the editor's Overwrite-source action. */
  function confirmOverwrite() {
    return confirmDialog({
      title: "Overwrite file?",
      message: "This replaces the published source file with the trimmed clip.",
      detail: "Every soundboard slot using this file will change. This cannot be undone.",
      confirmText: "Overwrite",
      cancelText: "Cancel",
      danger: true,
      onAccept: function () { publishClip(null, true); }
    });
  }

  /* PF-ux-1: the footer "Discard…" has an ellipsis (promising a follow-up) but
     used to clear the shown subject immediately. Route it through a confirm —
     matching confirmOverwrite and the tab-delete dialog. */
  function confirmDiscard() {
    var wasMix = showingMix();
    return confirmDialog({
      title: "Discard?",
      message: wasMix ? "This clears the current mix from the editor."
                      : "This clears the loaded clip from the editor.",
      detail: "Anything not exported is lost. This cannot be undone.",
      confirmText: "Discard",
      cancelText: "Cancel",
      danger: true,
      onAccept: function () { clearClip(); }
    });
  }

  /* #9 (owner): the NAME-IN-USE PRE-FLIGHT dialog. Shown BEFORE the user is
     dropped onto the soundboard (no native popups). Four actions:
       Overwrite · Change name · Save a copy · Discard.
     Discard aborts the export and stays in the editor (nothing written).
     FROZEN API (contract §9) — the AUX lane calls this; feature-detected there. */
  function nameConflictDialog(opts) {
    opts = opts || {};
    var ov = mk("div");
    ov.className = "pf-confirm";
    ov.style.cssText = "position:fixed;inset:0;z-index:60;display:flex;align-items:center;"
      + "justify-content:center;background:rgba(0,0,0,.5)";
    var card = mk("div");
    card.className = "pop show pfc-card";
    card.style.cssText = "position:relative;width:min(440px,92vw)";
    ov.appendChild(card);
    var head = mk("div"); head.className = "ph2";
    var title = mk("span"); title.className = "t2";
    title.textContent = "\u201c" + (opts.name || "this clip") + "\u201d already exists";
    head.appendChild(title); card.appendChild(head);
    var body = mk("div"); body.className = "pb"; card.appendChild(body);
    var msg = mk("div"); msg.className = "sec";
    msg.textContent = "A file with this name is already in the soundboard folder.";
    body.appendChild(msg);
    var detail = mk("div"); detail.className = "note";
    detail.textContent = opts.suggestion
      ? ("Suggested name: " + opts.suggestion)
      : "Choose how to continue.";
    body.appendChild(detail);

    /* an editable name field so "Change name" never needs a second prompt */
    var fieldWrap = mk("div"); fieldWrap.className = "row";
    fieldWrap.style.cssText = "display:flex;gap:8px;align-items:center;margin-top:2px";
    var field = mk("input"); field.className = "namein mono";
    field.setAttribute("aria-label", "New clip name");
    field.value = String(opts.suggestion || opts.name || "");
    fieldWrap.appendChild(field);
    body.appendChild(fieldWrap);

    var btns = mk("div"); btns.className = "btnrow";
    btns.style.cssText = "display:flex;gap:8px;flex-wrap:wrap;margin-top:4px";
    var modal = null;
    function close() {
      if (modal) { modal.teardown(); modal = null; }
      if (ov.parentNode) ov.parentNode.removeChild(ov);
    }
    function act(fn) { return function (e) { if (e && e.preventDefault) e.preventDefault(); close(); if (fn) { try { fn(); } catch (x) {} } }; }
    var renameBtn = mk("button"); renameBtn.className = "btn pri"; renameBtn.textContent = "Save as new name";
    renameBtn.addEventListener("click", act(function () {
      var v = (field.value || "").trim();
      if (!v || v === opts.name) { if (opts.onSaveCopy) opts.onSaveCopy(); else if (opts.onRename) opts.onRename(v); }
      else if (opts.onRename) opts.onRename(v);
      else if (opts.onSaveCopy) opts.onSaveCopy();
    }));
    var copyBtn = mk("button"); copyBtn.className = "btn"; copyBtn.textContent = "Save a copy";
    copyBtn.addEventListener("click", act(opts.onSaveCopy));
    var owBtn = mk("button"); owBtn.className = "btn dng"; owBtn.textContent = "Overwrite";
    owBtn.addEventListener("click", act(opts.onOverwrite));
    var discBtn = mk("button"); discBtn.className = "btn ghost"; discBtn.textContent = "Discard";
    discBtn.addEventListener("click", act(opts.onDiscard));
    btns.appendChild(renameBtn); btns.appendChild(copyBtn); btns.appendChild(owBtn); btns.appendChild(discBtn);
    body.appendChild(btns);
    ov.addEventListener("click", function (e) { if (e && e.target === ov) close(); });
    document.body.appendChild(ov);
    modal = wireModal(ov, card, close);   /* PF-ux-3: Escape closes */
    try { field.focus(); field.select(); } catch (x) {}
    return ov;
  }
  function swallow(e) {
    if (e && e.stopPropagation) e.stopPropagation();
    if (e && e.preventDefault) e.preventDefault();
  }

  /* TRANSITIONAL NO-OP (§4.1). Agent C deleted panels/capture.js's `#popClip`
     takeover, so no sibling owns any editor target. This always returns false
     and is never used to skip a handler — it exists only so the historical
     "defer to the panel" branch cannot be reintroduced by a stale copy. */
  function panelOwns() { return false; }

  /* ── tolerant transport (POST params in the query string) ──────────────── */
  function fire(path, params, label, method, quiet) {
    var a = api();
    if (!a || typeof a[method] !== "function") { if (!quiet) err(label + " unavailable"); return null; }
    var r;
    try {
      r = (method === "get" && a.get.length >= 3) ? a.get(path, params, { quiet: !!quiet }) : a[method](path, params);
    } catch (e) { if (!quiet) err(label + " failed"); return null; }
    if (!r || typeof r.then !== "function") { if (!quiet) err(label + " unavailable"); return null; }
    return r;
  }

  function get(path, params, label, onOk, quiet) {
    var r = fire(path, params, label, "get", quiet);
    if (!r) return null;
    r.then(function (res) {
      if (!res || !res.ok) { if (!quiet) err(label + " failed (" + ((res && res.status) || "network") + ")"); return; }
      if (onOk) { try { onOk(res); } catch (e) { err(label + " render failed"); } }
    }, function () { if (!quiet) err(label + " failed"); });
    return r;
  }

  function post(path, params, label, onOk, onErr) {
    var r = fire(path, params, label, "post");
    if (!r) return null;
    r.then(function (res) {
      if (res && res.ok) { if (onOk) { try { onOk(res); } catch (e) { err(label + " render failed"); } } }
      else { err(label + " failed (" + ((res && res.status) || "network") + ")"); if (onErr) { try { onErr(res); } catch (e) {} } }
    }, function () { err(label + " failed"); if (onErr) { try { onErr(null); } catch (e) {} } });
    return r;
  }

  /* ── WIRE ADAPTERS — delegated to core/models.js (SPEC §11.2) ──────────── */
  function clipVM(j) {
    var m = models();
    if (typeof m.clip === "function") return m.clip(j);
    return { available: false, duration: 0, trimStart: 0, trimEnd: 0,
      trimmedDuration: 0, gain: 1, clipping: false, channel: "" };
  }

  function mixVM(j) {
    var m = models();
    if (typeof m.mix === "function") return m.mix(j);
    return { available: false, duration: 0, channelCount: 0, channels: [],
      trimStart: 0, trimEnd: 0, gain: 1 };
  }

  /* ── mode / surface helpers (§2.10) ───────────────────────────────────── */
  function showingMix() {
    /* The rack is shown for a fresh capture and a PF multichannel session; a
       user single-channel clip hides it. Trust the live DOM first, then state. */
    var w = byId("mixerwrap");
    if (w && w.classList && w.classList.contains("hidden")) return false;
    if (state.mode === "user") return false;
    if (state.mix && state.mix.available) return true;
    return state.mode === "cap" || state.mode === "pf";
  }

  /* R2: drop the tracked memory-session id on a non-memory-load subject change. */
  function clearSessionRef() {
    var cs = window.PF && window.PF.clipSessions;
    if (cs && typeof cs.clearCurrent === "function") {
      try { cs.clearCurrent(); } catch (e) {}
    }
  }

  function setMode(mode) {
    var m = (mode === "pf" || mode === "user") ? mode : "cap";
    state.mode = m;
    /* R2: a subject transition that is NOT loading a memory entry (capture,
       discard, open-file) must drop the tracked session id, or a later Export
       re-opens that entry and bakes the current trim onto the wrong clip. A
       "pf" transition is the memory-load path (clip-sessions.open) and keeps
       the id it just set. */
    if (m !== "pf") clearSessionRef();
    var p = pop();
    if (p) {
      var btns = p.querySelectorAll(".modebar .mbtn");
      for (var i = 0; i < btns.length; i++) {
        var on = (btns[i].getAttribute("data-mode") === m);
        btns[i].classList.toggle("on", on);
        try { btns[i].setAttribute("aria-pressed", on ? "true" : "false"); } catch (e) {}
      }
    }
    var w = byId("mixerwrap"), n = byId("usernote");
    var showRack = (m !== "user");
    if (w) w.classList.toggle("hidden", !showRack);
    if (n) n.classList.toggle("hidden", showRack);
    paintProvenance();
    return m;
  }

  /* §2.6b — the meta chip (#clName) must show the clip/mix that is ACTUALLY
     loaded, not the frozen resting fixture ('Teamfight Mix'). A hydrate read is
     a repaint of real state: keep a REAL name when one is known (the payload
     itself, or the session name `applyShape` painted for the SAME clip), else
     label the surface by its true kind. This performs NO read of its own, so
     the "one quiet read on an explicit open" rule still holds. */
  function paintLoadedName(payload, isMix, key) {
    var nm = byId("clName");
    if (!nm) return;
    var p = payload || {};
    var prevFor = state.metaFor;
    var display = "";
    if (p.name) { state.metaName = String(p.name); state.metaFor = key; display = state.metaName; }
    else if (state.metaName && state.metaFor === key) { display = state.metaName; }
    else if (!p.available) { return; }
    else { state.metaName = ""; state.metaFor = key; display = isMix ? "Capture" : "Imported clip"; }
    nm.textContent = display;
    /* #10: sync the name input ONLY on a genuine SUBJECT change (a load). A
       same-subject hydrate (boot / an `editor` nudge) must NEVER clobber what
       the user is typing. A fresh capture (mode "cap", no name) clears to the
       grey placeholder; an existing clip pre-fills its name to append/replace. */
    if (prevFor !== key || p.name) {
      if (p.name && state.mode !== "cap") setNameField(p.name);
      else if (prevFor !== key) setNameField("");
    }
  }

  /* kind → mode: PF multichannel ⇒ rack shown; user single ⇒ rack hidden. */
  function modeForKind(kind, hasChannels) {
    var k = String(kind || "");
    if (k === "user_single" || k === "user") return "user";
    if (k === "pf_multichannel" || k === "pf") return "pf";
    return hasChannels ? "pf" : "user";
  }

  function setKindChip(kind, channelCount) {
    var chip = byId("kindchip");
    if (!chip) return;
    var user = (state.mode === "user");
    chip.textContent = user ? "User clip" : "PF multichannel";
    chip.classList.toggle("user", user);
    chip.classList.toggle("kind", true);
    var ch = byId("clCh");
    if (ch) ch.textContent = (channelCount || 0) + " channel" + ((channelCount || 0) === 1 ? "" : "s");
  }

  /* ── #10 (owner) — the clip NAME field (#clTitle).
     · imported clip  -> pre-filled with the clip's name (file stem), editable
       (append "hello"->"hello2" or fully replace).
     · fresh capture  -> empty, showing the greyed placeholder "Click to
       rename…"; if the user leaves it blank the export names the file by
       time+date (backend).
     A real `placeholder` attribute is set in the markup; this only syncs the
     value + the `.placeholder` class so a programmatic set also greys. ── */
  var NAME_PLACEHOLDER = "Click to rename\u2026";
  function setNameField(name) {
    var el = byId("clTitle");
    if (!el) return;
    var v = (name == null) ? "" : String(name);
    el.value = v;
    if (!el.getAttribute("placeholder")) el.setAttribute("placeholder", NAME_PLACEHOLDER);
    el.classList.toggle("placeholder", v.trim() === "");
  }
  function wireNameField(p) {
    var el = byId("clTitle");
    if (!el || el.__pfNameField) return;
    el.__pfNameField = true;
    if (!el.getAttribute("placeholder")) el.setAttribute("placeholder", NAME_PLACEHOLDER);
    /* grey placeholder class mirrors "empty": removed while typing, restored
       when the field is emptied (on input) or blurred empty. */
    var sync = function () { el.classList.toggle("placeholder", (el.value || "").trim() === ""); };
    el.addEventListener("input", sync);
    el.addEventListener("focus", function () { sync(); });
    el.addEventListener("blur", function () { sync(); });
    sync();
  }

  function setMeta(name, duration, channelCount) {
    var nm = byId("clName");
    if (nm && name != null) { nm.textContent = String(name); state.metaName = String(name); }
    /* #10: keep the name input in step with the chip it mirrors. */
    if (name != null) setNameField(name);
    var chips = pop() ? pop().querySelectorAll(".meta .chip") : [];
    if (chips && chips.length > 1 && isFinite(duration)) chips[1].textContent = (duration || 0).toFixed(1) + " s";
    setKindChip(state.kind, channelCount);
  }

  /* ── waveform (§2.11): REAL peaks, cached per clip, adaptive resolution ── */
  function waveKey(vm) {
    if (!vm) return "";
    var id = vm.id || (state.mode === "user" ? (vm.channel || "user") : "");
    return String(id || "") + "|" + (vm.duration || 0).toFixed(3) + "|" + (vm.channelCount || 0);
  }

  function loadWaveform(vm, quiet) {
    var key = waveKey(vm);
    if (key && state.waveform.key === key && state.waveform.peaks) {
      paintMixWave(state.waveform.peaks);
      paintRackWave(null, state.waveform.channels);
      return null;
    }
    /* SUBJECT-scoped waveform (P5): carry `kind` so a single clip gets the
       window-normalised clip peaks (max 1.0) instead of the legacy mix/raw body.
       Found by the refute pass: calling with null params reached the wrong getter. */
    var wparams = state.mode === "user" ? { kind: "clip" } : { kind: "mix" };
    return get(ROUTES.waveform, wparams, "Waveform", function (res) {
      var peaks = (res.data && res.data.peaks) || [];
      state.waveform = { key: key, peaks: peaks, channels: state.waveform.channels || null };
      paintMixWave(peaks);
      /* FIX (defect 2): the single-clip SOURCE waveform (#srcw) draws from the
         SAME subject-scoped peaks, so a user clip shows a real shape (P5). */
      if (state.mode === "user") { state.clipWave = peaks; paintSubjectWave(peaks); }
      /* Per-channel rack shapes: one read for ALL channels, so each row shows
         its OWN waveform (media loud, the rest near-silent) instead of every row
         repeating the summed mix shape. */
      get(ROUTES.waveforms, null, "Channel waveforms", function (r2) {
        var chans = (r2.data && r2.data.channels) || {};
        state.waveform.channels = chans;
        state.refMax = computeRefMax(chans);
        paintRackWave(null, chans);
        var composed = composeMixPeaks();
        if (composed) paintMixWave(composed);
        paintProvenance();
        paintLed();
      }, true);
    }, quiet);
  }

  /* R3: stable normalisation reference = the max of the UNITY sum of ALL loaded
     channels (each at level 1.0, included, no solo filtering). Computed ONCE
     per clip. Returns 0 when no per-channel data is loaded. */
  function computeRefMax(chans) {
    if (!chans) return 0;
    var keys = [];
    for (var k in chans) {
      if (!Object.prototype.hasOwnProperty.call(chans, k)) continue;
      if (chans[k] && chans[k].length) keys.push(chans[k]);
    }
    if (!keys.length) return 0;
    var n = 0;
    for (var i = 0; i < keys.length; i++) n = Math.max(n, keys[i].length);
    var mx = 0;
    for (var b = 0; b < n; b++) {
      var sum = 0;
      for (var j = 0; j < keys.length; j++) {
        var pk = keys[j][b];
        sum += Math.abs((pk && pk.peak) || 0);
      }
      if (sum > mx) mx = sum;
    }
    return mx;
  }

  /* Paint the mix waveform from real peaks. Resolution adapts to the host
     width (SPEC §2.5 — no 15 s / fixed-bar assumption).

     R3: scale against the STABLE per-clip reference (`state.refMax` = the max of
     the unity sum of ALL loaded channels), so turning a channel down visibly
     LOWERS the bars instead of re-filling the frame. */
  function paintMixWave(peaks) {
    var host = byId("mixbars");
    if (!host || !peaks || !peaks.length) return;
    var pcts = computeMixBars(peaks, winFor(trimDuration()));
    state.__lastMixBars = pcts;   /* exposed for the DOM fixture (stub DOM cannot
                                     query innerHTML-parsed bars) */
    var html = "";
    for (var k = 0; k < pcts.length; k++) {
      html += '<i style="height:' + pcts[k] + '%"></i>';
    }
    host.innerHTML = html;
    paintTrim();
    paintLed();
  }

  function computeMixBars(peaks, win) {
    var host = byId("mixbars");
    var hostW = host ? (host.clientWidth || host.offsetWidth || 640) : 640;
    var fit = Math.max(24, Math.min(peaks.length, Math.floor(hostW / 2)));
    /* windowed: only the [win.start, win.end] slice of the peaks is bucketed */
    var lo0 = 0, hi0 = peaks.length;
    if (win && win.end > win.start) {
      /* peaks are uniform over the subject duration; map time→index using the
         clip duration when known, else the full peak span. */
      var total = trimDuration() || 0;
      if (total > 0) {
        lo0 = clamp(Math.floor(win.start / total * peaks.length), 0, peaks.length);
        hi0 = clamp(Math.ceil(win.end / total * peaks.length), lo0 + 1, peaks.length);
      }
    }
    var slice = peaks.slice(lo0, hi0);
    if (!slice.length) slice = peaks;
    var step = slice.length / fit;
    var bars = [];
    for (var b = 0; b < fit; b++) {
      var lo = Math.floor(b * step), hi = Math.max(lo + 1, Math.floor((b + 1) * step));
      var mx = 0;
      for (var i = lo; i < hi && i < slice.length; i++) {
        var pk = slice[i] ? Math.abs(slice[i].peak || 0) : 0;
        if (pk > mx) mx = pk;
      }
      bars.push(mx);
    }
    var ref = (state.refMax > 0) ? state.refMax : 0;
    if (ref <= 0) { for (var t = 0; t < bars.length; t++) if (bars[t] > ref) ref = bars[t]; }
    var norm = ref > 0 ? 1 / ref : 0;
    var gain = (isFinite(state.gain) && state.gain > 0) ? state.gain : 1;
    var out = [];
    for (var k = 0; k < bars.length; k++) {
      var pct = clamp(bars[k] * norm * gain, 0, 1);
      out.push(Math.max(2, Math.round(pct * 96)));
    }
    return out;
  }

  /* Per-channel rack waveforms (§2.6). */
  function paintRackWave(peaks, channels) {
    var rows = rackRows();
    if (!rows.length) return;
    var src = peaks || (state.waveform && state.waveform.peaks) || null;
    var chan = channels || (state.waveform && state.waveform.channels) || null;
    for (var r = 0; r < rows.length; r++) {
      var host = rows[r].querySelector(".rmwave");
      if (!host) continue;
      var lev = rowLevel(rows[r]) / 100;
      var on = rowIncluded(rows[r]);
      var solo = rowSolo(rows[r]);
      var anySolo = rackRows().some(rowSolo);
      var gain = (on && (!anySolo || solo)) ? lev : 0;
      var rowPeaks = null;
      if (chan) {
        var key = rowChannel(rows[r]);
        if (key && chan[key] && chan[key].length) rowPeaks = chan[key];
      }
      if (!rowPeaks) rowPeaks = (src && src.length) ? src : null;
      var bars = host.querySelectorAll("i");
      for (var b = 0; b < bars.length; b++) {
        var base;
        if (rowPeaks && rowPeaks.length) {
          var idx = Math.floor(b / Math.max(1, bars.length) * rowPeaks.length);
          base = Math.abs((rowPeaks[idx] && rowPeaks[idx].peak) || 0);
        } else {
          base = (parseFloat(bars[b].style.height) || 40) / 100;   /* keep resting shape */
        }
        var h = Math.max(3, Math.min(98, base * gain * 100));
        bars[b].style.height = h + "%";
      }
    }
  }

  /* Map a rack row to its backend channel key via its visible name (Game ->
     game, Mic -> mic). The rows ship as static markup with a `.rname` label. */
  function rowChannel(row) {
    if (!row) return "";
    var nm = row.querySelector(".rname");
    var txt = nm ? (nm.textContent || "").trim().toLowerCase() : "";
    return txt;
  }

  /* ── rack controller (IN exclude · S solo · level) ─────────────────────── */
  function rackRows() {
    var rack = byId("rack"); if (!rack) return [];
    return Array.prototype.slice.call(rack.querySelectorAll(".rrow"));
  }
  function rowToggle(row) { return row ? (row.querySelector(".rtog") || row.querySelector(".ck")) : null; }
  function rowSoloBtn(row) { return row ? row.querySelector(".rso") : null; }
  /* R2a: the element IS `<input class="rlev">` in the real markup. Resolve the
     `.rlev`/`.lev` node directly; if it is itself an <input>, use it, else fall
     back to a nested input inside a legacy `.lev` wrapper. */
  function rowLevelInput(row) {
    if (!row) return null;
    var el = row.querySelector(".rlev") || row.querySelector(".lev");
    if (!el) return null;
    if (String(el.tagName || "").toLowerCase() === "input") return el;
    return el.querySelector("input");
  }
  function rowLevel(row) { var s = rowLevelInput(row); return s ? (parseFloat(s.value) || 0) : 100; }
  function rowIncluded(row) {
    var t = rowToggle(row);
    if (!t) return true;
    if (t.classList.contains("ck")) return t.classList.contains("on");   /* legacy tick */
    return t.classList.contains("on");                                   /* IN toggle */
  }
  function rowSolo(row) {
    var s = rowSoloBtn(row);
    return !!(s && s.classList.contains("on"));
  }
  function rowName(row) {
    var n = row ? row.querySelector(".rname") : null;
    return n ? String(n.textContent || "").trim().toLowerCase() : "";
  }
  function levLabel(v) {
    var n = parseFloat(v);
    if (!isFinite(n)) return "0%";
    return Math.round(n) + "%";
  }

  /* Channels that go into the published mix: included, and — when any solo is
     armed — only the soloed ones (§2.6 exclude + §9 solo). */
  function activeChannels() {
    var rows = rackRows(), out = [], anySolo = rows.some(rowSolo);
    for (var i = 0; i < rows.length; i++) {
      if (!rowIncluded(rows[i])) continue;
      if (anySolo && !rowSolo(rows[i])) continue;
      var nm = rowName(rows[i]);
      if (nm) out.push(nm);
    }
    return out;
  }

  /* Legacy alias: the tick-based list used by the old publish path. */
  function tickedChannels() { return activeChannels(); }

  function updateMix() {
    var cc = byId("clCh");
    var n = activeChannels().length;
    if (cc && state.mode !== "user") cc.textContent = n + " channel" + (n === 1 ? "" : "s");
    paintRackWave(null);
    /* The MIX waveform must respond to rack edits (level / exclude / solo).
       Recompute it from the per-channel peaks × the live rack state (the same
       sum the backend renders). */
    var composed = composeMixPeaks();
    if (composed) paintMixWave(composed);
    return n;
  }

  /* Sum the per-channel peaks by the current rack state — level, exclude and
     solo — mirroring the backend's `_mix_sum` so the drawn mix matches the
     render. Returns [{peak}] or null when no per-channel data is loaded. */
  function composeMixPeaks() {
    var chans = state.waveform && state.waveform.channels;
    if (!chans) return null;
    var rows = rackRows();
    var anySolo = rows.some(rowSolo);
    var parts = [];
    for (var i = 0; i < rows.length; i++) {
      var key = rowChannel(rows[i]);
      if (!key || !chans[key] || !chans[key].length) continue;
      if (!rowIncluded(rows[i])) continue;
      if (anySolo && !rowSolo(rows[i])) continue;
      parts.push({ peaks: chans[key], gain: rowLevel(rows[i]) / 100 });
    }
    if (!parts.length) return null;
    var n = 0;
    for (var j = 0; j < parts.length; j++) n = Math.max(n, parts[j].peaks.length);
    var out = new Array(n);
    for (var k = 0; k < n; k++) out[k] = 0;
    for (var p = 0; p < parts.length; p++) {
      var pk = parts[p].peaks, g = parts[p].gain;
      for (var b = 0; b < pk.length && b < n; b++) {
        out[b] += Math.abs((pk[b] && pk[b].peak) || 0) * g;
      }
    }
    return out.map(function (v) { return { peak: v }; });
  }

  function wireRack() {
    var p = pop(); if (!p) return;
    var rack = p.querySelector("#rack");
    if (!rack || rack.__pfRack) return;
    rack.__pfRack = true;
    /* R2b: the rack level model range is 0–2 (100%–200%), but the markup ships
       max="100", so a stored level > 1.0 was silently clamped by the browser
       (and a subsequent commit wrote 1.0). Lift the cap to match the model. */
    var rackLevs = rack.querySelectorAll(".rlev, .lev");
    for (var ri = 0; ri < rackLevs.length; ri++) {
      var rel = rackLevs[ri];
      var rin = (String(rel.tagName || "").toLowerCase() === "input") ? rel : rel.querySelector("input");
      if (rin && rin.getAttribute("max") === "100") rin.setAttribute("max", "200");
    }
    rack.addEventListener("click", function (e) {
      var t = e.target; if (!t || !t.closest) return;
      var row = t.closest(".rrow"); if (!row) return;
      var solo = t.closest(".rso");
      if (solo) {
        swallow(e);
        var was = solo.classList.contains("on");
        var sibs = rack.querySelectorAll(".rrow");
        /* S is exclusive across the rack (a solo BANK), matching the mock. */
        for (var s = 0; s < sibs.length; s++) {
          var b = rowSoloBtn(sibs[s]);
          if (b) { b.classList.remove("on"); b.setAttribute("aria-pressed", "false"); }
        }
        if (!was) { solo.classList.add("on"); solo.setAttribute("aria-pressed", "true"); }
        updateMix();
        /* RC3: solo is a BANK. The store applies the WHOLE channels map with
           `solo_bank`, so the server un-solos the previously soloed channel in
           the same write — no more "a channel won't turn off". */
        commitChannel(row, { soloed: solo.classList.contains("on") ? 1 : 0 });
        return;
      }
      var tog = t.closest(".rtog") || t.closest(".ck");
      if (tog) {
        swallow(e);
        var on = !tog.classList.contains("on");
        tog.classList.toggle("on", on);
        tog.classList.toggle("off", !on);
        try { tog.setAttribute("aria-pressed", on ? "true" : "false"); } catch (x) {}
        var r = tog.closest(".rrow");
        if (r && r.classList) r.classList.toggle("off", !on);
        updateMix();
        /* IN/exclude — one store write per gesture. */
        commitChannel(r || row, { excluded: on ? 0 : 1 });
      }
    });
    rack.addEventListener("input", function (e) {
      var sl = e.target;
      if (!sl || !sl.closest) return;
      if (!sl.closest(".rrow")) return;
      var row = sl.closest(".rrow");
      var lab = row.querySelector(".rlv") || row.querySelector(".lvn");
      if (lab) lab.textContent = levLabel(sl.value);
      /* Live local repaint only — NO write until the slider is RELEASED
         (change event), so a drag is exactly ONE write. */
      updateMix();
    });
    /* The level COMMIT fires on `change` (release), exactly one write. */
    rack.addEventListener("change", function (e) {
      var sl = e.target;
      if (!sl || !sl.closest) return;
      if (!sl.closest(".rrow")) return;
      var row = sl.closest(".rrow");
      var v = parseFloat(sl.value);
      if (!isFinite(v)) return;
      commitChannel(row, { level: clamp(v / 100, 0, 2) });
    });
  }

  /* Commit a per-channel change through the STORE (RC3/RC4). The whole channels
     map rides the doc, so a solo un-solos the previous channel server-side and
     the read-back reconciles the DOM. Falls back to the legacy per-channel route
     only when the store is absent (bare harness). */
  function commitChannel(row, extra) {
    var key = rowChannel(row);
    if (!key) return null;
    if (!haveDoc()) {
      var params = { channel: key };
      if (extra) for (var k in extra) { if (Object.prototype.hasOwnProperty.call(extra, k)) params[k] = extra[k]; }
      return post(ROUTES.mixChannel, params, "Channel " + key);
    }
    var d = doc(), cur = d.get() || {};
    var channels = cloneObj(cur.channels) || {};
    if (!channels[key]) channels[key] = { level: numArg(rowLevel(row) / 100, 1), excluded: !rowIncluded(row), soloed: false };
    var patch;
    if (extra && Object.prototype.hasOwnProperty.call(extra, "soloed")) {
      var on = !!extra.soloed;
      for (var kk in channels) { if (Object.prototype.hasOwnProperty.call(channels, kk)) channels[kk].soloed = false; }
      channels[key].soloed = on;
      patch = { channels: channels, solo_bank: on ? key : null };
    } else {
      if (extra && Object.prototype.hasOwnProperty.call(extra, "level")) channels[key].level = extra.level;
      if (extra && Object.prototype.hasOwnProperty.call(extra, "excluded")) channels[key].excluded = !!extra.excluded;
      patch = { channels: channels };
    }
    return writeDoc(patch);
  }

  /* ── trim (drag handles #hl/#hr + keyboard numeric entry) ──────────────── */
  function trimDuration() {
    if (state.mix && state.mix.duration) return state.mix.duration;
    if (state.clip && state.clip.duration) return state.clip.duration;
    return 0;
  }
  /* RC5: the doc is per-subject and is re-seeded on every load, so a trim can
     never read the PREVIOUS mix's bounds. `state.mix` is nulled on a non-mix
     load (see applyClip), so the fallback chain cannot cross sources either. */
  function currentTrim() {
    var dur = trimDuration();
    var d = doc();
    var dt = d && typeof d.get === "function" ? (d.get() || {}).trim : null;
    if (dt && isFinite(dt.end) && dt.end > 0) {
      return { start: numArg(dt.start, 0), end: numArg(dt.end, dur), dur: dur };
    }
    /* the fallbacks are LEGACY shapes with no per-subject doc — only consulted
       when the store is absent, so a stale cross-source read cannot win (RC5). */
    if (!d && state.mix && state.mix.available) {
      return { start: numArg(state.mix.trimStart, 0), end: numArg(state.mix.trimEnd, dur), dur: dur };
    }
    if (!d && state.clip) {
      return { start: numArg(state.clip.trimStart, 0), end: numArg(state.clip.trimEnd, dur), dur: dur };
    }
    return { start: 0, end: dur, dur: dur };
  }

  /* ── the drawn time WINDOW (#zoom) ───────────────────────────────────────
     fit -> the whole clip; 1/2/4× -> a dur/z-length window anchored at the
     trim start (so 1× still shows the full length on a short clip). Everything
     positional (handles, scrims, kept band, ruler, playhead) maps through it. */
  function winFor(dur) {
    dur = numArg(dur, 0);
    if (!(dur > 0)) return { start: 0, end: 0 };
    var z = parseFloat(state.zoom);
    if (!isFinite(z) || z <= 1) z = 1;
    var len = dur / z;
    var t = currentTrim();
    var start = clamp(numArg(t.start, 0), 0, Math.max(0, dur - len));
    return { start: start, end: start + len };
  }
  function fracOf(win, tm) {
    var span = win.end - win.start;
    return span > 0 ? clamp((tm - win.start) / span, 0, 1) * 100 : 0;
  }

  function paintTrim() {
    var p = pop(); if (!p) return;
    var t = currentTrim();
    var dur = t.dur || 0;
    var win = winFor(dur);
    state.win = win;
    var aPct = fracOf(win, t.start);
    var bPct = 100 - fracOf(win, t.end);
    var za = byId("za"), zb = byId("zb"), hl = byId("hl"), hr = byId("hr");
    if (za) za.style.width = aPct + "%";
    if (zb) zb.style.width = bPct + "%";
    /* BOTH handles are positioned by `left` and centred with translateX(-50%)
       (see #popClip .trimh in app.css). */
    if (hl) { hl.style.left = aPct + "%"; hl.style.right = "auto"; hl.setAttribute("aria-valuemin", "0"); hl.setAttribute("aria-valuemax", String(Math.round(dur * 100))); hl.setAttribute("aria-valuenow", Math.round(t.start * 100)); }
    if (hr) { hr.style.left = fracOf(win, t.end) + "%"; hr.style.right = "auto"; hr.setAttribute("aria-valuemin", "0"); hr.setAttribute("aria-valuemax", String(Math.round(dur * 100))); hr.setAttribute("aria-valuenow", Math.round(t.end * 100)); }
    var t0 = byId("t0"), t1 = byId("t1"), t2 = byId("t2");
    if (t0) t0.textContent = "\u25b6 " + t.start.toFixed(2) + " s";
    if (t1) t1.textContent = Math.max(0, t.end - t.start).toFixed(2) + " s selected";
    if (t2) t2.textContent = t.end.toFixed(2) + " s \u23f9";
    /* FIX 3/defect-2: the rest of the frame, all driven by the doc. */
    paintKeep(t, win);
    paintRuler(win);
    paintPlayhead();
    syncTrimFields(t);
  }

  /* ── FIX 3 — the GREEN kept band. Add `.keep` to every drawn bar whose centre
     time falls inside the trim window; remove it outside. Driven by the doc
     (currentTrim) so it survives every reconcile/repaint. ── */
  function paintKeep(t, win) {
    var host = byId("mixbars");
    if (!host) return;
    var bars = host.querySelectorAll("i");
    var n = bars.length;
    if (!n) return;
    var span = win.end - win.start;
    for (var i = 0; i < n; i++) {
      var tc = (span > 0) ? (win.start + (i + 0.5) / n * span) : 0;
      var inside = (tc >= t.start - 1e-6 && tc <= t.end + 1e-6);
      bars[i].classList.toggle("keep", inside);
    }
  }

  /* ── #ruler — re-label the five static tick spans to the DRAWN window so the
     times match the zoomed waveform (Fit == the whole clip). ── */
  function paintRuler(win) {
    var r = byId("ruler");
    if (!r) return;
    var spans = r.querySelectorAll("span");
    if (!spans.length) return;
    var span = win.end - win.start;
    for (var i = 0; i < spans.length; i++) {
      var frac = spans.length > 1 ? i / (spans.length - 1) : 0;
      spans[i].textContent = (win.start + frac * span).toFixed(1) + " s";
    }
  }

  /* ── #ph — the playhead. Born at the trim start when playback begins, advanced
     (progress → current time), and hidden the moment playback ends or Stop is
     pressed. Never present at rest. ── */
  function paintPlayhead() {
    var ph = byId("ph");
    if (!ph) return;
    var show = !!state.playheadOn;
    ph.classList.toggle("show", show);
    if (!show) return;
    var win = state.win || winFor(trimDuration());
    ph.style.left = fracOf(win, state.playPos || 0) + "%";
  }
  function startPlayhead() {
    var t = currentTrim();
    state.playheadOn = true;
    state.playPos = t.start;
    state.playEnded = 0;
    /* #2 (owner): the red bar must track REAL playback time across the trimmed
       window, not a fixed per-frame step. Anchor on wall-clock (performance.now)
       and derive the position each frame; stop the moment it reaches trim.end.
       The old +0.05/frame advanced ~3 s of audio per real second at 60fps. */
    playheadAnchor();
    paintPlayhead();
    paintLed();
    if (state.playheadRaf && typeof cancelAnimationFrame === "function") {
      try { cancelAnimationFrame(state.playheadRaf); } catch (e) {}
    }
    var tick = function () {
      if (!state.playheadOn) return;
      var el = byId("ph");
      if (!el || (el.classList && !el.classList.contains("show"))) return;
      var now = (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
      var t2 = currentTrim();
      var pos = t2.start + (now - state.playheadT0) / 1000;
      if (pos >= t2.end - 1e-6) { state.playPos = t2.end; paintPlayhead(); stopPlayhead(); return; }
      state.playPos = pos;
      paintPlayhead();
      state.playheadRaf = (typeof requestAnimationFrame === "function")
        ? requestAnimationFrame(tick) : setTimeout(tick, 33);
    };
    state.playheadRaf = (typeof requestAnimationFrame === "function")
      ? requestAnimationFrame(tick) : setTimeout(tick, 33);
  }

  /* Anchor the wall-clock start so the playhead is in sync from THIS instant.
     Used by startPlayhead and by each LOOP restart (#5). */
  function playheadAnchor() {
    var t = currentTrim();
    state.playheadT0 = (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
    state.playPos = t.start;
  }

  /* Restart the red bar at the trim start WITHOUT re-arming the transport (the
     loop poll already re-posts play). #5 (owner): the bar stopped at the end
     because nothing reset it on the next laps. */
  function restartPlayhead() {
    var t = currentTrim();
    state.playheadOn = true;
    playheadAnchor();
    paintPlayhead();
    paintLed();
    var el = byId("ph"); if (el) el.classList.add("show");
  }
  function stopPlayhead() {
    state.playheadOn = false;
    if (state.playheadRaf && typeof cancelAnimationFrame === "function") {
      try { cancelAnimationFrame(state.playheadRaf); } catch (e) {}
    }
    state.playheadRaf = null;
    paintPlayhead();
    paintLed();
  }

  /* ── #fs / #fe / #kept — the numeric trim fields + kept-seconds readout.
     Repaints from the doc UNLESS the user is mid-typing in the field. ── */
  function syncTrimFields(t) {
    if (!state.diffName) {
      var fs = byId("fs"), fe = byId("fe");
      if (fs) fs.value = t.start.toFixed(2);
      if (fe) fe.value = t.end.toFixed(2);
    }
    var kept = byId("kept");
    if (kept) kept.textContent = Math.max(0, t.end - t.start).toFixed(2);
  }

  /* ── #led — the clip LED. Lit from the LOADED envelope (a real signal driver):
     a clip whose peak is at/over full scale, or a drawn mix whose summed
     envelope reaches full, lights it. Then advances through the window during
     playback. No I/O. ── */
  function paintLed() {
    var led = byId("led");
    if (!led) return;
    /* Truthful drivers only: the signal is live during playback, and the subject
       reports clipping (clip/info `clipping`). Avoids the self-normalised
       "always lit" artifact. */
    var on = !!state.playheadOn
      || !!(state.clip && state.clip.clipping === true)
      || !!(state.mix && state.mix.clipping === true);
    led.classList.toggle("on", on);
    state.clipLevel = on;
  }
  function subjectPeak() {
    /* retained for callers/tests that want a raw envelope ceiling (unused by the
       LED path, which keys on the truthful `clipping` flag). */
    var mx = 0;
    var chans = state.waveform && state.waveform.channels;
    if (chans) {
      for (var k in chans) {
        if (!Object.prototype.hasOwnProperty.call(chans, k)) continue;
        var arr = chans[k]; if (!arr || !arr.length) continue;
        var ref = (state.refMax > 0) ? state.refMax : 1;
        for (var i = 0; i < arr.length; i++) {
          var v = Math.abs((arr[i] && arr[i].peak) || 0) / ref;
          if (v > mx) mx = v;
        }
      }
    }
    var pw = state.waveform && state.waveform.peaks;
    if (pw && pw.length) {
      var r2 = (state.refMax > 0) ? state.refMax : 1;
      for (var j = 0; j < pw.length; j++) {
        var v2 = Math.abs((pw[j] && pw[j].peak) || 0) / r2;
        if (v2 > mx) mx = v2;
      }
    }
    var cw = state.clipWave;
    if (cw && cw.length) {
      var r3 = (state.clipRefMax > 0) ? state.clipRefMax : 1;
      for (var b = 0; b < cw.length; b++) {
        var v3 = Math.abs((cw[b] && cw[b].peak) || 0) / r3;
        if (v3 > mx) mx = v3;
      }
    }
    return mx;
  }

  /* ── #gainv readout — % · dB (dB = 20·log10(gain), 0 dB at unity) ── */
  function paintGainDb(pct) {
    var gv = byId("gainv");
    if (!gv) return;
    var p2 = clamp(numArg(pct, 100), 0, 200);
    var g = p2 / 100;
    var db = (g > 0) ? 20 * Math.log10(g) : -Infinity;
    var dbTxt = (db === -Infinity) ? "−∞ dB" : ((db >= 0 ? "+" : "−") + Math.abs(db).toFixed(1) + " dB");
    gv.textContent = Math.round(p2) + "% · " + dbTxt;
  }

  /* ── #clSrc provenance chip — Captured ring vs Imported <file> ── */
  function paintProvenance() {
    var chip = byId("clSrc");
    if (!chip) return;
    var user = (state.mode === "user");
    var nm = (state.clip && state.clip.name) || "";
    if (user) chip.textContent = nm ? ("\u25cf Imported · " + nm) : "\u25cf Imported clip";
    else chip.textContent = "\u25cf Captured · " + Math.round(trimDuration()) + " s ring";
  }

  /* ── single-clip SOURCE waveform (#srcw) — subject-scoped draw from the same
     peaks read, so the user-clip row shows a real shape (P5). ── */
  function paintSubjectWave(peaks) {
    var host = byId("srcw");
    if (!host) return;
    if (!peaks || !peaks.length) return;
    var n = clamp(Math.floor((host.clientWidth || 220) / 2), 24, peaks.length);
    var step = peaks.length / n;
    var html = "";
    var mx = 0;
    for (var i = 0; i < n; i++) {
      var lo = Math.floor(i * step), hi = Math.max(lo + 1, Math.floor((i + 1) * step));
      var m = 0;
      for (var j = lo; j < hi && j < peaks.length; j++) m = Math.max(m, Math.abs((peaks[j] && peaks[j].peak) || 0));
      if (m > mx) mx = m;
      html += "<i style=\"height:" + Math.max(4, Math.round(m * 96)) + "%\"></i>";
    }
    host.innerHTML = html;
    state.clipRefMax = mx;
  }

  /* Commit the trim through the STORE (RC1): apply local-first at gesture start,
     then post the whole doc — the server echo reconciles (post-clamp). No state
     is written inside a POST success callback any more. Falls back to the legacy
     `/api/clip/trim` only when the store is absent. */
  function commitTrim(start, end) {
    start = Math.round(numArg(start, 0) * 100) / 100;
    end = Math.round(numArg(end, 0) * 100) / 100;
    if (haveDoc()) {
      var d = doc(), cur = d.get() || {};
      if (cur.trim && cur.trim.start === start && cur.trim.end === end) return null;  /* no-op, no snapshot */
      ok("Trim " + start.toFixed(2) + "s \u2013 " + end.toFixed(2) + "s");
      return writeDoc({ trim: { start: start, end: end } });
    }
    return post(ROUTES.trim, { start: start, end: end }, "Trim", function () {
      if (state.mix) { state.mix.trimStart = start; state.mix.trimEnd = end; }
      if (state.clip) { state.clip.trimStart = start; state.clip.trimEnd = end; }
      paintTrim();
      ok("Trim " + start.toFixed(2) + "s \u2013 " + end.toFixed(2) + "s");
    });
  }

  /* Legacy single-clip trim alias (kept for callers/tests). */
  function trim(start, end) {
    return post(ROUTES.clipTrim, { start: start, end: end }, "Clip trim");
  }
  /* Legacy mix trim alias — present-keys-only server side (§2.26). */
  function mixTrim(params) {
    return post(ROUTES.mixTrim, params || {}, "Mix trim");
  }

  /* Reset trim = the FULL clip range. Verified live 2026-10-17: posting
     `{start:0,end:0}` WIPES the trim, while `{start:0,end:duration}` restores the
     whole clip. So reset must send the real bounds, not zeros. */
  function resetTrim() {
    var dur = trimDuration();
    if (!dur) { loadMixInfo(); loadClipInfo(); return null; }
    if (haveDoc()) { ok("Trim reset"); return writeDoc({ trim: { start: 0, end: dur } }); }
    return post(ROUTES.trim, { start: 0, end: dur }, "Reset trim", function () {
      if (state.mix) { state.mix.trimStart = 0; state.mix.trimEnd = dur; }
      if (state.clip) { state.clip.trimStart = 0; state.clip.trimEnd = dur; }
      paintTrim();
      ok("Trim reset");
    });
  }

  function wireTrim() {
    var p = pop(); if (!p) return;
    var wd = p.querySelector("#waved") || p.querySelector(".waved");
    if (!wd || wd.__pfTrim) return;
    wd.__pfTrim = true;

    /* Drag handles: move the handle + its .trimz fill live, commit on release. */
    var handles = wd.querySelectorAll(".trimh");
    for (var i = 0; i < handles.length; i++) {
      (function (th) {
        var drag = false;
        th.addEventListener("pointerdown", function (e) {
          drag = true;
          try { th.setPointerCapture(e.pointerId); } catch (x) {}
          swallow(e);
        });
        th.addEventListener("pointermove", function (e) {
          if (!drag) return;
          var r = (wd.getBoundingClientRect ? wd.getBoundingClientRect() : null);
          if (!r || !r.width) return;
          var dur = trimDuration(); if (!dur) return;
          var win = state.win || winFor(dur);
          var span = win.end - win.start;
          var pct = clamp((e.clientX - r.left) / r.width, 0, 1);
          var at = win.start + pct * span;   /* the time under the pointer */
          var t = currentTrim();
          if (th.classList.contains("l")) {
            var s = Math.min(at, t.end - 0.05);
            s = snapTrim(Math.max(0, s));
            state.__dragTrim = { start: s, end: t.end };
            /* Live paint: BOTH scrims + the green kept band update with the
               dragged window (not only on release, the reported "grey waits
               until you let go"). Left scrim is left-anchored -> width = frac; the
               right scrim is RIGHT-anchored -> width = 100 - frac(end). */
            var za = byId("za"); if (za) za.style.width = fracOf(win, s) + "%";
            var zbL = byId("zb"); if (zbL) zbL.style.width = (100 - fracOf(win, t.end)) + "%";
            th.style.left = fracOf(win, s) + "%";
            paintKeep({ start: s, end: t.end }, win);
            if (byId("t0")) byId("t0").textContent = "\u25b6 " + s.toFixed(2) + " s";
            if (byId("t1")) byId("t1").textContent = Math.max(0, t.end - s).toFixed(2) + " s selected";
          } else {
            var en = Math.max(at, t.start + 0.05);
            en = snapTrim(Math.min(dur, en));
            state.__dragTrim = { start: t.start, end: en };
            /* FIX (reported): the right scrim was written as `fracOf(end)` but
               is RIGHT-anchored, so it grew/shrunk OPPOSITE the hand and snapped
               correct on release. It is the complement: 100 - frac(end). */
            var zb = byId("zb"); if (zb) zb.style.width = (100 - fracOf(win, en)) + "%";
            var zaR = byId("za"); if (zaR) zaR.style.width = fracOf(win, t.start) + "%";
            th.style.right = "auto";
            th.style.left = fracOf(win, en) + "%";
            paintKeep({ start: t.start, end: en }, win);
            if (byId("t2")) byId("t2").textContent = en.toFixed(2) + " s \u23f9";
            if (byId("t1")) byId("t1").textContent = Math.max(0, en - t.start).toFixed(2) + " s selected";
          }
        });
        th.addEventListener("pointerup", function () {
          if (!drag) return;
          drag = false;
          var d = state.__dragTrim; state.__dragTrim = null;
          if (d) commitTrim(d.start, d.end);
        });
        /* Keyboard numeric entry on the focusable handle (role=slider). */
        th.addEventListener("keydown", function (e) {
          if (!e || !e.key) return;
          var dir = (e.key === "ArrowLeft") ? -1 : (e.key === "ArrowRight") ? 1 : 0;
          if (!dir) return;
          swallow(e);
          var step = (e.shiftKey ? 1 : 0.1);
          var dur = trimDuration(); if (!dur) return;
          var t = currentTrim();
          if (th.classList.contains("l")) commitTrim(clamp(t.start + dir * step, 0, t.end - 0.05), t.end);
          else commitTrim(t.start, clamp(t.end + dir * step, t.start + 0.05, dur));
        });
      })(handles[i]);
    }
  }

  /* ── #snap — snap a trim time to the nearest TRANSIENT (a local maximum of
     the drawn envelope). Client-only; falls back to the nearest 0.05 s grid
     when no envelope is available. Never a second write path — the snapped
     value rides the SAME subject-scoped trim commit. ── */
  function envelopeTimes() {
    var win = state.win || winFor(trimDuration());
    var peaks = (state.waveform && state.waveform.channels) ? composeMixPeaks() : (state.waveform && state.waveform.peaks);
    var times = [];
    if (!peaks || peaks.length < 3) return times;
    var total = trimDuration() || 0;
    if (!(total > 0)) return times;
    for (var i = 1; i < peaks.length - 1; i++) {
      var a = Math.abs((peaks[i - 1] && peaks[i - 1].peak) || 0);
      var b = Math.abs((peaks[i] && peaks[i].peak) || 0);
      var c = Math.abs((peaks[i + 1] && peaks[i + 1].peak) || 0);
      if (b >= a && b >= c && b > 0.15) times.push(i / peaks.length * total);
    }
    return times;
  }
  function snapTrim(t) {
    t = numArg(t, 0);
    if (!state.snap) return t;
    var times = envelopeTimes();
    var best = t, bd = Infinity;
    var grid = Math.round(t / 0.05) * 0.05;
    if (Math.abs(grid - t) < Math.abs(best - t)) best = grid;
    for (var i = 0; i < times.length; i++) {
      var d = Math.abs(times[i] - t);
      if (d < bd) { bd = d; best = times[i]; }
    }
    var win = state.win || winFor(trimDuration());
    var tolerance = Math.max(0.05, (win.end - win.start) * 0.03);
    return (best !== t && bd <= tolerance) ? Math.round(best * 100) / 100 : t;
  }

  /* ── #zoom — Fit / 1× / 2× / 4× re-bucket of the DRAWN waveform. Client-only
     (never a write path): it changes the time window and repaints. ── */
  function setZoom(z) {
    var v = String(z || "fit");
    state.zoom = (v === "1" || v === "2" || v === "4") ? v : "fit";
    var host = byId("zoom");
    if (host) {
      var btns = host.querySelectorAll("button");
      for (var i = 0; i < btns.length; i++) {
        var on = (String(btns[i].getAttribute("data-z")) === state.zoom);
        btns[i].classList.toggle("on", on);
        try { btns[i].setAttribute("aria-pressed", on ? "true" : "false"); } catch (e) {}
      }
    }
    /* re-bucket the drawn frames through the new window */
    var composed = composeMixPeaks();
    if (composed) paintMixWave(composed);
    else if (state.waveform && state.waveform.peaks) paintMixWave(state.waveform.peaks);
    paintTrim();
    return state.zoom;
  }

  /* ── #snap switch ── */
  function toggleSnap() {
    state.snap = !state.snap;
    var s = byId("snap");
    if (s) {
      s.classList.toggle("on", state.snap);
      try { s.setAttribute("aria-checked", state.snap ? "true" : "false"); } catch (e) {}
    }
    return state.snap;
  }

  /* ── click-to-audition (§3.4) — the closest behaviour the route supports.
     The play route accepts `offset` (seconds) but it is a SEEK into the preview
     (drop `offset` seconds from the FRONT of the trimmed window), NOT an
     absolute seek. So a click at time T behaves as: play from the trimmed
     window, starting `max(0, T - trim.start)` seconds in. We post
     `POST /api/soundboard/clip/play {offset}`; there is no absolute-position
     route, so a click BEFORE the trim start plays the trimmed result from its
     head (reported truthfully). ── */
  function auditionAt(time) {
    var t = currentTrim();
    var off = clamp(numArg(time, 0) - t.start, 0, Math.max(0, t.end - t.start));
    startPlayhead();
    /* #2: real-time anchor starts at the seek point, so the bar tracks the audio
       from where it begins playing (not from the trim head at full speed). */
    state.playheadT0 = (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
    state.playPos = t.start + off;
    paintPlayhead();
    return post(ROUTES.play, { offset: off }, "Audition", function () {
      get(ROUTES.playing, null, "Clip playing", function (r2) {
        var playing = !!(r2.data && r2.data.playing);
        if (!playing) { stopPlayhead(); err("Audition played nothing"); return; }
        if (state.loop) scheduleLoopPoll();
      }, true);
    });
  }

  /* A/B original: REMOVED (owner 2026-10-19). The control did not audition the
     unedited source (it only posted play/stop), so it is deleted from the surface
     AND the markup. Kept as no-op stubs so any stale caller/test does not throw. */
  function abBegin() { return null; }
  function abEnd() { return null; }

  /* Bind the DRAWN-waveform controls + the numeric trim fields. Idempotent. */
  function wireSurface() {
    var p = pop(); if (!p) return;
    var wd = p.querySelector("#waved") || p.querySelector(".waved");
    /* #zoom buttons + #snap switch + click-to-audition */
    var zoom = byId("zoom");
    if (zoom && !zoom.__pfZoom) {
      zoom.__pfZoom = true;
      zoom.addEventListener("click", function (e) {
        var b = e.target && e.target.closest ? e.target.closest("button") : null;
        if (!b) return;
        swallow(e); setZoom(b.getAttribute("data-z"));
      });
    }
    var snap = byId("snap");
    if (snap && !snap.__pfSnap) {
      snap.__pfSnap = true;
      snap.addEventListener("click", function (e) { swallow(e); toggleSnap(); });
      snap.addEventListener("keydown", function (e) {
        if (!e || !e.key) return;
        if (e.key === "Enter" || e.key === " " || e.key === "Spacebar") { swallow(e); toggleSnap(); }
      });
    }
    if (wd && !wd.__pfAudition) {
      wd.__pfAudition = true;
      wd.addEventListener("click", function (e) {
        if (!e) return;
        var t = e.target;
        if (t && t.closest && (t.closest(".trimh") || t.closest("#zoom") || t.closest(".seg"))) return;
        var host = byId("mixbars") || wd;
        var r = host.getBoundingClientRect ? host.getBoundingClientRect() : null;
        if (!r || !r.width) return;
        swallow(e);
        var win = state.win || winFor(trimDuration());
        var at = win.start + clamp((e.clientX - r.left) / r.width, 0, 1) * (win.end - win.start);
        auditionAt(at);
      });
    }
    /* A/B hold-to-hear */
    /* numeric trim fields #fs / #fe (commit on blur/Enter, not per keystroke) */
    var fs = byId("fs"), fe = byId("fe");
    if (fs && !fs.__pfField) { fs.__pfField = true; bindTrimField(fs, "start"); }
    if (fe && !fe.__pfField) { fe.__pfField = true; bindTrimField(fe, "end"); }
  }
  function bindTrimField(el, which) {
    el.addEventListener("input", function () { state.diffName = true; });
    var commit = function () {
      state.diffName = false;
      var dur = trimDuration(); if (!dur) return;
      var t = currentTrim();
      var v = clamp(numArg(el.value, which === "start" ? t.start : t.end), 0, dur);
      if (which === "start") commitTrim(Math.min(v, t.end - 0.05), t.end);
      else commitTrim(t.start, Math.max(v, t.start + 0.05));
      syncTrimFields(currentTrim());
    };
    el.addEventListener("change", commit);
    el.addEventListener("blur", commit);
    el.addEventListener("keydown", function (e) {
      if (e && (e.key === "Enter" || e.key === "Return")) { if (e.preventDefault) e.preventDefault(); commit(); }
    });
  }

  /* ── gain / normalize / revert (§2.8–2.9) ─────────────────────────────── */
  function paintGain(v) {
    var g = byId("mixGain");
    var pct = Math.round(clamp(v, 0, 200));
    if (g) g.value = String(pct);
    paintGainDb(pct);
    state.gain = pct / 100;   /* R3: gain scales the drawn mix */
  }

  /* Gain rides the doc (P1): the subject carries kind=clip for an imported MP3,
     so single-clip gain finally has a working route instead of the old faked
     200 on mix/trim. */
  function gainCommit(v) {
    var pct = clamp(numArg(v, 100), 0, 200);
    paintGain(pct);            /* keep the %·dB readout + drawn gain in step */
    if (haveDoc()) {
      updateMix();
      return writeDoc({ gain: pct / 100 });
    }
    updateMix();
    return mixTrim({ gain: pct / 100 });
  }

  /* Normalize (P2): SUBJECT-scoped route; the applied gain is routed back
     through the STORE so the slider + drawn mix reflect the server value. */
  function normalizeMix() {
    var subj = subjectOf();
    return post(ROUTES.normalize, { kind: subj.kind, id: subj.id }, "Normalize", function (res) {
      var g = (res.data && typeof res.data.gain === "number") ? res.data.gain : null;
      if (g == null) { err("Normalize returned no gain"); return; }
      var gEl = byId("mixGain");
      if (state.preNorm == null && gEl) state.preNorm = parseFloat(gEl.value) || 100;
      routeState({ gain: g });
      var rev = byId("revert");
      if (rev) rev.disabled = false;
      ok("Normalized to " + Math.round(g * 100) + "%");
    });
  }

  function revertGain() {
    if (state.preNorm == null) return null;
    var target = state.preNorm;
    state.preNorm = null;
    var rev = byId("revert");
    if (rev) rev.disabled = true;
    if (haveDoc()) return writeDoc({ gain: target / 100 });
    paintGain(target);
    updateMix();
    return mixTrim({ gain: target / 100 });
  }

  /* ── transport (§9: loop; Preview plays ONLY the trimmed window) ───────── */
  function previewStart() {
    /* R1: Preview plays ONLY the audio between the trim handles. */
    startPlayhead();
    return post(ROUTES.play, {}, "Preview mix", function (res) {
      ok("Previewing mix");
      get(ROUTES.playing, null, "Clip playing", function (r2) {
        var playing = !!(r2.data && r2.data.playing);
        if (!playing) { stopPlayhead(); err("Preview played nothing"); return; }
        if (state.loop) scheduleLoopPoll(); else watchPlayhead();
      });
    });
  }

  function previewStop() {
    state.loop = false;
    var l = byId("loop"); if (l) { l.classList.remove("on"); l.setAttribute("aria-pressed", "false"); }
    stopPlayhead();
    return post(ROUTES.stop, {}, "Stop preview", function () { ok("Stopped"); });
  }

  /* Watch playback once (no busy loop): poll `playing` and hide the playhead the
     moment it ends. Self-terminating; never runs at rest. */
  function watchPlayhead() {
    if (state.__phWatch) return;
    var tick = function () {
      if (!state.playheadOn) { state.__phWatch = null; return; }
      get(ROUTES.playing, null, "Clip playing", function (res) {
        var playing = !!(res.data && res.data.playing);
        if (!playing) { state.__phWatch = null; stopPlayhead(); return; }
        state.__phWatch = setTimeout(tick, 250);
      }, true);
    };
    state.__phWatch = setTimeout(tick, 250);
  }

  /* Loop: while `clip/playing` is true, re-arm the preview when it ends. A
     self-terminating poll (no idle CPU): it stops the moment playback ends or
     loop is switched off, and it never runs at rest. */
  function scheduleLoopPoll() {
    if (state.__loopTimer) return;
    var tick = function () {
      if (!state.loop) { state.__loopTimer = null; return; }
      get(ROUTES.playing, null, "Clip playing", function (res) {
        var playing = !!(res.data && res.data.playing);
        if (!playing && state.loop) { post(ROUTES.play, {}, "Loop", null); restartPlayhead(); }
        state.__loopTimer = setTimeout(tick, 900);
      }, true);
    };
    state.__loopTimer = setTimeout(tick, 900);
  }

  function toggleLoop() {
    state.loop = !state.loop;
    var l = byId("loop");
    if (l) {
      l.classList.toggle("on", state.loop);
      try { l.setAttribute("aria-pressed", state.loop ? "true" : "false"); } catch (e) {}
    }
    if (state.loop) { previewStart(); scheduleLoopPoll(); }
    else { previewStop(); }
    return state.loop;
  }

  /* §6.5 "audition channel" maps to the backend's per-channel transport. The
     redesign dropped the dead `#btnAudition` dispatcher seam (D8) but keeps the
     API for a caller that wants to audition a channel explicitly. */
  function audition(channel) {
    if (state.auditioning === channel) {
      state.auditioning = null;
      return post(ROUTES.chanStop, { channel: channel }, "Audition stop");
    }
    state.auditioning = channel || "game";
    return post(ROUTES.chanStart, { channel: state.auditioning }, "Audition " + state.auditioning);
  }

  /* ── undo / redo (Q5) ─────────────────────────────────────────────────── */
  function undo() {
    var d = doc();
    if (!d || typeof d.undo !== "function") return null;
    var r = d.undo();
    return r;
  }
  function redo() {
    var d = doc();
    if (!d || typeof d.redo !== "function") return null;
    return d.redo();
  }

  /* ── reads + render ───────────────────────────────────────────────────── */
  function applyClip(vm) {
    state.clip = vm;
    state.mix = null;                     /* RC5: invalidate cross-source state */
    if (!vm) {
      var sw0 = byId("srcw"); if (sw0) sw0.innerHTML = "";
      return vm;
    }
    /* FIX: a single-clip load re-buckets the drawn frame too. */
    state.waveform = { key: "", peaks: null, channels: null };
    state.clipWave = null;
    state.zoom = "fit";
    seedDoc("clip", vm);
    /* #new-2 (diagnosed live): a single-clip load IS the "user" subject. Without
       this, `state.mode` stayed "cap"/prior, so `subjectOf()` reported kind:"mix",
       `showingMix()` was true, and `rehydrate()`/`normalizeMix()`/`loadWaveform()`
       read the MIX subject for a user clip. Dimmed trim + wrong-subject reads. */
    setMode("user");
    var dur = (vm.trimmedDuration != null) ? vm.trimmedDuration : vm.duration;
    setMeta(null, isFinite(dur) ? dur : vm.duration, 1);
    paintTrim();
    paintProvenance();
    paintLed();
    syncZoomButtons();
    return vm;
  }

  function applyMix(vm) {
    /* P4 / FIX 1: a mix READ must never override a deliberately-set user
       subject. `loadMixInfo` no longer flips the mode, but it still called
       applyMix → seedDoc("mix") — so a boot/incidental mix hydrate in flight
       could clobber a user clip opened moments later. Skip seeding (and the
       mix-only repaints) whenever the surface is in `user` mode. */
    if (state.mode === "user") return vm;
    state.mix = vm;
    if (!vm) return vm;
    state.zoom = "fit";
    seedDoc("mix", vm);
    var n = vm.channelCount || (vm.channels ? vm.channels.length : 0);
    setMeta(null, vm.duration, n);
    hydrateRack(vm);
    paintTrim();
    paintProvenance();
    paintLed();
    syncZoomButtons();
    return vm;
  }

  /* Mirror the state's zoom into the #zoom seg (used on load). */
  function syncZoomButtons() {
    var host = byId("zoom");
    if (!host) return;
    var btns = host.querySelectorAll("button");
    for (var i = 0; i < btns.length; i++) {
      var on = (String(btns[i].getAttribute("data-z")) === state.zoom);
      btns[i].classList.toggle("on", on);
      try { btns[i].setAttribute("aria-pressed", on ? "true" : "false"); } catch (e) {}
    }
  }

  /* §2.6 — set each rack row to the LOADED mix's real per-channel state
     (level / exclude / solo). */
  function hydrateRack(vm) {
    if (!vm) return;
    var levels = vm.levels || {}, excluded = vm.excluded || {}, soloed = vm.soloed || {};
    var hasState = false;
    var keys = Object.keys(levels).concat(Object.keys(excluded), Object.keys(soloed));
    for (var h = 0; h < keys.length; h++) { if (keys[h]) { hasState = true; break; } }
    if (!hasState) return;
    var rows = rackRows();
    for (var r = 0; r < rows.length; r++) {
      var row = rows[r];
      var key = rowChannel(row);
      if (!key) continue;
      if (Object.prototype.hasOwnProperty.call(levels, key)) {
        var pct = Math.round(clamp(numArg(levels[key], 1) * 100, 0, 200));
        var sl = rowLevelInput(row);
        if (sl) { sl.value = String(pct); }
        var lab = row.querySelector(".rlv") || row.querySelector(".lvn");
        if (lab) lab.textContent = levLabel(pct);
      }
      if (Object.prototype.hasOwnProperty.call(excluded, key)) {
        var inc = !excluded[key];
        var tog = rowToggle(row);
        if (tog) {
          tog.classList.toggle("on", inc);
          tog.classList.toggle("off", !inc);
          try { tog.setAttribute("aria-pressed", inc ? "true" : "false"); } catch (x) {}
        }
        if (row.classList) row.classList.toggle("off", !inc);
      }
      if (Object.prototype.hasOwnProperty.call(soloed, key)) {
        var sb = rowSoloBtn(row);
        if (sb) {
          sb.classList.toggle("on", !!soloed[key]);
          try { sb.setAttribute("aria-pressed", soloed[key] ? "true" : "false"); } catch (y) {}
        }
      }
    }
  }

  /* applyShape(shape) — the hand-off from PF.clipSessions.open (§4.2). The
     backend makes the session the editor's CURRENT state; the shape is either
     mix/info-like (PF) or clip/info-like (user). Sets the mode from `kind`. */
  function applyShape(shape) {
    var s = shape || {};
    if (s.available === false) { err(s.missing ? "Clip file is missing" : "Clip unavailable"); return null; }
    /* #repro — an EXPLICIT subject change invalidates any in-flight read so a
       late loadClipInfo/loadMixInfo from the PREVIOUS subject cannot override
       this shape (the reported "stays on User clips"). */
    state.readGen++;
    state.waveform = { key: "", peaks: null, channels: null };
    state.refMax = 0;                     /* R3: recompute the stable reference per clip */
    var kind = s.kind || "";
    var hasChannels = !!(s.channels && s.channels.length);
    state.kind = kind;
    var mode = modeForKind(kind, hasChannels);
    setMode(mode);
    var vm;
    if (mode === "user") {
      vm = clipVM(s);
      applyClip(vm);
      var nm = s.name || (vm.channel || "");
      if (nm) setMeta(nm, vm.duration, 1);
      paintRackWave(null);
      loadWaveform(vm, true);
    } else {
      vm = mixVM(s);
      applyMix(vm);
      if (s.name) setMeta(s.name, vm.duration, vm.channelCount);
      if (isFinite(vm.gain)) { paintGain(vm.gain * 100); updateMix(); }
      paintRackWave(null);
      loadWaveform(vm, true);
    }
    /* §2.6b — bind the painted name to THIS clip. */
    if (s.name) state.metaName = String(s.name);
    state.metaFor = waveKey(vm);
    return vm;
  }

  function loadClipInfo(quiet) {
    var gen = state.readGen;
    return get(ROUTES.clipInfo, null, "Clip info", function (res) {
      if (gen !== state.readGen) return;   /* a newer subject won — drop stale */
      var vm = clipVM(res.data || {});
      applyClip(vm);
      paintLoadedName(res.data, false, waveKey(vm));
      loadWaveform(vm, quiet);
    }, quiet);
  }

  function loadMixInfo(quiet) {
    var gen = state.readGen;
    return get(ROUTES.mixInfo, null, "Mix info", function (res) {
      if (gen !== state.readGen) return;   /* a newer subject won — drop stale */
      var vm = mixVM(res.data || {});
      applyMix(vm);
      paintLoadedName(res.data, true, waveKey(vm));
      /* P4: NO mode flip. The surface hydrates by the SUBJECT it was opened
         with; an incidental mix read must not override a user single-clip. */
      if (isFinite(vm.gain)) { paintGain(vm.gain * 100); updateMix(); }
      loadWaveform(vm, quiet);
    }, quiet);
  }

  /* ── publish / assign ─────────────────────────────────────────────────── */
  function resolveName(name) {
    return get(ROUTES.resolve, { name: name }, "Resolve name");
  }

  function publishClip(name, overwrite) {
    var title = name;
    if (title == null) { var t = byId("clTitle"); title = t ? t.value : ""; }
    /* #10 (owner): an EMPTY name must reach the backend as "" so it names the
       file by full time+date (behaviour FROZEN in the contract). Sending "clip"
       would force a fixed stem and collide on the second export. */
    return post(ROUTES.clipPublish, { name: (title || "").trim(), overwrite: !!overwrite },
      "Publish clip", function (res) {
        var d = res.data || {};
        if (d.path) { ok("Published \"" + (title || "clip") + "\""); return; }
        if (d.conflict) { resolveName(title); err("Name in use \u2014 resolve suggested"); return; }
        err("Publish returned no path");
      });
  }

  function publishMix(name, overwrite) {
    var t = byId("clTitle");
    var title = (name != null) ? name : (t ? t.value : "");
    var params = {
      channels: activeChannels().join(","),
      name: (title || "").trim(),
      overwrite: !!overwrite
    };
    var trim = currentTrim();
    if (trim.dur) { params.trim_start = trim.start; params.trim_end = trim.end; }
    var d = doc();
    var dg = d && typeof d.get === "function" ? (d.get() || {}).gain : null;
    var g = byId("mixGain");
    if (typeof dg === "number" && isFinite(dg)) params.gain = dg;
    else if (g && isFinite(parseFloat(g.value))) params.gain = parseFloat(g.value) / 100;
    return post(ROUTES.mixPublish, params, "Publish mix", function (res) {
      var dd = res.data || {};
      if (dd.path) { ok("Published mix \"" + (title || "mix") + "\""); return; }
      if (dd.conflict) { resolveName(title); err("Publish conflict \u2014 suggested name fetched"); return; }
      err("Publish mix returned no path");
    });
  }

  function assign(page, index) {
    return post(ROUTES.assign, { page: page || 0, index: index || 0 },
      "Assign clip", function (res) {
        var d = res.data || {};
        if (d.assigned) ok("Assigned to slot " + ((index || 0) + 1));
        else err("Assign refused (not published)");
      });
  }

  /* ── discard (§2.27): the Discard route clears WHAT IS SHOWN ───────────── */
  function clearClip() {
    var wasMix = showingMix();
    /* #repro — Discard is a subject change: stop in-flight reads from reviving
       the discarded clip AND reset the mode so the surface is not left stuck on
       the User-clip layout. */
    state.readGen++;
    stopPlayhead();
    return post(ROUTES.clearClip, {}, wasMix ? "Discard mix" : "Discard clip", function () {
      if (wasMix) state.mix = null; else state.clip = null;
      state.waveform = { key: "", peaks: null, channels: null };
      state.clipWave = null;
      var sw = byId("srcw"); if (sw) sw.innerHTML = "";
      paintKeep({ start: 0, end: 0 }, { start: 0, end: 0 });
      paintLed();
      /* reset the store to an empty subject so a stale doc cannot linger */
      var d = doc();
      if (d && typeof d.open === "function") d.open({ kind: wasMix ? "mix" : "clip", id: "" });
      /* leave a NEUTRAL surface: default to a fresh-capture layout so a following
         mix/load renders correctly and nothing is stranded on User clips. */
      state.clip = null; state.mix = null; state.kind = "";
      setMeta("", 0, 0);
      setMode("cap");
      ok("Discarded");
    });
  }

  /* ── switch a loaded session (clip-sessions.open) re-uses show({hydrate:true})
     for the ACTIVE subject; nothing else to do here. ── */

  /* ── pop-out surface (open / clamp / drag / close) ────────────────────── */
  function show(opts) {
    var p = pop();
    if (!p) return null;
    var wasShown = p.classList.contains("show");
    p.classList.add("show");
    var r = (typeof p.getBoundingClientRect === "function") ? p.getBoundingClientRect() : null;
    var iw = (window.innerWidth || 0), ih = (window.innerHeight || 0);
    if (r && iw) {
      if (r.right > iw - 8) p.style.left = Math.max(8, iw - r.width - 24) + "px";
      if (r.left < 8) p.style.left = "24px";
      if (ih && r.bottom > ih - 8) p.style.top = Math.max(8, ih - r.height - 24) + "px";
    }
    /* LAZY-OPEN HYDRATION (web-ui.md), EXPLICIT OPENS ONLY. The resting/boot
       path (init -> applyHash -> show) stays I/O-free. A surface the user
       EXPLICITLY opens loads its live data on open; the per-open guard keys on
       the open TRANSITION. close() re-arms it. */
    if (opts && opts.hydrate && (!state.hydrated || !wasShown)) {
      state.hydrated = true;
      hydrateOnOpen();
    }
    return p;
  }

  /* One quiet read of the subject the surface was opened with, so an opened
     editor renders REAL state. P4: subject-scoped — a user single-clip re-reads
     the clip; otherwise the popout default is a PF capture (mix-first, clip
     fallback). Guarded: a missing module or a failed read never breaks it. */
  function hydrateOnOpen() {
    try {
      if (state.mode === "user") { loadClipInfo(true); return; }
      var r = loadMixInfo(true);
      if (r && typeof r.then === "function") {
        r.then(function (res) {
          var avail = res && res.ok && res.data && res.data.available;
          if (!avail) loadClipInfo(true);
        }, function () {});
      } else {
        loadClipInfo(true);
      }
    } catch (e) { /* never break show() */ }
  }

  function close() {
    /* a closed surface is a FRESH load next time it is opened */
    state.hydrated = false;
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    if (w && typeof w.isPopout === "function" && w.isPopout() &&
        typeof w.closeSelf === "function" && w.closeSelf()) {
      return null;
    }
    var p = pop();
    if (p) p.classList.remove("show");
    return p;
  }

  function open() {
    if (requestHostWindow()) return null;
    return show({ hydrate: true });   /* an EXPLICIT open loads live data (web-ui.md) */
  }
  function requestHostWindow() {
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    if (!w || typeof w.openPopout !== "function") return false;
    if (typeof w.isPopout === "function" && w.isPopout()) return false;
    return !!w.openPopout(NAME);
  }

  function wireDrag(p) {
    var head = p.querySelector(".ph2");
    if (!head || head.__pfClipDrag) return;
    head.__pfClipDrag = true;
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

  /* ── hash routing (#clip) ─────────────────────────────────────────────── */
  function hashRoute() {
    var loc = window.location || {};
    var h = String(loc.hash == null ? "" : loc.hash);
    return h.replace(/^#\/?/, "");
  }
  /* Boot: mirror the hash into the visual state. */
  function applyHash() {
    if (hashRoute() !== HASH) return;
    var popout = document.documentElement.hasAttribute("data-popout");
    if (popout) open(); else show();
  }

  /* palette/host entry point: opens this editor and does NOTHING else (no I/O) */
  function openEditor() { open(); return NAME; }

  function installDispatcher() {
    var E = window.PF && window.PF.editors;
    if (!E || typeof E.openEditor === "function") return;
    E.openEditor = function (name) {
      var key = String(name == null ? "" : name);
      var ed = E[key];
      if (!ed) return false;
      if (typeof ed.open === "function") { ed.open(); return true; }
      if (typeof ed.show === "function") { ed.show(); return true; }
      return false;
    };
  }

  /* ── click / change / pointerup handlers (unconditional — single owner) ── */
  function onClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (!t.closest("#popClip")) return;
    if (t.closest("[data-close]")) { swallow(e); close(); return; }

    /* The Memory / Export buttons and their menus LIVE INSIDE .meta, and the
       document CAPTURE-phase handler below runs before their own listeners — so
       let those targets fall through to PF.clipSessions' own handlers. */
    if (t.closest("#membtn") || t.closest("#expbtn") ||
        t.closest("#memmenu") || t.closest("#expmenu") ||
        t.closest(".memwrap") || t.closest(".menu")) return;

    /* explicit read gesture on the meta chips (never at rest) */
    if (t.closest(".meta")) { swallow(e); loadClipInfo(); loadMixInfo(); return; }

    /* mode bar */
    var mb = t.closest(".modebar .mbtn");
    if (mb) { swallow(e); setMode(mb.getAttribute("data-mode")); return; }

    /* undo / redo (Q5) */
    if (t.closest("#undo") || t.closest("[data-undo]")) { swallow(e); undo(); return; }
    if (t.closest("#redo") || t.closest("[data-redo]")) { swallow(e); redo(); return; }

    /* gain / normalize / revert / transport by id (frozen markup) */
    if (t.closest("#norm")) { swallow(e); normalizeMix(); return; }
    if (t.closest("#revert")) { swallow(e); revertGain(); return; }
    if (t.closest("#loop")) { swallow(e); toggleLoop(); return; }
    if (t.closest("#prev")) { swallow(e); previewStart(); return; }
    if (t.closest("#stop")) { swallow(e); previewStop(); return; }
    if (t.closest("#clTitle")) return;   /* the name field is a text input */

    /* the legacy label/attr seam (old markup + the dom fixture): match the
       visible label AND data-up, so "↩ Reset trim" is not missed (§2.25). */
    var up = t.closest("[data-up]");
    if (up) {
      var txt = (up.getAttribute ? (up.getAttribute("data-up") || "") : "") + " " + (up.textContent || "");
      if (txt.indexOf("Reset trim") >= 0) { swallow(e); resetTrim(); return; }
      if (txt.indexOf("Discard") >= 0) { swallow(e); confirmDiscard(); return; }
      if (txt.indexOf("Overwrite") >= 0) { swallow(e); confirmOverwrite(); return; }
      if (txt.indexOf("Preview") >= 0) { swallow(e); previewStart(); return; }
      if (txt.indexOf("Stop") >= 0) { swallow(e); previewStop(); return; }
      if (txt.indexOf("Normalize") >= 0) { swallow(e); normalizeMix(); return; }
    }
    if (t.closest("#btnPublish")) { swallow(e); publishMix(); return; }
  }

  /* #4 (owner): the Level slider must repaint the mix waveform in REAL TIME
     while dragging, not only on release. `input` paints (no write); `change`
     commits (gainCommit). Rack level sliders keep their own live paint in
     wireRack; this covers the card-level Level control (#mixGain). */
  function onInput(e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest("#popClip")) return;
    if (!t.tagName || String(t.tagName).toLowerCase() !== "input" || t.type !== "range") return;
    if (t.id === "mixGain") { paintGain(t.value); updateMix(); return; }
    /* #usernote "Clip level" — a single-clip control with no id of its own.
       It was UNWIRED (nothing read it), so dragging it did nothing. Route it
       to the SAME subject-scoped gain commit as #mixGain, painting its own
       "100%" readout live. */
    if (t.closest("#usernote")) {
      var lb = t.parentNode && t.parentNode.querySelector(".rlv");
      if (lb) lb.textContent = Math.round(clamp(numArg(t.value, 100), 0, 200)) + "%";
      state.gain = clamp(numArg(t.value, 100), 0, 200) / 100;
      updateMix();
      return;
    }
  }

  function onRange(e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest("#popClip")) return;
    if (!t.tagName || String(t.tagName).toLowerCase() !== "input" || t.type !== "range") return;
    if (t.id === "mixGain") { gainCommit(t.value); return; }
    /* #usernote "Clip level" commit (see onInput). One write on release. */
    if (t.closest("#usernote")) { gainCommit(t.value); return; }
    var v = parseFloat(t.value);
    if (!isFinite(v)) return;
    /* Legacy Limiter row (the frozen TEMPLATE still ships it). The ceiling
       rides the doc now; mix/trim stays present-keys-only for the fallback
       path. The slider is a 0..100 headroom amount whose full-scale maps to
       0 dB and whose zero maps to the bottom of the ceiling range (−24 dB), so
       the write carries a real dB value (the old `v/100` posted a linear 0..2
       into a dB field, which set_mix_ceiling clamped to 0 dB — i.e. no ceiling
       at all, at every position). */
    if (t.closest(".fgrid")) {
      var cdb = Math.round((v / 100) * 24 - 24);   /* 0→−24 dB, 100→0 dB */
      if (haveDoc()) { writeDoc({ ceiling_db: cdb }); return; }
      mixTrim({ ceiling: cdb });
      return;
    }
  }

  function onPointerUp(e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest("#popClip")) return;
    if (t.closest(".trimh")) return;          /* handled by the element drag */
  }

  function onDblClick(e) {
    var t = e.target;
    if (!t || !t.closest || !t.closest("#popClip")) return;
    if (t.closest("#waved") && !t.closest(".trimh")) { swallow(e); loadMixInfo(); loadClipInfo(); }
  }

  /* Ctrl+Z / Ctrl+Shift+Z → the store's undo/redo (Q5). */
  function onKeyDown(e) {
    if (!e || !e.key) return;
    var k = String(e.key).toLowerCase();
    /* PF-ux-4: role=button spans (the ✕ close, etc.) are activated centrally by
       shell/a11y.js `onButtonActivate`, so this handler only owns Ctrl+Z. */
    if (k !== "z") return;
    if (!(e.ctrlKey || e.metaKey)) return;
    var p = pop();
    if (!p || !p.classList || !p.classList.contains("show")) return;
    swallow(e);
    if (e.shiftKey) redo(); else undo();
  }

  function init() {
    installDispatcher();
    applyHash();
    subscribeDoc();
    if (state.bound) return;
    state.bound = true;
    var p = pop();
    if (p) wireDrag(p);
    wireRack();
    wireTrim();
    wireSurface();
    wireNameField(p);
    document.addEventListener("click", onClick, true);
    document.addEventListener("input", onInput, true);
    document.addEventListener("change", onRange, true);
    document.addEventListener("pointerup", onPointerUp, true);
    document.addEventListener("dblclick", onDblClick, true);
    document.addEventListener("keydown", onKeyDown, false);
    /* Re-read when ANOTHER surface changes the editor's clip (capture-all or a
       clip/load fired in a DIFFERENT page). The backend broadcasts
       {"type":"editor"}; we re-read so THIS surface shows the fresh clip. */
    var ws = window.PF && window.PF.ws;
    if (ws && typeof ws.subscribe === "function") {
      try {
        ws.subscribe(function (msg) {
          if (!msg || msg.type !== "editor") return;
          var el = pop();
          if (!el || !el.classList || !el.classList.contains("show")) return;
          /* FIX 1: OUR OWN write's echo must not re-open/refresh the doc. A
             nudge is ignored (a) while a doc commit is in flight, or (b) for a
             short settle window after it, or (c) when the backend's rev matches
             what we already painted (the echo of our own write). Only a change
             from ANOTHER surface (a different rev, no write in flight) refreshes
             DISPLAY — and even then it re-reads + reconciles, never open()s. */
          var d2 = doc();
          if (state.inFlightWrites || Date.now() < (state.nudgeIgnoreUntil || 0)) return;
          var nowRev = (d2 && typeof d2.rev === "function") ? d2.rev() : state.__docPaintRev;
          if (typeof msg.rev === "number" && nowRev != null && msg.rev === nowRev) return;
          if (msg.mode) { try { setMode(msg.mode); } catch (e) {} }
          rehydrate();
        });
      } catch (e) { /* the editor must never break boot */ }
    }
  }

  /* rehydrate() — one quiet re-read of whatever the backend now holds, used by
     the `editor` WS nudge (NOT gated by the per-open guard). FIX 1: this only
     refreshes DISPLAY; seedDoc() no longer open()s the same subject, so undo/rev
     survive. */
  function rehydrate() {
    try {
      if (state.mode === "user") { loadClipInfo(true); return; }
      var r = loadMixInfo(true);
      if (r && typeof r.then === "function") {
        r.then(function (res) {
          var avail = res && res.ok && res.data && res.data.available;
          if (!avail) loadClipInfo(true);
        }, function () {});
      } else {
        loadClipInfo(true);
      }
    } catch (e) { /* never break the surface */ }
  }

  window.PF = window.PF || {};
  window.PF.editors = window.PF.editors || {};
  window.PF.editors[NAME] = {
    init: init,
    open: open,
    show: show,
    close: close,
    openEditor: openEditor,
    applyShape: applyShape,
    setMode: setMode,
    showingMix: showingMix,
    loadClipInfo: loadClipInfo,
    loadMixInfo: loadMixInfo,
    loadWaveform: loadWaveform,
    trim: trim,
    mixTrim: mixTrim,
    commitTrim: commitTrim,
    resetTrim: resetTrim,
    normalizeMix: normalizeMix,
    revertGain: revertGain,
    previewStart: previewStart,
    previewStop: previewStop,
    toggleLoop: toggleLoop,
    audition: audition,
    undo: undo,
    redo: redo,
    currentTrim: currentTrim,
    subjectOf: subjectOf,
    clearClip: clearClip,
    discard: clearClip,
    assign: assign,
    publishClip: publishClip,
    publishMix: publishMix,
    resolveName: resolveName,
    clipVM: clipVM,
    mixVM: mixVM,
    updateMix: updateMix,
    wireRack: wireRack,
    wireTrim: wireTrim,
    wireSurface: wireSurface,
    setZoom: setZoom,
    toggleSnap: toggleSnap,
    auditionAt: auditionAt,
    abBegin: abBegin,
    abEnd: abEnd,
    nameConflictDialog: nameConflictDialog,
    setNameField: setNameField,
    startPlayhead: startPlayhead,
    stopPlayhead: stopPlayhead,
    paintProvenance: paintProvenance,
    paintLed: paintLed,
    paintMixWave: paintMixWave,
    computeMixBars: computeMixBars,
    lastMixBars: function () { return state.__lastMixBars || null; },
    panelOwns: panelOwns,
    CHANNELS: CHANNELS,
    GROUPS: GROUPS,
    ROUTES: ROUTES
  };
})();
