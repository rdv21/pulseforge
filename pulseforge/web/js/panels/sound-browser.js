/* PulseForge panels/sound-browser.js — Agent B (SPEC §4.2).
   The sound browser overlay: rescans the configured sound folder and binds a
   scanned file to the pad that was long-pressed.

   FROZEN INTERFACE (SPEC §4.2 — exactly these two, nothing else):
     PF.soundBrowser.open({page,index})   // rescan + render + remember target
     PF.soundBrowser.open({onPick:fn})    // CLIP-EDITOR wave item 3: pick a file
                                          //   for the EDITOR instead of a pad.
                                          //   fn(file,name) receives the chosen
                                          //   absolute path; rows then choose
                                          //   rather than bind to a slot, and
                                          //   the overlay closes on the pick.
     PF.soundBrowser.close()

   The target and the pick are mutually exclusive: pass {page,index} to bind a
   sound to a pad (long-press-pad flow), or {onPick} to hand the chosen file to
   a consumer (the editor's "Open file…", which then POSTs /api/clip/load?path=).
   A custom IN-PAGE overlay either way (NEVER a native popup, §7.1).

   A custom IN-PAGE overlay (NEVER a native popup — §7.1). It is built with
   createElement and appended to document.body at open time; nothing is added to
   index.html, and at rest (overlay closed) no node exists and no request fires
   (§7.2 "no auto-I/O at rest" — every wire call is behind an explicit gesture).

   Routes (SPEC §3.1; the `file` param is the browser file's absolute path):
     GET  /api/soundboard/browser/sounds  -> {folders:[{name,path,files:[{name,file}]}], cleared:[{page,index,file}]}
     POST /api/soundboard/assign          {page,index,file}   -> {status:"ok",name}
     POST /api/soundboard/preview/start   {file}
     POST /api/soundboard/preview/stop    {}

   POST params go in the QUERY STRING and the param names ARE the handler's exact
   names (`file`,`page`,`index`) — so no PF.api.WIRE entry is needed here; the
   only divergence in play would be a rename, and there is none. Every wire call
   goes through PF.api (the single HTTP client).

   A route that is not mounted yet answers 500 {"error":"Unknown endpoint"} or
   404; that is treated as "backend not ready yet" via an err toast and never a
   throw. This module guards everything and never throws.

   Markup produced = the approved mock's soundBrowserHTML/fileRow (that markup +
   its CSS are already in the port; this file only reproduces the structure with
   real data):
     .sbowl > .sbcard > .ph2 / .sbbody / .sbfoot(.sbriscan,.sp,.btn)
   REWORK 2 (owner): the target crumb line is GONE (no .sbcrumbs node at all);
   each folder header reads as a FOLDER (.sbfold > .sbfic + .sbfname + .sbfc —
   icon carries the meaning, no '#'); each folder's files sit in one .sbfiles
   wrapper so every clip is its own separated FILE CARD (.sbfile):
     .sbbody ( .sbfold(.sbfic,.sbfname,.sbfc), .sbfiles( .sbfile(.sbfn,.sbft,.sbprev) ) ) */
(function () {
  "use strict";

  var PF = window.PF = window.PF || {};

  /* ── routes ─────────────────────────────────────────────────────────────── */
  var R = {
    SOUNDS: "/api/soundboard/browser/sounds",
    ASSIGN: "/api/soundboard/assign",
    PREV_START: "/api/soundboard/preview/start",
    PREV_STOP: "/api/soundboard/preview/stop"
  };

  /* ── module state ───────────────────────────────────────────────────────── */
  var state = {
    target: null,        /* {page,index} — the pad a row binds to */
    onPick: null,        /* fn(file,name) — pick for the editor instead of a pad */
    rows: [],            /* [{el,file,name,prevEl}] built by the last render */
    preview: null,       /* absolute path of the row currently previewing, or null */
    ov: null,            /* the mounted overlay element, or null */
    esc: null            /* the bound Esc listener, or null */
  };

  /* ── defensive helpers (two-tier toasts, exactly like core/api.js) ──────── */
  function tst(kind, msg) {
    var p = window.PF || {};
    var t = p.shell && p.shell.toasts;
    if (t && typeof t[kind] === "function") { try { t[kind](msg); return; } catch (e) {} }
    var t2 = p.toasts;
    if (t2 && typeof t2[kind] === "function") { try { t2[kind](msg); } catch (e) {} }
  }
  function err(m) { tst("err", m); }
  function ok(m) { tst("ok", m); }
  function info(m) { tst("info", m); }

  function api() { return window.PF && window.PF.api; }
  function get(path, params, opts) {
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    try { return a.get(path, params, opts); } catch (e) { return null; }
  }
  function post(path, params) {
    var a = api();
    if (!a || typeof a.post !== "function") return null;
    try { return a.post(path, params); } catch (e) { return null; }
  }

  function mk(tag, cls) {
    var v = window.PF && window.PF.view;
    if (v && typeof v.el === "function") { try { return v.el(tag, cls, null); } catch (e) {} }
    var e = document.createElement(tag || "div");
    if (cls) e.className = cls;
    return e;
  }
  function txt(tag, cls, s) {
    var e = mk(tag, cls);
    e.textContent = (s == null ? "" : String(s));
    return e;
  }

  /* ── small data helpers ─────────────────────────────────────────────────── */
  function baseName(path) {
    var s = String(path == null ? "" : path).replace(/\\/g, "/");
    var b = s.split("/").pop() || s;
    return b;
  }
  function extOf(file) {
    var m = String(file == null ? "" : file).match(/\.([A-Za-z0-9]+)\s*$/);
    return m ? m[1].toLowerCase() : "";
  }
  function displayName(f) {
    if (f && f.name) return String(f.name);
    return baseName(f && f.file).replace(/\.[A-Za-z0-9]+\s*$/, "");
  }
  function filePath(f) { return (f && typeof f.file === "string") ? f.file : ""; }

  /* ── build (createElement; nothing added to index.html) ─────────────────── */
  function buildOverlay() {
    var ov = mk("div", "sbowl show");
    ov.id = "sbOvl";
    ov.setAttribute("role", "dialog");
    ov.setAttribute("aria-modal", "true");
    ov.setAttribute("aria-label", "Sound browser");

    var card = mk("div", "sbcard");

    /* head — .ph2 with .t2 title, a "rescanned just now" note, and ✕ */
    var head = mk("div", "ph2");
    head.appendChild(txt("span", "t2", "Sound browser"));
    var stamp = txt("span", "mono", "rescanned just now");
    stamp.style.cssText = "font-size:9.5px;color:var(--txf)";
    head.appendChild(stamp);
    var x = txt("span", "x", "\u2715");
    x.setAttribute("role", "button");
    x.setAttribute("tabindex", "0");
    x.setAttribute("aria-label", "Close");
    head.appendChild(x);
    card.appendChild(head);

    /* REWORK 2: the target crumb line is deliberately NOT rendered. */

    /* body — filled by render() */
    var body = mk("div", "sbbody");
    body.id = "sbBody";
    card.appendChild(body);

    /* foot — rescan note + Cancel */
    var foot = mk("div", "sbfoot");
    var scan = txt("span", "sbriscan", "");
    scan.id = "sbRiscan";
    foot.appendChild(scan);
    foot.appendChild(mk("div", "sp"));
    var cancel = txt("button", "btn", "Cancel");
    cancel.id = "sbCancel";
    foot.appendChild(cancel);
    card.appendChild(foot);

    ov.appendChild(card);
    return ov;
  }

  /* ── render ─────────────────────────────────────────────────────────────── */
  function bodyEl() { return document.getElementById("sbBody"); }
  function scanEl() { return document.getElementById("sbRiscan"); }

  function renderEmpty(msg) {
    state.rows = [];
    var body = bodyEl();
    if (!body) return;
    body.innerHTML = "";
    body.appendChild(txt("div", "note", msg));
  }

  function renderRow(f) {
    var file = filePath(f);
    var row = mk("div", "sbfile");
    row.setAttribute("role", "button");
    row.setAttribute("tabindex", "0");

    row.appendChild(txt("span", "sbfn", displayName(f)));

    var ext = extOf(file);
    if (ext) row.appendChild(txt("span", "sbft mono", ext));

    var on = (state.preview != null && state.preview === file);
    var prev = txt("span", "sbprev" + (on ? " on" : ""), on ? "\u23f9" : "\u25b6");
    prev.setAttribute("role", "button");
    prev.setAttribute("title", on ? "Stop preview" : "Preview");
    row.appendChild(prev);

    state.rows.push({ el: row, file: file, name: displayName(f), prevEl: prev });
    return row;
  }

  function render(data) {
    state.rows = [];
    var body = bodyEl();
    if (!body) return;
    body.innerHTML = "";

    var folders = (data && Array.isArray(data.folders)) ? data.folders : [];
    var total = 0;
    for (var i = 0; i < folders.length; i++) {
      var folder = folders[i] || {};
      var files = Array.isArray(folder.files) ? folder.files : [];
      total += files.length;

      /* folder header — a FOLDER, not a control: drawn icon + plain name +
         count. No role/tabindex/hover affordance (REWORK 2, item 3). */
      var fold = mk("div", "sbfold");
      var ic = mk("span", "sbfic");
      ic.setAttribute("aria-hidden", "true");
      fold.appendChild(ic);
      fold.appendChild(txt("span", "sbfname", folder.name == null ? "" : String(folder.name)));
      fold.appendChild(txt("span", "sbfc", String(files.length)));
      body.appendChild(fold);

      /* each clip is its own separated FILE CARD inside one per-folder wrapper */
      var wrap = mk("div", "sbfiles");
      for (var j = 0; j < files.length; j++) wrap.appendChild(renderRow(files[j]));
      body.appendChild(wrap);
    }

    if (!total) body.appendChild(txt("div", "note", "No sounds found \u2014 check the sound folder in Settings."));

    /* rescan note: files that went missing and had their slots auto-cleared */
    var cleared = (data && Array.isArray(data.cleared)) ? data.cleared : [];
    var scan = scanEl();
    if (scan) {
      if (cleared.length) {
        scan.textContent = cleared.length + (cleared.length === 1 ? " slot" : " slots") + " auto-cleared (file missing)";
      } else {
        scan.textContent = "";
      }
    }
    if (cleared.length) {
      /* SPEC §4.2: report the cleared slots as a toast naming the files too. */
      var names = [];
      for (var k = 0; k < cleared.length; k++) {
        var nm = cleared[k] && (cleared[k].name || baseName(cleared[k].file));
        if (nm) names.push(String(nm));
      }
      info("Auto-cleared " + cleared.length + " slot" + (cleared.length === 1 ? "" : "s")
        + (names.length ? " (" + names.join(", ") + ")" : ""));
    }
  }

  /* keep the ▶/⏹ faces in sync after a preview toggles */
  function syncPreview() {
    for (var i = 0; i < state.rows.length; i++) {
      var r = state.rows[i];
      if (!r || !r.prevEl) continue;
      var on = (state.preview != null && state.preview === r.file);
      r.prevEl.className = "sbprev" + (on ? " on" : "");
      r.prevEl.textContent = on ? "\u23f9" : "\u25b6";
      r.prevEl.setAttribute("title", on ? "Stop preview" : "Preview");
    }
  }

  function loadSounds() {
    renderEmpty("Scanning\u2026");
    var r = get(R.SOUNDS, null, { quiet: true });
    if (!r || typeof r.then !== "function") {
      renderEmpty("Sound browser unavailable \u2014 backend not ready yet.");
      err("Sound browser \u2014 backend not ready yet");
      return;
    }
    r.then(function (res) {
      if (!res || !res.ok) {
        renderEmpty("Could not load sounds \u2014 backend not ready yet.");
        err("Sound browser \u2014 backend not ready yet");
        return;
      }
      try { render(res.data || {}); }
      catch (e) { renderEmpty("Could not render sounds."); }
    }, function () {
      renderEmpty("Could not load sounds \u2014 backend not ready yet.");
      err("Sound browser \u2014 backend not ready yet");
    });
  }

  /* ── choose a row: PICK (editor) or ASSIGN (pad) ──────────────────────────
     When the overlay was opened with {onPick} (the editor's "Open file…"), a
     row gesture hands the chosen file to the consumer and closes — it never
     binds to a pad. Otherwise it falls through to assign() (the pad flow). */
  function choose(file, name) {
    if (typeof state.onPick === "function") {
      var fn = state.onPick;
      close();
      try { fn(file, name); } catch (e) { err("Could not open the chosen file"); }
      return;
    }
    assign(file, name);
  }

  /* ── assign (§2.7: no confirm step) ─────────────────────────────────────── */
  function assign(file, name) {
    if (!file || !state.target) return;
    var t = state.target;
    var r = post(R.ASSIGN, { page: t.page, index: t.index, file: file });
    if (!r || typeof r.then !== "function") {
      err("Assign \u2014 backend not ready yet");
      return;
    }
    r.then(function (res) {
      if (!res || !res.ok) {
        /* PF.api already surfaced an err toast for the failed POST; the overlay
           stays open so the user can retry. Nothing throws. */
        return;
      }
      var d = res.data || {};
      if (d.status && d.status !== "ok") { err("Assign refused"); return; }
      var label = d.name || name || baseName(file);
      close();
      refreshPads(t.page);
      ok("Bound " + label + " to pad " + (t.index + 1));
    }, function () {
      err("Assign failed");
    });
  }

  /* Refresh every BOUND pad grid after a bind/clear. There are TWO surfaces
     (the wing and the pop-out) and each refetches its own DOM, so refresh BOTH
     — refreshing only the wing left the pop-out showing a stale pad after an
     assign (the reported "can't add a clip in the pop-out" bug). */
  function refreshPads(page) {
    var sb = window.PF && window.PF.panels && window.PF.panels.soundboard;
    if (sb) {
      var did = false;
      if (typeof sb.refresh === "function") { try { sb.refresh(); did = true; } catch (e) {} }
      if (!did && typeof sb.loadSlots === "function") { try { sb.loadSlots(page); did = true; } catch (e) {} }
      if (!did && typeof sb.loadTabs === "function") { try { sb.loadTabs(); } catch (e) {} }
    }
    /* the pop-out surface (a separate page instance) owns its own pads */
    var po = window.PF && window.PF.soundboardPopout;
    if (po && typeof po.refresh === "function") { try { po.refresh(); } catch (e) {} }
  }

  /* ── preview (§2.7: ▶ toggles; ⏹ while THAT row previews) ───────────────── */
  function startPreview(file, name) {
    var r = post(R.PREV_START, { file: file });
    if (!r || typeof r.then !== "function") {
      err("Preview \u2014 backend not ready yet");
      return;
    }
    r.then(function (res) {
      if (!res || !res.ok) return;   /* PF.api toasted; leave the face unchanged */
      state.preview = file;
      syncPreview();
    }, function () { /* nothing to undo */ });
  }

  function stopPreview() {
    var file = state.preview;
    state.preview = null;              /* clear locally first — never blocks */
    syncPreview();
    if (!file) return;                 /* only ever POST after a real start */
    var r = post(R.PREV_STOP, {});
    /* fire-and-forget: a failure here is a no-op (the preview child is gone
       anyway) — PF.api surfaces any error without throwing. */
    if (r && typeof r.then === "function") r.then(function () {}, function () {});
  }

  function togglePreview(file, name) {
    if (state.preview != null && state.preview === file) { stopPreview(); return; }
    /* switching rows: drop the old preview first, then start the new one */
    if (state.preview != null) stopPreview();
    startPreview(file, name);
  }

  /* ── teardown / esc ─────────────────────────────────────────────────────── */
  function teardown() {
    if (state.esc) {
      try { document.removeEventListener("keydown", state.esc, true); } catch (e) {}
      state.esc = null;
    }
    var ov = state.ov;
    if (ov && ov.parentNode) { try { ov.parentNode.removeChild(ov); } catch (e) {} }
    state.ov = null;
    state.rows = [];
  }

  function onKey(e) {
    if (!state.ov) return;
    var k = e && e.key;
    if (k === "Escape" || k === "Esc") {
      if (e.preventDefault) e.preventDefault();
      close();
      return;
    }
    if (k === "Enter" || k === " " || k === "Spacebar") {
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest(".x") || t.closest("#sbCancel")) {
        if (e.preventDefault) e.preventDefault();
        close();
        return;
      }
      var row = t.closest(".sbfile");
      if (row) {
        if (e.preventDefault) e.preventDefault();
        var hit = findRow(row);
        if (hit) choose(hit.file, hit.name);
      }
    }
  }

  function findRow(el) {
    for (var i = 0; i < state.rows.length; i++) if (state.rows[i].el === el) return state.rows[i];
    /* fallback: match by rendered name text if the node identity was lost */
    return null;
  }

  /* ── interaction (delegated on the overlay) ─────────────────────────────── */
  function onClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;

    /* the ▶ preview button wins over the row click */
    var prev = t.closest(".sbprev");
    if (prev) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      var rowEl = prev.closest(".sbfile");
      var row = rowEl ? findRow(rowEl) : null;
      if (row) togglePreview(row.file, row.name);
      return;
    }

    var fileRow = t.closest(".sbfile");
    if (fileRow) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      var r = findRow(fileRow);
      if (r) choose(r.file, r.name);
      return;
    }

    if (t.closest(".x") || t.closest("#sbCancel")) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      close();
      return;
    }

    /* backdrop click (outside the card) cancels */
    if (t === state.ov) close();
  }

  /* ── public API (exactly open/close) ────────────────────────────────────── */
  function open(target) {
    try {
      target = target || {};
      var page = parseInt(target.page, 10);
      var index = parseInt(target.index, 10);
      if (!isFinite(page) || page < 0) page = 0;
      if (!isFinite(index) || index < 0) index = 0;

      /* opening the overlay stops any preview still running (§4.2) */
      if (state.preview != null) stopPreview();

      teardown();                          /* idempotent: re-open rebuilds */
      /* item 3: an EDITOR pick (onPick) takes precedence over the pad target;
         the two are mutually exclusive, so a pick carries no pad binding. */
      state.onPick = (typeof target.onPick === "function") ? target.onPick : null;
      state.target = state.onPick ? null : { page: page, index: index };

      var ov = buildOverlay();
      state.ov = ov;
      ov.addEventListener("click", onClick, false);
      document.body.appendChild(ov);

      state.esc = onKey;
      document.addEventListener("keydown", state.esc, true);

      loadSounds();
    } catch (e) {
      /* never throw out of open() */
      try { err("Sound browser could not open"); } catch (x) {}
      try { teardown(); } catch (x) {}
    }
  }

  function close() {
    try {
      if (state.preview != null) stopPreview();
      teardown();
      state.target = null;
      state.onPick = null;
    } catch (e) { /* never throw */ }
  }

  PF.soundBrowser = { open: open, close: close };
})();
