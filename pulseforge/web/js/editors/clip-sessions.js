/* PulseForge editors/clip-sessions.js — Agent B (CLIP-EDITOR-SPEC §2.13–2.23, §3.2, §4.2)

   THE SESSIONS / MEMORY SURFACE of the Clip Editor. It owns exactly two things:

     1. the MEMORY DROP-DOWN (§2.16) inside #memmenu — the last 10 sessions,
        NEWEST FIRST, in ONE mixed list, colour-coded (§2.13):
          PF multichannel  -> accent  (var(--ac))
          user single      -> violet  (var(--violet))
        Each row = colour dot · name · kind · length, plus a rename (✎) and an
        erase (✕, = the privacy erase, POST /api/clip/forget). It is a CUSTOM
        IN-PAGE MENU, never a native <select> (§6.1, web-ui.md).
     2. the EXPORT ACTION (§2.20–2.23, redesigned round 8 / CONTRACTS-3):
        #expbtn is a DIRECT ACTION, not a menu — it calls choosePlace(), which
        arms D's PF.panels.soundboard.armPlacement({id,name}) and lands the user
        on the Soundboard tab, where the PADS are the chooser. No menu opens.
        `renderExport`/the #expmenu host are RETAINED for compatibility (and are
        still exercised directly by the DOM suite) but they are NO LONGER WIRED
        TO THE BUTTON. The memory drop-down (#membtn/#memmenu) is untouched.

   FROZEN API (SPEC §4.2 — implemented exactly):
     PF.clipSessions.list()             GET  /clip/sessions?limit=10 -> render the menu
     PF.clipSessions.open(id)           POST /clip/load?id=… -> hand the shape to the editor
     PF.clipSessions.forget(id)         POST /clip/forget?id=…  (privacy erase)
     PF.clipSessions.renderMenu(host)   custom in-page menu (never <select>)

   SELF-REGISTRATION: this file registers as `window.PF.clipSessions` — the SPEC
   §4.2 name — NOT `PF.editors["clip-sessions"]`. boot.js resolves the EXPECT
   entry through its ALIAS table (`editors.clip-sessions` -> `clipSessions`), so
   a dotted registration here would report the module missing forever
   (PF.shell.boot.missing) and silently disable the whole surface.

   TWO OWNERSHIP NOTES (redesign 2026-10-19):
     · #openfile ("Open file…") is bound HERE and opens OUR IN-APP sound-folder
       browser (PF.soundBrowser) — NEVER the native Qt QFileDialog. The browser's
       pick hands the chosen file path into the editor as a single-clip subject
       via loadPath() (POST /api/clip/load?path=…).
     · the parse fallback for #expbtn stays a DIRECT ACTION (choosePlace()).

   NO I/O AT REST (§6.2): init() binds handlers and performs ZERO network calls;
   the menus render NOTHING and fetch NOTHING until the user opens one (a real
   gesture). The pixel harness serves static files, so the resting render — and
   therefore the goldens — cannot move because of this file.

   ONE OWNER PER TARGET (§6.6): the two opener buttons (#membtn / #expbtn) and
   their hosts are bound HERE and nowhere else — element-scoped listeners on the
   exact ids, no document-level duplicate, so nothing double-fires.

   ROUTES (semantic key -> wire key, js/core/api.js WIRE — never a raw wire key)
     GET  /api/clip/sessions   {limit}                      -> {sessions:[…]}
     POST /api/clip/load       {id}                         -> the editor shape
     POST /api/clip/forget     {id}                         -> {status,removed}
     POST /api/clip/export     {mode,name,page,index,id}     -> {path,placed|null}

   ── PLACEMENT CONTRACT (the hand-off to Agent D — panels/soundboard.js) ──────
   soundboard.js exposes NO placement hook today, so this module owns the shim
   and D must meet it. NOTHING here edits soundboard.js.

   B exposes (D consumes):
     PF.clipSessions.onPlaced(fn)     // fn({id,name,path,page,index}) fires after a
                                      // SUCCESSFUL place — refresh the board, clear
                                      // the .place lighting, re-read slots.
     PF.clipSessions.placementArmed() // true while a placement is pending
     PF.clipSessions.placeAt(page,index)  // D calls this when the user drops on a
                                      // pad; performs the mode=place POST.
     PF.clipSessions.cancelPlacement()// D calls this when the user aborts.

   D must implement (B calls it when present):
     PF.panels.soundboard.beginPlacement({id, name, onPick(page,index)})
       // switch the popout to the Soundboard tab, light the pads as drop targets
       // (.pad.place, CSS already reserved for D), and on a pad gesture call
       // onPick(page,index). A plain click must still PLAY unless a placement is
       // pending (§2.22: overwrite an occupied slot only on long-press).

   Until D lands that hook, B arms a TRANSITIONAL fallback that keeps the flow
   usable end-to-end: it lights the pads itself (additive `.place`, only while
   armed — no resting pixels) and completes the place on the next pad click,
   suppressing that click's play. It is deleted the moment D's hook exists.

   Registers: PF.clipSessions = { init, list, open, openFile, loadPath, forget,
     renderMenu, rename,
     exportClip, renderExport, openMenu, closeMenu, closeAll, currentName,
     onPlaced, placeAt, placementArmed, cancelPlacement, kindOf, colourOf,
     kindLabel, MEM_LIMIT, HOLD_MS, PF_KIND, USER_KIND } */
(function () {
  "use strict";

  var PF = (window.PF = window.PF || {});

  var MEM_HOST = "memmenu";
  var EXP_HOST = "expmenu";
  var MEM_BTN = "membtn";
  var EXP_BTN = "expbtn";
  var OPEN_BTN = "openfile";
  var TITLE = "clTitle";

  var MEM_LIMIT = 10;      /* §2.13 — hold the last 10 sessions */
  var HOLD_MS = 650;       /* §2.22 — long-press to overwrite */
  var MOVE_PX = 8;         /* movement that cancels the long press */
  var ARM_MS = 3500;       /* how long a ✕ stays armed for the erase confirm */
  var PLACE_CLASS = "place";

  var PF_KIND = "pf_multichannel";
  var USER_KIND = "user_single";

  var state = {
    bound: false,
    sessions: [],
    openMenu: null,        /* "mem" | "exp" | null */
    currentId: "",
    placing: null,         /* the armed-placement teardown, while pending */
    placedHooks: [],
    armedForget: null,     /* session id whose ✕ is armed for a second click */
    armTimer: null,
    press: null            /* the in-flight long press on the overwrite row */
  };

  /* ── tolerant core access (a missing module is never an exception) ──────── */
  /* TWO-TIER toast resolve, mirroring core/api.js toastErr.
     PF.shell.toasts exposes only {init, show}; the TYPED surface {ok,info,err}
     lives on PF.toasts. The old `(PF.shell.toasts) || PF.toasts` form picked the
     first tier and STOPPED, so with the real shell tier present every `say()`
     returned without painting (SKILL.md: "Web toast helpers can silently
     no-op"). Try the requested kind on EACH tier in turn, then no-op. */
  function say(kind, msg) {
    var p = PF || {};
    var t = p.shell && p.shell.toasts;
    if (t && typeof t[kind] === "function") { try { t[kind](msg); return; } catch (e) {} }
    var t2 = p.toasts;
    if (t2 && typeof t2[kind] === "function") { try { t2[kind](msg); return; } catch (e) {} }
  }
  function api() { return PF.api; }
  function editor() { return PF.editors && PF.editors.clip; }
  function byId(id) { try { return document.getElementById(id); } catch (e) { return null; } }
  function el(tag, cls, text) {
    var v = PF.view;
    var n;
    if (v && typeof v.el === "function") { try { n = v.el(tag, cls, text); } catch (e) { n = null; } }
    if (!n) { n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; }
    return n;
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function numArg(v, d) { var n = parseFloat(v); return isFinite(n) ? n : d; }

  /* ── colour / kind mapping (§2.13) ─────────────────────────────────────── */
  function kindOf(s) {
    var k = s && s.kind;
    return (k === USER_KIND || k === "user") ? USER_KIND : PF_KIND;
  }
  function colourOf(kind) {
    return (kind === USER_KIND) ? "var(--violet)" : "var(--ac)";
  }
  function kindLabel(kind) {
    return (kind === USER_KIND) ? "User clip" : "PF multichannel";
  }
  function kindClass(kind) {
    return (kind === USER_KIND) ? "kind user" : "kind";
  }
  function durationLabel(d) {
    var n = numArg(d, -1);
    return n >= 0 ? n.toFixed(1) + " s" : "";
  }
  /* WAVE item 10 — the memory row NAME comes from the pool payload `name`
     (imported clips carry their file stem there). When it is empty, fall back
     to the id, and if that is also empty to the capture TIME from `created`
     (HH:MM) — never a bare "clip". */
  function sessionLabel(s) {
    var nm = s && s.name != null ? String(s.name).trim() : "";
    if (nm) return nm;
    var id = s && s.id != null ? String(s.id).trim() : "";
    if (id) return id;
    var t = numArg(s && s.created, 0);
    if (t > 0) {
      var d = new Date(t * 1000);
      var hh = d.getHours(), mm = d.getMinutes();
      return (hh < 10 ? "0" : "") + hh + ":" + (mm < 10 ? "0" : "") + mm;
    }
    return "clip";
  }
  function currentName() {
    var t = byId(TITLE);
    var v = t && t.value != null ? String(t.value) : "";
    if (v) return v;
    for (var i = 0; i < state.sessions.length; i++) {
      if (state.sessions[i] && String(state.sessions[i].id) === String(state.currentId)) {
        return String(state.sessions[i].name || "");
      }
    }
    return "clip";
  }

  /* ── menu open / close (custom in-page menu — NEVER a native <select>) ─── */
  function setOpen(host, btn, open) {
    if (host && host.classList) host.classList.toggle("open", !!open);
    if (btn && btn.setAttribute) {
      try { btn.setAttribute("aria-expanded", open ? "true" : "false"); } catch (e) {}
    }
  }
  function closeAll() {
    var mh = byId(MEM_HOST), eh = byId(EXP_HOST);
    setOpen(mh, byId(MEM_BTN), false);
    setOpen(eh, byId(EXP_BTN), false);
    state.openMenu = null;
    if (state.press) { cancelPress(); }
  }
  function openMenu(which) {
    var isMem = (which === "mem");
    var host = byId(isMem ? MEM_HOST : EXP_HOST);
    var other = byId(isMem ? EXP_HOST : MEM_HOST);
    setOpen(other, byId(isMem ? EXP_BTN : MEM_BTN), false);
    if (!host) return null;
    if (isMem) { renderMenu(host); } else { renderExport(host); }
    setOpen(host, byId(isMem ? MEM_BTN : EXP_BTN), true);
    state.openMenu = isMem ? "mem" : "exp";
    return host;
  }
  function closeMenu(which) {
    var isMem = (which === "mem");
    var host = byId(isMem ? MEM_HOST : EXP_HOST);
    setOpen(host, byId(isMem ? MEM_BTN : EXP_BTN), false);
    if (state.openMenu === (isMem ? "mem" : "exp")) state.openMenu = null;
    if (!isMem && state.press) cancelPress();
  }
  function toggleMenu(which) {
    if (state.openMenu === which) { closeMenu(which); return null; }
    return openMenu(which);
  }

  /* ── the MEMORY DROP-DOWN (§2.16) ──────────────────────────────────────── */
  function rowFor(s) {
    var kind = kindOf(s);
    var row = el("div", "mi " + (kind === USER_KIND ? "user" : "pf"));
    row.setAttribute("role", "menuitem");
    row.setAttribute("tabindex", "0");
    row.setAttribute("data-id", String(s && s.id != null ? s.id : ""));
    row.setAttribute("data-kind", kind);

    var dot = el("span", "dot");
    try { dot.style.background = colourOf(kind); } catch (e) {}
    dot.setAttribute("aria-hidden", "true");
    row.appendChild(dot);

    var nm = el("span", "nm", sessionLabel(s));
    row.appendChild(nm);

    var kd = el("span", kindClass(kind), kindLabel(kind));
    row.appendChild(kd);

    var ln = el("span", "len mono", durationLabel(s && s.duration));
    row.appendChild(ln);

    var ren = el("span", "rtog", "\u270e");
    ren.setAttribute("title", "Rename");
    ren.setAttribute("role", "button");
    row.appendChild(ren);

    var del = el("span", "rtog", "\u2715");
    del.setAttribute("title", "Erase (privacy)");
    del.setAttribute("role", "button");
    row.appendChild(del);

    row.addEventListener("click", function (e) {
      var t = e && e.target;
      if (t && t.closest && t.closest(".rtog")) {
        if (e.stopPropagation) e.stopPropagation();
        if (e.preventDefault) e.preventDefault();
        if (t.closest(".rtog") === ren) beginRename(row, s);
        else armForget(row, s);
        return;
      }
      if (e && e.stopPropagation) e.stopPropagation();
      if (e && e.preventDefault) e.preventDefault();
      closeMenu("mem");
      open(s && s.id);
    });
    row.addEventListener("keydown", function (e) {
      var k = e && e.key;
      if (k !== "Enter" && k !== " " && k !== "Spacebar") return;
      if (e.preventDefault) e.preventDefault();
      closeMenu("mem");
      open(s && s.id);
    });
    return row;
  }

  function emptyRow(text) {
    var r = el("div", "mi empty", text);
    r.setAttribute("role", "menuitem");
    r.setAttribute("aria-disabled", "true");
    return r;
  }

  /* renderMenu(host) — the FROZEN §4.2 entry point. It paints the cached list
     into `host` (default #memmenu). It NEVER fetches: a read is a gesture, and
     `list()` is the only thing that touches the wire. */
  function renderMenu(host) {
    var h = host || byId(MEM_HOST);
    if (!h) return null;
    h.innerHTML = "";
    var list = state.sessions || [];
    if (!list.length) {
      h.appendChild(emptyRow("No recent clips"));
      return h;
    }
    for (var i = 0; i < list.length && i < MEM_LIMIT; i++) {
      if (list[i]) h.appendChild(rowFor(list[i]));
    }
    return h;
  }

  /* list(opts) — GET /clip/sessions?limit=10, newest first, then render.
     `opts.quiet` suppresses the failure toast (a hydration read). */
  function list(opts) {
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    var r = a.get("/api/clip/sessions", { limit: MEM_LIMIT }, opts || {});
    if (!r || typeof r.then !== "function") return null;
    return r.then(function (res) {
      if (!res || !res.ok) {
        if (!(opts && opts.quiet)) say("err", "Recent clips unavailable");
        return [];
      }
      var d = res.data || {};
      var rows = (d && Array.isArray(d.sessions)) ? d.sessions.slice(0, MEM_LIMIT) : [];
      /* Newest first. The backend already sorts, but a mixed list must not
         depend on that — sort by `created` desc (stable in V8, so entries with
         no timestamp keep their backend order). */
      rows.sort(function (x, y) {
        return numArg(y && y.created, 0) - numArg(x && x.created, 0);
      });
      state.sessions = rows;
      renderMenu(byId(MEM_HOST));
      return rows;
    });
  }

  /* open(id) — POST /clip/load?id=…, then hand the shape to the editor. The
     backend makes the session the editor's CURRENT state, so the editor is
     asked to re-read (mix/info-like for PF, clip/info-like for user). */
  function open(id) {
    if (id == null || id === "") return null;
    var a = api();
    if (!a || typeof a.post !== "function") return null;
    state.currentId = String(id);
    var r = a.post("/api/clip/load", { id: String(id) });
    if (!r || typeof r.then !== "function") return null;
    return r.then(function (res) {
      if (!res || !res.ok) { say("err", "Could not open clip"); return null; }
      var shape = res.data || {};
      if (shape.available === false) {
        say("err", shape.missing ? "Clip file is missing" : "Clip unavailable");
        return shape;
      }
      handToEditor(shape);
      return shape;
    });
  }

  /* openFile() — the "Open file…" gesture (§4 Q4 / §10A, WAVE item 3). It opens
     OUR IN-APP sound-folder browser (PF.soundBrowser.open({onPick})) — NEVER the
     native Qt QFileDialog. The browser's pick hands the chosen absolute file
     path to loadPath(), which POSTs /api/clip/load?path=… and makes that file
     the single-clip SUBJECT of the editor. A custom in-page overlay, no native
     popup. When PF.soundBrowser is absent (a plain browser with no modules) the
     gesture degrades truthfully with a toast — never a silent no-op. */
  function openFile() {
    var sb = PF.soundBrowser;
    if (!sb || typeof sb.open !== "function") {
      say("err", "Sound browser unavailable");
      return null;
    }
    try {
      sb.open({
        onPick: function (file) {
          if (!file) return null;
          return loadPath(file);
        }
      });
      return true;
    } catch (e) {
      say("err", "Sound browser could not open");
      return null;
    }
  }

  /* loadPath(path) — POST /api/clip/load?path=… and hand the shape to the editor.
     The backend makes the imported clip the SUBJECT (rack hidden) and returns
     the normal clip/load editor shape. */
  function loadPath(path) {
    if (!path) return null;
    var a = api();
    if (!a || typeof a.post !== "function") return null;
    var r = a.post("/api/clip/load", { path: String(path) });
    if (!r || typeof r.then !== "function") return null;
    return r.then(function (res) {
      if (!res || !res.ok) { say("err", "Could not open file"); return null; }
      var shape = res.data || {};
      if (shape.available === false) {
        say("err", shape.missing ? "File is missing" : "File unavailable");
        return shape;
      }
      handToEditor(shape);
      /* R2: the subject is now this file, NOT the previously-opened memory
         entry — drop the stale id so a later Export does not re-open it. */
      clearCurrent();
      say("ok", "Opened \"" + (shape.name || String(path).split("/").pop()) + "\"");
      return shape;
    });
  }

  function handToEditor(shape) {
    var ed = editor();
    if (!ed) return shape;
    try {
      if (typeof ed.applyShape === "function") { ed.applyShape(shape); return shape; }
      if (typeof ed.show === "function") ed.show();
      var kind = shape && shape.kind;
      if (kind === USER_KIND || (shape && shape.channel && !shape.channels)) {
        if (typeof ed.loadClipInfo === "function") ed.loadClipInfo();
      } else if (typeof ed.loadMixInfo === "function") {
        ed.loadMixInfo();
      }
    } catch (e) { /* the editor must never break this surface */ }
    return shape;
  }

  /* clearCurrent() — drop the tracked session id when the editor's subject
     stops being that memory entry (a fresh capture-mix, an Open file, a
     Discard). R2: without this, a later Export ships the STALE id and the
     backend re-opens that entry — baking the current editor's trim onto the
     WRONG clip and placing it on the pad. */
  function clearCurrent() { state.currentId = ""; }

  /* forget(id) — POST /clip/forget?id=…  The privacy erase (§2.14). */
  function forget(id) {
    if (id == null || id === "") return null;
    var a = api();
    if (!a || typeof a.post !== "function") return null;
    var r = a.post("/api/clip/forget", { id: String(id) });
    if (!r || typeof r.then !== "function") return null;
    return r.then(function (res) {
      if (!res || !res.ok) { say("err", "Erase failed"); return false; }
      var d = res.data || {};
      var removed = !!d.removed;
      var kept = [];
      for (var i = 0; i < state.sessions.length; i++) {
        if (String(state.sessions[i] && state.sessions[i].id) !== String(id)) kept.push(state.sessions[i]);
      }
      state.sessions = kept;
      if (String(state.currentId) === String(id)) state.currentId = "";
      renderMenu(byId(MEM_HOST));
      if (removed) say("ok", "Erased from memory");
      else say("info", "Nothing to erase");
      return removed;
    });
  }

  /* Two-step erase: the first ✕ arms the row (a privacy erase is not a slip),
     the second commits. Any other gesture disarms. */
  function armForget(row, s) {
    var id = String((s && s.id) != null ? s.id : "");
    if (state.armedForget === id) {
      state.armedForget = null;
      if (state.armTimer) { clearTimeout(state.armTimer); state.armTimer = null; }
      forget(id);
      return true;
    }
    state.armedForget = id;
    var del = row.querySelectorAll(".rtog");
    var last = del && del.length ? del[del.length - 1] : null;
    if (last) { last.textContent = "Erase?"; last.classList.add("on"); }
    if (state.armTimer) clearTimeout(state.armTimer);
    state.armTimer = setTimeout(function () {
      state.armedForget = null;
      state.armTimer = null;
      renderMenu(byId(MEM_HOST));
    }, ARM_MS);
    return false;
  }

  /* rename(id, name) — inline rename from the ✎ on a row. SPEC §9 lists
     "rename/delete on sessions"; the route now EXISTS (E2):
       POST /api/clip/rename?id=&name= -> {status,name,renamed}
     so this PERSISTS the rename and then RE-FETCHES list() to prove the applied
     name survives a re-read (a local-only row edit would revert on reopen — the
     MINOR-5 defect). The wire key is mapped in core/api.js WIRE, never guessed
     here. On a failed/short read it does NOT fake success: the two-tier toast
     surfaces the error, matching core/api.js toastErr. Returns a Promise
     resolving to the applied name, or null when the write did not land. */
  function rename(id, name) {
    var clean = String(name == null ? "" : name).trim();
    if (id == null || id === "") { say("err", "Rename failed"); return null; }
    if (!clean) { say("err", "Name cannot be empty"); return null; }
    var a = api();
    if (!a || typeof a.post !== "function") { say("err", "Rename unavailable"); return null; }
    var r = a.post("/api/clip/rename", { id: String(id), name: clean });
    if (!r || typeof r.then !== "function") { say("err", "Rename unavailable"); return null; }
    return r.then(function (res) {
      var d = (res && res.data) || {};
      var applied = String(d.name || "");
      /* The route answers {status,name,renamed}; treat a non-ok/renamed:false as
         a refusal even when the transport returned 200 — never fake success. */
      if (!res || !res.ok || d.renamed !== true || !applied) {
        say("err", "Rename failed");
        return null;
      }
      /* Persist the editor's name field for the CURRENT session (what the next
         export/save uses) — only AFTER the backend confirmed the write. */
      if (String(state.currentId) === String(id)) {
        var t = byId(TITLE);
        if (t) t.value = applied;
      }
      say("ok", "Renamed to \"" + applied + "\"");
      /* Re-fetch so the menu shows the PERSISTED name (list() re-renders). A
         re-read failure is reported by list() itself; the write already
         succeeded, so we keep the applied name as the result. */
      var refetch = list();
      if (refetch && typeof refetch.then === "function") {
        refetch.then(function (rows) {
          for (var i = 0; i < (rows || []).length; i++) {
            if (String(rows[i] && rows[i].id) === String(id)) return rows[i].name;
          }
          return applied;
        });
      }
      return applied;
    });
  }

  function beginRename(row, s) {
    var nm = row.querySelector(".nm");
    if (!nm) return null;
    var input = el("input", "namein");
    input.setAttribute("type", "text");
    input.setAttribute("aria-label", "Rename clip");
    input.value = String((s && s.name) || "");
    row.replaceChild(input, nm);
    try { input.focus(); } catch (e) {}
    var done = false;
    function commit(save) {
      if (done) return; done = true;
      var v = input.value;
      renderMenu(byId(MEM_HOST));
      if (save) rename(s && s.id, v);
    }
    input.addEventListener("keydown", function (e) {
      var k = e && e.key;
      if (k === "Enter") { if (e.preventDefault) e.preventDefault(); commit(true); }
      else if (k === "Escape") { if (e.preventDefault) e.preventDefault(); commit(false); }
    });
    input.addEventListener("blur", function () { commit(true); });
    return input;
  }

  /* ── the EXPORT MENU (§2.20–2.23) ──────────────────────────────────────── */
  function expRow(label, dotColour, onClick) {
    var row = el("div", "mi");
    row.setAttribute("role", "menuitem");
    row.setAttribute("tabindex", "0");
    var dot = el("span", "dot");
    try { dot.style.background = dotColour; } catch (e) {}
    dot.setAttribute("aria-hidden", "true");
    row.appendChild(dot);
    row.appendChild(el("span", "nm", label));
    row.addEventListener("click", function (e) {
      if (e && e.stopPropagation) e.stopPropagation();
      if (e && e.preventDefault) e.preventDefault();
      onClick(row, e);
    });
    row.addEventListener("keydown", function (e) {
      var k = e && e.key;
      if (k !== "Enter" && k !== " " && k !== "Spacebar") return;
      if (e.preventDefault) e.preventDefault();
      onClick(row, e);
    });
    return row;
  }

  /* renderExport(host) — the RETIRED export menu: three choices, with the
     overwrite row LONG-PRESS ONLY (§2.22). ROUND 8 (CONTRACTS-3): this menu is
     NO LONGER OPENED BY #expbtn — Export is a direct action (choosePlace()).
     The function and the #expmenu host are kept for compatibility (a caller may
     still invoke PF.clipSessions.renderExport/openMenu("exp") directly); the
     placement flow is the supported path. */
  function renderExport(host) {
    var h = host || byId(EXP_HOST);
    if (!h) return null;
    h.innerHTML = "";
    h.appendChild(expRow("Place on board\u2026", "var(--ac)", function () {
      closeMenu("exp");
      choosePlace();
    }));
    h.appendChild(expRow("Save to folder", "var(--ac)", function () {
      closeMenu("exp");
      exportClip("save");
    }));

    var ow = expRow("Overwrite existing \u2014 hold", "var(--amber)", function () {
      /* A plain click never overwrites (§2.22). */
      say("info", "Hold to overwrite");
    });
    ow.setAttribute("data-mode", "overwrite");
    bindHold(ow, function () {
      closeMenu("exp");
      exportClip("overwrite");
    });
    h.appendChild(ow);
    return h;
  }

  function bindHold(row, fire) {
    function down(e) {
      var t = e && e.target;
      if (t && t.closest && t.closest(".rtog")) return;
      cancelPress();
      var p = { x: (e && e.clientX) || 0, y: (e && e.clientY) || 0, fired: false, timer: null };
      p.timer = setTimeout(function () {
        p.fired = true;
        state.press = null;
        try { row.classList.add("on"); } catch (x) {}
        fire();
      }, HOLD_MS);
      state.press = p;
    }
    function move(e) {
      var p = state.press;
      if (!p || p.fired) return;
      var dx = Math.abs(((e && e.clientX) || 0) - p.x);
      var dy = Math.abs(((e && e.clientY) || 0) - p.y);
      if (dx > MOVE_PX || dy > MOVE_PX) cancelPress();
    }
    function up() { cancelPress(); }
    row.addEventListener("pointerdown", down);
    row.addEventListener("pointermove", move);
    row.addEventListener("pointerup", up);
    row.addEventListener("pointerleave", up);
    row.addEventListener("pointercancel", up);
  }
  function cancelPress() {
    var p = state.press;
    if (!p) return;
    if (p.timer) clearTimeout(p.timer);
    state.press = null;
  }

  /* exportClip(mode, page, index, nameOverride) — POST /clip/export with the
     FROZEN params {mode,name,page,index,id}. §2.20: a successful PLACE switches
     to the Soundboard tab; D's onPlaced listeners are notified so the board
     refreshes. `nameOverride` (WAVE item 9) lets the name-conflict dialog save
     under a RENAMED or SUGGESTED name while the editor field is unchanged. */
  function exportClip(mode, page, index, nameOverride) {
    var a = api();
    if (!a || typeof a.post !== "function") return null;
    var m = String(mode || "save");
    var nm = (nameOverride != null && String(nameOverride).trim() !== "")
      ? String(nameOverride) : currentName();
    var params = {
      mode: m,
      name: nm,
      page: numArg(page, 0),
      index: numArg(index, 0),
      id: String(state.currentId || "")
    };
    /* #7 (owner): export must write the TRIMMED window, not the whole snapshot.
       Carry the editor's live trim on the export query string (the backend now
       honours trim_start/trim_end). Read it from the ONE editor owner so the
       value can never drift from the handles. */
    try {
      var ed = window.PF && window.PF.editors && window.PF.editors.clip;
      if (ed && typeof ed.currentTrim === "function") {
        var tr = ed.currentTrim();
        if (tr && isFinite(tr.start) && isFinite(tr.end) && tr.end > tr.start) {
          params.trim_start = tr.start;
          params.trim_end = tr.end;
        }
      }
    } catch (eT) { /* no editor loaded: let the backend use the whole snapshot */ }
    var r = a.post("/api/clip/export", params);
    if (!r || typeof r.then !== "function") return null;
    return r.then(function (res) {
      if (!res || !res.ok) { say("err", "Export failed"); return null; }
      var d = res.data || {};
      if (d.conflict) { say("err", "Name in use \u2014 pick another"); return d; }
      if (m === "place" && d.placed) {
        showSoundboard();
        firePlaced({
          id: params.id, name: params.name, path: d.path || "",
          page: d.placed.page, index: d.placed.index
        });
        say("ok", "Placed \"" + params.name + "\"");
      } else if (d.path) {
        say("ok", "Saved \"" + params.name + "\"");
      } else {
        say("err", "Export wrote nothing");
      }
      return d;
    });
  }

  /* §2.20/§2.21 — raise the Soundboard surface (the popout tab, or the wing
     pane in the main window). Guarded: a missing shell is not an error. */
  function showSoundboard() {
    try {
      var html = document.documentElement;
      var isPop = html && typeof html.hasAttribute === "function" && html.hasAttribute("data-popout");
      if (isPop && window.location) window.location.hash = "sb";
    } catch (e) {}
    var pop = PF.soundboardPopout;
    if (pop && typeof pop.mount === "function") { try { pop.mount(); } catch (e) {} }
    var rail = PF.shell && PF.shell.rail;
    if (rail && typeof rail.open === "function") { try { rail.open("sb"); } catch (e) {} }
  }

  /* ── placement hand-off (the contract D meets) ─────────────────────────── */
  function firePlaced(info) {
    for (var i = 0; i < state.placedHooks.length; i++) {
      try { state.placedHooks[i](info); } catch (e) {}
    }
  }
  function onPlaced(fn) {
    if (typeof fn === "function") state.placedHooks.push(fn);
    return state.placedHooks.length;
  }
  function placementArmed() { return !!state.placing; }

  function placeAt(page, index) {
    disarmPlacement();
    return exportClip("place", page, index);
  }
  function cancelPlacement() {
    var was = !!state.placing;
    disarmPlacement();
    if (was) say("info", "Placement cancelled");
    return was;
  }
  function disarmPlacement() {
    var p = state.placing;
    state.placing = null;
    if (!p) return;
    if (typeof p.teardown === "function") { try { p.teardown(); } catch (e) {} }
  }

  /* choosePlace — D OWNS THE WRITE (SPEC §4.4). D's `armPlacement({id,name,onDrop})`
     switches to the Soundboard tab, lights the pads, and performs the POST itself
     (including the §2.22 long-press overwrite on an occupied pad). B must NOT
     re-post here: an earlier version called `beginPlacement` (a name D never
     implemented) with an `onPick` that re-POSTed via placeAt(), which (a) never
     connected to D at all — so placement silently used B's weaker fallback — and
     (b) would have double-written had it connected. Delegate to D's real entry;
     keep the fallback only for when D is genuinely absent.

     WAVE item 9 — NAME-IN-USE PRE-FLIGHT: before arming / landing on the
     Soundboard, resolve the current name against the export folder. On a
     collision, show the CORE in-page dialog (PF.editors.clip.nameConflictDialog,
     feature-detected) with Overwrite / Change name / Save a copy / Discard. Only
     the FIRST collision check happens here — the dialog's actions drive the
     actual export. When the dialog (or the resolve route) is absent, fall back
     to the current behaviour (arm + land), never a dead end. */
  function choosePlace() {
    var name = currentName();
    var probe = resolveNameProbe(name);
    if (!probe || typeof probe.then !== "function") { return armAndLand(); }
    return probe.then(function (info) {
      if (info && info.exists) {
        var dlg = nameConflictDialog();
        if (typeof dlg === "function") {
          var shown = String(info.name || name);
          var stem = String(info.name || name).replace(/\.[A-Za-z0-9]+\s*$/, "");
          var sugg = String(info.suggestion_stem || info.suggestion || stem).replace(/\.[A-Za-z0-9]+\s*$/, "");
          try {
            dlg({
              name: shown,
              suggestion: sugg,
              onOverwrite: function () { exportClip("overwrite"); },
              onRename: function (newName) { exportClip("save", 0, 0, newName); },
              onSaveCopy: function () { exportClip("save", 0, 0, sugg); },
              onDiscard: function () { /* abort — stay in the editor, nothing written */ }
            });
            return true;
          } catch (e) { /* fall through to the current behaviour */ }
        }
      }
      return armAndLand();
    }, function () { return armAndLand(); });
  }

  /* The CORE dialog entry (feature-detected — absent until CORE lands it). */
  function nameConflictDialog() {
    var ed = editor();
    return (ed && typeof ed.nameConflictDialog === "function") ? ed.nameConflictDialog : null;
  }

  /* Non-destructive collision probe: GET /soundboard/clip/publish/resolve?name
     returns {available,name,stem,exists,suggestion,suggestion_stem}. It writes
     NOTHING (unlike export mode=save), so it is safe to call before the user
     has chosen an action. Resolves to null when the route/module is absent. */
  function resolveNameProbe(name) {
    var a = api();
    if (!a || typeof a.get !== "function") return null;
    var r = a.get("/api/soundboard/clip/publish/resolve", { name: String(name || "") }, { quiet: true });
    if (!r || typeof r.then !== "function") return null;
    return r.then(function (res) {
      if (!res || !res.ok) return null;
      return res.data || null;
    }, function () { return null; });
  }

  /* armAndLand — the pre-WAVE selection body of choosePlace verbatim: delegate
     to D's real armPlacement (fallback beginPlacement), else the transitional
     fallback that still LANDS on the Soundboard and lights the pads. */
  function armAndLand() {
    var sb = PF.panels && PF.panels.soundboard;
    var arm = sb && (typeof sb.armPlacement === "function" ? sb.armPlacement
                : (typeof sb.beginPlacement === "function" ? sb.beginPlacement : null));
    if (arm) {
      try {
        arm.call(sb, { id: String(state.currentId || ""), name: currentName() });
        /* A cancel must disarm D too, or its arming leaks (next pad click would place). */
        state.placing = {
          owner: "D",
          teardown: function () {
            try { if (sb && typeof sb.disarmPlacement === "function") sb.disarmPlacement(true); } catch (e) {}
          }
        };
        return true;
      } catch (e) { /* fall through to the transitional arming */ }
    }
    return armFallbackPlacement();
  }

  /* TRANSITIONAL — until D exposes beginPlacement(). Lights the pads
     (additive .place, only while armed) and completes on the next pad click,
     swallowing that click so the pad does not also PLAY (§2.22). */
  function pads() {
    var out = [];
    var roots = [];
    var pop = byId("popSb");
    if (pop) roots.push(pop);
    try {
      var panes = document.querySelectorAll('[data-pane="sb"]');
      for (var i = 0; i < panes.length; i++) roots.push(panes[i]);
    } catch (e) {}
    for (var r = 0; r < roots.length; r++) {
      var found = [];
      try { found = roots[r].querySelectorAll(".pad"); } catch (e2) { found = []; }
      for (var j = 0; j < found.length; j++) out.push(found[j]);
    }
    return out;
  }
  function armFallbackPlacement() {
    /* CONTRACTS-3: with D absent, still LANDS the user on the soundboard (the
       flow must not dead-end in the editor) before lighting the pads. */
    showSoundboard();
    var list = pads();
    if (!list.length) { say("info", "Open the Soundboard, then pick a pad"); return false; }
    for (var i = 0; i < list.length; i++) { try { list[i].classList.add(PLACE_CLASS); } catch (e) {} }
    say("info", "Pick a pad to place \"" + currentName() + "\"");
    function onClick(e) {
      var t = e && e.target;
      var pad = (t && t.closest) ? t.closest(".pad") : null;
      if (!pad) return;
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      var page = numArg(pad.getAttribute("data-page"), 0);
      var index = numArg(pad.getAttribute("data-index"), 0);
      placeAt(page, index);
    }
    function onKey(e) {
      if (e && (e.key === "Escape" || e.key === "Esc")) cancelPlacement();
    }
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKey, false);
    state.placing = {
      owner: "B-fallback",
      teardown: function () {
        document.removeEventListener("click", onClick, true);
        document.removeEventListener("keydown", onKey, false);
        var ls = pads();
        for (var k = 0; k < ls.length; k++) { try { ls[k].classList.remove(PLACE_CLASS); } catch (x) {} }
      }
    };
    return true;
  }

  /* ── binding (NO I/O — a gesture does every read) ──────────────────────── */
  function onDocClick(e) {
    var t = e && e.target;
    if (!t || !t.closest) return;
    if (t.closest("#" + MEM_HOST) || t.closest("#" + MEM_BTN) ||
        t.closest("#" + EXP_HOST) || t.closest("#" + EXP_BTN)) return;
    closeAll();
  }
  function onDocKey(e) {
    if (e && (e.key === "Escape" || e.key === "Esc")) closeAll();
  }
  function bindOpeners() {
    var mb = byId(MEM_BTN), eb = byId(EXP_BTN);
    if (mb && !mb.__pfClipSessions) {
      mb.__pfClipSessions = true;
      mb.addEventListener("click", function (e) {
        if (e && e.stopPropagation) e.stopPropagation();
        var host = toggleMenu("mem");
        if (host) list();          /* the READ happens on this gesture, never at rest */
      });
    }
    if (eb && !eb.__pfClipSessions) {
      eb.__pfClipSessions = true;
      eb.addEventListener("click", function (e) {
        if (e && e.stopPropagation) e.stopPropagation();
        /* ROUND 8 (CONTRACTS-3): Export is a DIRECT ACTION. No menu opens —
           arm the placement flow (D's armPlacement, or B's fallback) and land
           on the Soundboard tab, where the pads choose the destination. Any
           open menu (e.g. memory) is closed first. */
        closeAll();
        choosePlace();
      });
    }
    var ob = byId(OPEN_BTN);
    if (ob && !ob.__pfClipSessions) {
      ob.__pfClipSessions = true;
      /* "Open file…" lives inside `.meta`, whose CORE document CAPTURE listener
         (clip.js) `swallow()`s every click there except an allowlist that does
         NOT include #openfile — an element-level listener would be starved
         (stopPropagation) and never fire (verified live). Bind on the SAME
         node + phase as that listener (document, capture): stopPropagation()
         does not stop other listeners on the same node, so ours still runs.
         Scoped to #openfile so nothing else is claimed. */
      document.addEventListener("click", function (e) {
        var t = e && e.target;
        if (!t || !t.closest || !t.closest("#" + OPEN_BTN)) return;
        if (e.stopPropagation) e.stopPropagation();
        /* item 3: import a file through OUR in-app sound-folder browser
           (no native browser/Qt popup). */
        closeAll();
        openFile();
      }, true);
    }
  }

  function init() {
    if (state.bound) return;
    state.bound = true;
    bindOpeners();
    document.addEventListener("click", onDocClick, true);
    document.addEventListener("keydown", onDocKey, false);
  }

  PF.clipSessions = {
    init: init,
    list: list,
    open: open,
    openFile: openFile,
    loadPath: loadPath,
    forget: forget,
    renderMenu: renderMenu,
    rename: rename,
    exportClip: exportClip,
    renderExport: renderExport,
    openMenu: openMenu,
    closeMenu: closeMenu,
    closeAll: closeAll,
    currentName: currentName,
    clearCurrent: clearCurrent,
    onPlaced: onPlaced,
    placeAt: placeAt,
    placementArmed: placementArmed,
    cancelPlacement: cancelPlacement,
    kindOf: kindOf,
    colourOf: colourOf,
    kindLabel: kindLabel,
    kindClass: kindClass,
    MEM_LIMIT: MEM_LIMIT,
    HOLD_MS: HOLD_MS,
    PF_KIND: PF_KIND,
    USER_KIND: USER_KIND
  };
})();
