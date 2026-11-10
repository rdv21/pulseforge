/* PulseForge panels/routing.js — P3-PANELS (SPEC §4.3 rt pane, §6.6).
   Replaces the demo layer's APPS mock feature-by-feature while KEEPING the same
   visual structure + interaction: #applist `.arow` rows (`.an` name + a route
   <select>: Unrouted/Game/Chat/Media/Aux), drag-an-app-onto-a-strip, hint.

   NO AUTO-I/O (see soundboard.js header): the rt pane renders the demo rows at
   rest (pixel-identical). A live list is fetched only when the user actually
   interacts with a route control, and every failure is tolerated — err toast,
   resting view unchanged, never a throw.

   Routes (§6.6):
     apps   GET  /api/apps                            -> PF.models.apps
     route  POST /api/mixer/route  {app_name,group,sink_input_id}

   ROUTING-KEY HAZARD (P5 §A row 11 / §D.5): `/api/mixer/route` persists
   `routing[app] = group` and `auto_route_new_apps` keys on the app's BINARY name.
   So the wire `app` MUST be `PF.models.apps()[].key` (binary name), NEVER the
   display `name`. This file passes the semantic `app_name`; `PF.api.WIRE`
   rewrites it to the wire key `app` (and `sink_input_id` -> `sinkInputId`).

   Registers:  PF.panels.routing = { init, load, render, routeApp,
                groupForStrip, KEY_OPTIONS } */
(function () {
  "use strict";

  var OPTIONS = [
    { label: "Unrouted", group: "" },
    { label: "Game", group: "game" },
    { label: "Chat", group: "chat" },
    { label: "Media", group: "media" },
    { label: "Aux", group: "aux" }
  ];

  var state = { bound: false, apps: null, loading: false, menu: null, menuRow: null, hi: -1, dragStrip: null };

  function toasts() { return (window.PF && window.PF.shell && window.PF.shell.toasts) || (window.PF && window.PF.toasts) || null; }
  function err(msg) { var t = toasts(); if (t && typeof t.err === "function") { try { t.err(msg); } catch (e) {} } }
  function ok(msg) { var t = toasts(); if (t && typeof t.ok === "function") { try { t.ok(msg); } catch (e) {} } }
  function info(msg) { var t = toasts(); if (t && typeof t.info === "function") { try { t.info(msg); } catch (e) {} } }
  function api() { return window.PF && window.PF.api; }
  function models() { return (window.PF && window.PF.models) || {}; }

  function pane() { return document.querySelector('[data-pane="rt"]'); }
  function listHost() { return document.getElementById("applist"); }

  function groupLabel(group) {
    var g = String(group || "");
    for (var i = 0; i < OPTIONS.length; i++) if (OPTIONS[i].group === g.toLowerCase()) return OPTIONS[i].label;
    return "Unrouted";
  }

  /* ── live list ──────────────────────────────────────────────────────────── */
  /* `quiet` is load-bearing for the pixel gate: this pane's rows are authored
     placeholders in the markup, so a SILENT failure (no toast, no re-render)
     leaves the resting render byte-identical while the harness serves no /api.
     `load(true)` is used by the auto-refresh paths; the explicit in-list click
     stays loud. */
  function load(quiet) {
    var a = api();
    if (state.loading) return null;
    if (!a || typeof a.get !== "function") { if (!quiet) err("App list unavailable"); return null; }
    state.loading = true;
    var r;
    try { r = a.get("/api/apps", null, quiet ? { quiet: true } : null); }
    catch (e) { state.loading = false; if (!quiet) err("App list failed"); return null; }
    if (!r || typeof r.then !== "function") { state.loading = false; if (!quiet) err("App list unavailable"); return null; }
    r.then(function (res) {
      state.loading = false;
      if (!res || !res.ok) { if (!quiet) err("App list failed (" + ((res && res.status) || "network") + ")"); return; }
      var m = models();
      state.apps = (typeof m.apps === "function") ? m.apps(res.data || {}) : [];
      render();
    }, function () { state.loading = false; if (!quiet) err("App list failed"); });
    return r;
  }

  /* Auto-refresh plumbing. NO POLLING: the pane reads on open (quiet) and again
     only when the backend signposts {"type":"apps"} (apps launched/exited). The
     channel strips (shell/strips.js) listen to the same nudge for their app
     labels. Skipped entirely in a pop-out window — html[data-popout] hides the
     whole app, so the pane cannot be seen there. */
  function isPopout() {
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    return !!(w && typeof w.isPopout === "function" && w.isPopout());
  }
  function paneOpen() {
    var p = pane();
    var w = document.getElementById("wing");
    return !!(p && p.classList && p.classList.contains("on") && w && w.classList.contains("open"));
  }
  function onWsMsg(msg) {
    if (msg && msg.type === "apps" && paneOpen()) { try { load(true); } catch (e) {} }
  }

  function selectFor(app) {
    var s = document.createElement("select");
    s.title = "Route to channel";
    var want = groupLabel(app.group);
    for (var i = 0; i < OPTIONS.length; i++) {
      var o = document.createElement("option");
      o.textContent = OPTIONS[i].label;
      if (OPTIONS[i].label === want) o.selected = true;
      s.appendChild(o);
    }
    s.value = want;      /* belt-and-braces: reflect the current group */
    return s;
  }

  /* Build the app record for THE ROW the user acted on.
     Routing is persisted per app KEY (binary name), so several rows can share
     one key (a browser holding several streams). The old handler resolved the
     row via `appByKey(key)`, which returns the FIRST match — so changing row 3
     sent row 1's sink-input id (proven live). Always take the id/name from the
     row itself. */
  function rowApp(row) {
    if (!row) return null;
    var key = rowKey(row);
    if (!key) return null;
    var id = -1;
    if (row.dataset && row.dataset.id != null && row.dataset.id !== "") {
      var n = parseInt(row.dataset.id, 10);
      if (isFinite(n)) id = n;
    }
    var an = row.querySelector ? row.querySelector(".an") : null;
    var name = (row.dataset && row.dataset.name) || (an ? an.textContent : "") || key;
    return { key: key, name: name, id: id };
  }

  /* Routing is per key: every row for that app must show the new group. */
  function syncRows(key, group) {
    if (!key) return;
    var label = groupLabel(group);
    var rows = document.querySelectorAll("#applist .arow");
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].dataset && rows[i].dataset.key === key) {
        var s = rows[i].querySelector("select");
        if (s) s.value = label;
      }
    }
  }

  function appByKey(key) {
    if (!state.apps) return null;
    for (var i = 0; i < state.apps.length; i++) if (state.apps[i].key === key) return state.apps[i];
    return null;
  }

  function appByName(name) {
    if (!state.apps) return null;
    for (var i = 0; i < state.apps.length; i++) if (state.apps[i].name === name) return state.apps[i];
    return null;
  }

  function render() {
    var h = listHost();
    if (!h) return;
    h.innerHTML = "";
    var apps = state.apps || [];
    for (var i = 0; i < apps.length; i++) {
      var app = apps[i];
      var d = document.createElement("div");
      d.className = "arow";
      d.dataset.i = String(i);
      d.dataset.key = app.key;
      d.dataset.name = app.name;
      if (app.id != null) d.dataset.id = String(app.id);

      /* DRAG: THE WHOLE CARD IS THE HANDLE (owner request).
         This once had to be the NAME only, because a `draggable="true"`
         ANCESTOR swallowed the native <select> popup. That constraint is gone:
         the route control no longer uses the native popup (it opens the in-page
         .rtmenu, and `onDown` preventDefaults the select's own mousedown, so a
         drag can never start from the select itself). So the entire row drags —
         which is what "drag the card onto a channel" means. The payload is the
         app NAME; the ROUTE is resolved by KEY in onDrop (ROUTING-KEY HAZARD). */
      d.draggable = true;
      d.title = "Drag onto a channel strip to route";
      d.addEventListener("dragstart", function (ev) {
        var row = (ev.target && ev.target.closest) ? ev.target.closest(".arow") : null;
        var name = (row && row.dataset) ? row.dataset.name : "";
        try { ev.dataTransfer.setData("text/plain", name); } catch (e) {}
        try { ev.dataTransfer.effectAllowed = "move"; } catch (e) {}
        /* Remember the KEY for the drop: routing persists per binary key, so the
           drop must be able to route even if the list re-renders mid-drag. */
        if (row && row.dataset) {
          state.dragKey = row.dataset.key || "";
          state.dragName = name;
          var dn = parseInt(row.dataset.id, 10);
          state.dragId = isFinite(dn) ? dn : -1;
        }
        if (row && row.classList) row.classList.add("dragging");
      });
      d.addEventListener("dragend", function () {
        d.classList.remove("dragging");
        state.dragKey = null; state.dragName = null; state.dragId = -1;
        clearDragHighlight();
      });
      var an = document.createElement("span");
      an.className = "an";
      an.textContent = app.name;
      d.appendChild(an);

      d.appendChild(selectFor(app));
      h.appendChild(d);
    }
  }

  /* ── routing ────────────────────────────────────────────────────────────── */
  function routeApp(app, group) {
    var a = api();
    if (!app || !app.key) { err("No routing key for app"); return null; }
    if (!a || typeof a.post !== "function") { err("Routing unavailable"); return null; }
    var id = (app.id == null) ? -1 : app.id;
    var r;
    try {
      r = a.post("/api/mixer/route", { app_name: app.key, group: group, sink_input_id: id });
    } catch (e) { err("Routing failed"); return null; }
    if (!r || typeof r.then !== "function") { err("Routing unavailable"); return null; }
    r.then(function (res) {
      if (res && res.ok) {
        if (group) ok(app.name + " → " + groupLabel(group));
        else info(app.name + " → Unrouted");
        app.group = group;
        /* immediate feedback: reflect the applied group on EVERY row for this
           app (the backend moves all of its streams), instead of waiting for
           the apps nudge to re-render. */
        syncRows(app.key, group);
        /* channel-strip labels too. MUST run AFTER this POST resolves: the
           refresh is a GET, and firing it optimistically raced the write
           (the strip read "none"). The backend persists by key but pushes no
           WS nudge on this path, so this is the only refresh the strips get. */
        var st = window.PF && window.PF.shell && window.PF.shell.strips;
        if (st && typeof st.refreshApps === "function") { try { st.refreshApps(); } catch (e) {} }
      } else err("Routing failed (" + ((res && res.status) || "network") + ")");
    }, function () { err("Routing failed"); });
    return r;
  }

  /* NOTE: `.arow` is deliberately NOT draggable in the live list — only `.an` is.
   See render() for why (a draggable ancestor kills the native <select> popup). */

/* strip data-ch -> a routable channel group; master/mic have none (demo rule). */
  function groupForStrip(strip) {
    var ch = (strip && strip.dataset) ? strip.dataset.ch : null;
    if (!ch) return null;
    if (ch === "master" || ch === "mic") return null;
    return ch;
  }

  function rowKey(row) {
    if (row && row.dataset && row.dataset.key) return row.dataset.key;
    return null;
  }

  /* ── custom route menu ──────────────────────────────────────────────────
     The route control is a native <select>. A native <select> renders its
     options in a SEPARATE OS popup window, and in the live desktop host
     (frameless + transparent QQuick WebEngineView on Wayland) that popup never
     stays up: it is created and torn down within ~1-2 frames, so the control is
     "visible but does nothing" — the reported Live-vs-simulation bug. THIS IS
     NOT fixable by preventDefault (proven: Chromium still creates the popup
     surface). The app already solved the identical problem for the OUT/IN/AUX/STRM
     device pills by NOT using a native select; we do the same here.

     We keep the <select> element in the DOM untouched (so the resting render —
     and therefore the pixel goldens — do not move at all) and intercept its
     pointer/keyboard activation to open our own in-page menu instead. */
  function closeMenu() {
    if (state.menu && state.menu.parentNode) state.menu.parentNode.removeChild(state.menu);
    state.menu = null;
    state.menuRow = null;
    state.hi = -1;
  }
  function menuOpen() { return !!state.menu; }

  function placeMenu(menu, sel) {
    var r = (sel && sel.getBoundingClientRect) ? sel.getBoundingClientRect() : null;
    if (!r) return;
    var w = Math.max(120, Math.round(r.width));
    var left = Math.max(6, Math.min(r.left, (window.innerWidth || 1200) - w - 6));
    menu.style.width = w + "px";
    menu.style.left = left + "px";
    var top = r.bottom + 4;
    if (top + 220 > (window.innerHeight || 800)) top = Math.max(6, r.top - 224);
    menu.style.top = top + "px";
  }

  function menuItems() {
    return state.menu ? Array.prototype.slice.call(state.menu.querySelectorAll(".rtitem")) : [];
  }
  function setHi(i) {
    var items = menuItems();
    if (!items.length) { state.hi = -1; return; }
    state.hi = Math.max(0, Math.min(items.length - 1, i));
    for (var j = 0; j < items.length; j++) items[j].classList.toggle("hl", j === state.hi);
  }
  function moveHi(d) { setHi(state.hi < 0 ? 0 : state.hi + d); }

  function openMenu(sel, row) {
    if (!sel || !row) return null;
    closeMenu();
    var menu = document.createElement("div");
    menu.className = "rtmenu";
    menu.setAttribute("role", "listbox");
    menu.setAttribute("aria-label", "Route to channel");
    var cur = groupLabel(sel.value);
    var start = 0;
    for (var i = 0; i < OPTIONS.length; i++) {
      var it = document.createElement("div");
      it.className = "rtitem" + (OPTIONS[i].label === cur ? " on" : "");
      it.setAttribute("role", "option");
      it.setAttribute("aria-selected", OPTIONS[i].label === cur ? "true" : "false");
      it.dataset.group = OPTIONS[i].group;
      var nm = document.createElement("span"); nm.className = "rn"; nm.textContent = OPTIONS[i].label;
      it.appendChild(nm);
      if (OPTIONS[i].label === cur) { var ck = document.createElement("span"); ck.className = "rck"; ck.textContent = "\u2713"; it.appendChild(ck); start = i; }
      (function (grp) {
        it.addEventListener("click", function (e) {
          if (e.stopPropagation) e.stopPropagation();
          if (e.preventDefault) e.preventDefault();
          choose(row, grp);
          closeMenu();
        });
      })(OPTIONS[i].group);
      menu.appendChild(it);
    }
    document.body.appendChild(menu);
    state.menu = menu;
    state.menuRow = row;
    placeMenu(menu, sel);
    setHi(start);
    return menu;
  }

  /* Route the row the user acted on to `group`. Shared by the menu, the native
     change fallback, and drops. */
  function choose(row, group) {
    var rowScoped = rowApp(row);
    if (rowScoped) { routeApp(rowScoped, group); return; }
    /* resting demo row (no key yet): fetch the live list, then route by the
       row's displayed name once keys are known. */
    var name = (row.dataset && row.dataset.name) ? row.dataset.name
      : ((row.querySelector(".an") || {}).textContent || "");
    var a = api();
    if (!a || typeof a.get !== "function") return;
    a.get("/api/apps").then(function (res) {
      if (!res || !res.ok) { err("App list failed (" + ((res && res.status) || "network") + ")"); return; }
      var m = models();
      state.apps = (typeof m.apps === "function") ? m.apps(res.data || {}) : [];
      render();
      var app = appByName(name);
      if (app) routeApp(app, group);
      else err("App not found: " + name);
    }, function () { err("App list failed"); });
  }

  /* ── event takeover ─────────────────────────────────────────────────────── */

  /* Intercept the route <select>'s activation BEFORE the native popup opens.
     Runs in the CAPTURE phase on mousedown (the native popup is spawned from
     the platform mouse-down), and opens our own menu instead. */
  function onDown(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var sel = (String(t.tagName || "").toLowerCase() === "select") ? t : null;
    if (!sel) return;
    var row = t.closest("#applist .arow");
    if (!row) return;
    if (e.stopPropagation) e.stopPropagation();
    /* `preventDefault` alone does NOT stop Chromium building the native popup
       surface, but it does stop the select's own activation; the in-page menu
       is what the user actually uses. */
    if (e.preventDefault) e.preventDefault();
    if (menuOpen() && state.menuRow === row) { closeMenu(); return; }
    openMenu(sel, row);
  }

  /* Keyboard parity with the device pills: Enter/Space opens, arrows move,
     Enter selects, Escape closes. */
  function onKey(e) {
    var t = e.target;
    var onSel = t && t.closest ? t.closest("#applist .arow select") : null;
    var k = e.key;
    if (onSel && (k === "Enter" || k === " " || k === "Spacebar" || k === "ArrowDown")) {
      var row = onSel.closest(".arow");
      if (e.preventDefault) e.preventDefault();
      if (e.stopPropagation) e.stopPropagation();
      openMenu(onSel, row);
      return;
    }
    if (!menuOpen()) return;
    if (k === "Escape") { if (e.preventDefault) e.preventDefault(); closeMenu(); return; }
    if (k === "ArrowDown" || k === "ArrowUp") {
      if (e.preventDefault) e.preventDefault();
      moveHi(k === "ArrowDown" ? 1 : -1);
      return;
    }
    if (k === "Enter") {
      if (e.preventDefault) e.preventDefault();
      var it = menuItems()[state.hi];
      if (it) it.click();
    }
  }

  /* Click-away / scroll closes the menu (mirrors the device menu). The click
     that FOLLOWS the opening mousedown lands on the same select, so it must NOT
     dismiss the menu — else the dropdown would flash for one frame (exactly the
     symptom we are replacing). */
  function onDocClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.closest(".rtmenu")) return;
    if (menuOpen()) {
      var ownerRow = t.closest("#applist .arow");
      if (state.menuRow && ownerRow && ownerRow === state.menuRow) return;   /* keep open */
      closeMenu();
      return;
    }
    /* A click on the live-list area is the explicit "load apps" gesture (and it
       keeps a native <select> from opening before rows carry routing keys). */
    if (t.closest("#applist") && !state.apps) load();
  }

  /* Native change fallback (the demo/mock path + programmatic `sel.value=`).
     In the real host the popup never opens, so this mainly keeps the route
     mapping honest for tests and any non-Wayland surface. */
  function onChange(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    if (String(t.tagName || "").toLowerCase() !== "select") return;
    var row = t.closest("#applist .arow");
    if (!row) return;
    if (e.stopPropagation) e.stopPropagation();
    var group = "";
    for (var i = 0; i < OPTIONS.length; i++) if (OPTIONS[i].label === t.value) group = OPTIONS[i].group;
    choose(row, group);
  }

  /* ── drag onto a channel strip ──────────────────────────────────────────
     Dragging a card offers it to any strip. Feedback is the strip's
     `.dragover` glow (the template's rule, already in the port's CSS).
     Chromium only delivers `drop` if a `dragover` listener called
     preventDefault — the port had NO dragover handler at all, so every drag
     silently did nothing. */
  function clearDragHighlight() {
    if (state.dragStrip && state.dragStrip.classList) state.dragStrip.classList.remove("dragover");
    state.dragStrip = null;
  }

  function onDragOver(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var strip = t.closest(".strip");
    if (!strip) { clearDragHighlight(); return; }
    if (!groupForStrip(strip)) return;          /* master / mic accept nothing */
    if (e.preventDefault) e.preventDefault();   /* required to allow the drop */
    try { e.dataTransfer.dropEffect = "move"; } catch (x) {}
    if (state.dragStrip !== strip) {
      clearDragHighlight();
      state.dragStrip = strip;
      if (strip.classList) strip.classList.add("dragover");
    }
  }

  /* Route an APP KEY to a group (see routeApp, which refreshes the strips once
     the write lands). */
  function routeKeyToGroup(key, name, id, group) {
    routeApp({ key: key, name: name, id: id }, group);
  }

  function onDrop(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var strip = t.closest(".strip");
    if (!strip) return;
    clearDragHighlight();
    var name = "";
    try { name = e.dataTransfer.getData("text/plain"); } catch (x) {}
    if (!name) return;
    var group = groupForStrip(strip);
    if (!group) { err("This strip has no app list"); return; }
    if (e.stopPropagation) e.stopPropagation();
    if (e.preventDefault) e.preventDefault();

    /* ROUTING-KEY HAZARD: routing persists per BINARY key, never the display
       name. Prefer the dragged app's key, then a live row with that name, then
       a fetched list — `appByName` is the last resort. */
    if (state.dragKey) { routeKeyToGroup(state.dragKey, state.dragName || name, state.dragId, group); return; }
    var row = null;
    var rows = document.querySelectorAll("#applist .arow");
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].dataset && rows[i].dataset.name === name) { row = rows[i]; break; }
    }
    if (row && row.dataset && row.dataset.key) {
      var id = -1, n2 = parseInt(row.dataset.id, 10);
      if (isFinite(n2)) id = n2;
      routeKeyToGroup(row.dataset.key, name, id, group);
      return;
    }
    var app = appByName(name);
    if (app) { routeApp(app, group); return; }
    /* keys not loaded yet: fetch, then route by name */
    var a = api();
    if (!a || typeof a.get !== "function") return;
    a.get("/api/apps").then(function (res) {
      if (!res || !res.ok) { err("App list failed (" + ((res && res.status) || "network") + ")"); return; }
      var m = models();
      state.apps = (typeof m.apps === "function") ? m.apps(res.data || {}) : [];
      render();
      var found = appByName(name);
      if (found) routeApp(found, group);
      else err("App not found: " + name);
    }, function () { err("App list failed"); });
  }

  function onDragEnd() {
    state.dragKey = null; state.dragName = null; state.dragId = -1;
    clearDragHighlight();
  }

  /* Clears the glow when the pointer leaves the highlighted strip for good
     (moving between children of the SAME strip must not flicker). */
  function onDragLeave(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var strip = t.closest(".strip");
    if (!strip) return;
    var to = e.relatedTarget;
    if (to && to.closest && to.closest(".strip") === strip) return;
    if (state.dragStrip === strip) clearDragHighlight();
  }

  /* NOTE: the route menu replaces the native <select> popup (see closeMenu/openMenu):
     the native popup cannot stay open in the live Quick/WebEngine host; the
     click-away + "load apps" click therefore live in onDocClick (init). */

  /* Opening this pane is the explicit gesture that triggers the first (quiet)
     live load. TWO openers exist and they take DIFFERENT code paths in rail.js:
       • the rail TAB  -> rail.js's own document-level CAPTURE listener calls its
                          closure-local `open()`, which is NOT the exported
                          `PF.shell.rail.open`;
       • the palette   -> calls the exported `PF.shell.rail.open(p)`.
     So wrapping the export alone covers only the palette (which is why the
     pane auto-loaded there but NOT on a real tab click — the reported bug).
     The tab is handled by our OWN document capture listener: same node + phase
     as rail.js, and `stopPropagation()` does not stop other listeners on the
     same node, so this fires reliably (proven live). */
  function onRailClick(e) {
    var t = e.target;
    var b = (t && t.closest) ? t.closest('.bm[data-p="rt"]') : null;
    if (!b) return;
    /* one tick later: rail.js has flipped the pane class by then */
    setTimeout(function () { try { load(true); } catch (x) {} }, 0);
  }

  /* The palette path (and any other caller of the export). */
  function hookRail() {
    var r = window.PF && window.PF.shell && window.PF.shell.rail;
    if (!r || typeof r.open !== "function" || r.__pfRoutingHooked) return false;
    r.__pfRoutingHooked = true;
    var real = r.open;
    r.open = function (p) {
      var res = real.apply(this, arguments);
      if (p === "rt") { setTimeout(function () { try { load(true); } catch (e) {} }, 0); }
      return res;
    };
    return true;
  }

  function init() {
    hookRail();
    /* the REAL rail-tab gesture (see onRailClick) */
    document.addEventListener("click", onRailClick, true);
    /* a direct programmatic open (rail.open("rt") before this module inited)
       may already have the pane showing — read once if so. */
    if (paneOpen() && !state.apps) { try { load(true); } catch (e) {} }
    if (state.bound) return;
    state.bound = true;
    /* NOTE: no separate `click` handler for the route control — the menu opens
       from onDown (capture) so it beats the native popup; onDocClick covers
       click-away AND the explicit "load apps" click on an unpopulated list. */
    document.addEventListener("mousedown", onDown, true);
    document.addEventListener("keydown", onKey, true);
    document.addEventListener("click", onDocClick, true);
    document.addEventListener("change", onChange, true);
    /* drag a card onto a channel strip. `dragover` MUST preventDefault or
       Chromium never delivers the drop (the port had no dragover handler at
       all — every drag was a silent no-op). */
    document.addEventListener("dragover", onDragOver, true);
    document.addEventListener("dragleave", onDragLeave, true);
    document.addEventListener("drop", onDrop, true);
    document.addEventListener("dragend", onDragEnd, true);
    /* apps launched/exited -> backend signposts {"type":"apps"}; refresh the
       list IF the pane is the one on screen. No polling. Skipped in a pop-out
       window (the whole app is hidden there). */
    var w = window.PF && window.PF.ws;
    if (w && typeof w.subscribe === "function" && !isPopout()) {
      try { w.subscribe(onWsMsg); } catch (e) {}
    }
  }

  window.PF = window.PF || {};
  window.PF.panels = window.PF.panels || {};
  window.PF.panels.routing = {
    init: init,
    load: load,
    render: render,
    refreshApps: function () { return load(true); },
    routeApp: routeApp,
    groupForStrip: groupForStrip,
    choose: choose,
    OPTIONS: OPTIONS
  };
})();
