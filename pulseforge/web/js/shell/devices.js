/* PulseForge shell — device selectors (P7+).

   Turns the four titlebar device pills into real dropdowns wired to the backend:
     OUT  → GET/POST /api/devices/output     (hardware output sink)
     IN   → GET/POST /api/devices/input      (mic input source)
     AUX  → GET/POST /api/devices/aux-input  (external source into the Aux strip)
     STRM → GET/POST /api/devices/stream     (target the stream mix is sent to)

   NO AUTO-I/O (the P3/§11.6 rule): nothing is fetched at rest — the list is
   read on the explicit pill click, which is also when the menu is built. This
   keeps the resting view byte-identical (the pixel harness serves no /api).

   Writes carry the device's `internal` name plus its numeric id; aux-input is
   the one route that takes a bare `name` ("" clears it). The wire shape is
   mapped through PF.models.devices, so no wire keys live here.

   Registers:  PF.shell.devices = { init, open, close, toggle, load, select,
                 isOpen, current, ROUTES } */
(function () {
  "use strict";

  var ROUTES = {
    OUT:  { path: "/api/devices/output",    aux: false, label: "Output device" },
    IN:   { path: "/api/devices/input",     aux: false, label: "Input device" },
    AUX:  { path: "/api/devices/aux-input", aux: true,  label: "Aux input" },
    STRM: { path: "/api/devices/stream",    aux: false, label: "Stream device" }
  };

  var state = { open: null, menu: null, bound: false, hi: -1 };

  function toasts() { return (window.PF && window.PF.shell && window.PF.shell.toasts) || (window.PF && window.PF.toasts) || null; }
  function tst(kind, msg) {
    var t = toasts();
    if (t && typeof t[kind] === "function") { try { t[kind](msg); return; } catch (e) {} }
    var t2 = window.PF && window.PF.toasts;
    if (t2 && typeof t2[kind] === "function") { try { t2[kind](msg); } catch (e) {} }
  }
  function api() { return window.PF && window.PF.api; }
  function models() { return (window.PF && window.PF.models) || {}; }
  function mk(tag) {
    var v = window.PF && window.PF.view;
    if (v && typeof v.el === "function") { try { return v.el(tag); } catch (e) {} }
    return document.createElement(tag);
  }
  function pills() { return Array.prototype.slice.call(document.querySelectorAll(".dev[data-dev]")); }
  function pillFor(kind) { return document.querySelector('.dev[data-dev="' + kind + '"]'); }
  function labelSpan(pill) { return pill ? pill.querySelector("span") : null; }
  function setLabel(pill, text) {
    var s = labelSpan(pill);
    if (s) s.textContent = text || "";
  }

  /* ── menu chrome ───────────────────────────────────────────────────────── */
  function close() {
    if (state.menu && state.menu.parentNode) state.menu.parentNode.removeChild(state.menu);
    state.menu = null;
    var p = state.open ? pillFor(state.open) : null;
    if (p) p.setAttribute("aria-expanded", "false");
    state.open = null;
  }

  /* ── keyboard navigation ─────────────────────────────────────────────────
     The pills are real buttons (role=button/tabindex=0); Enter/Space opens the
     menu, Arrow keys move the highlight, Enter selects, Escape closes. Without
     this the dropdowns were mouse-only (an a11y gap the pills' own roles imply
     should exist). */
  function menuItems() {
    return Array.prototype.slice.call(document.querySelectorAll(".devmenu .devitem:not(.empty)"));
  }
  function setHi(i) {
    var items = menuItems();
    if (!items.length) { state.hi = -1; return; }
    state.hi = Math.max(0, Math.min(items.length - 1, i));
    for (var j = 0; j < items.length; j++) items[j].classList.toggle("hl", j === state.hi);
  }
  function moveHi(d) { setHi(state.hi < 0 ? 0 : state.hi + d); }

  function place(menu, pill) {
    var r = (pill.getBoundingClientRect ? pill.getBoundingClientRect() : null);
    if (!r) return;
    var w = 232;
    var left = Math.max(6, Math.min(r.left, (window.innerWidth || 1200) - w - 6));
    menu.style.left = left + "px";
    menu.style.top = (r.bottom + 6) + "px";
  }

  function buildMenu(kind, items) {
    var menu = mk("div");
    menu.className = "devmenu";
    menu.setAttribute("role", "listbox");
    menu.setAttribute("aria-label", ROUTES[kind] ? ROUTES[kind].label : "Devices");
    if (!items.length) {
      var none = mk("div");
      none.className = "devitem empty";
      none.textContent = "No devices found";
      menu.appendChild(none);
      return menu;
    }
    items.forEach(function (d) {
      var it = mk("div");
      it.className = "devitem" + (d.isDefault ? " on" : "");
      it.setAttribute("role", "option");
      it.setAttribute("aria-selected", d.isDefault ? "true" : "false");
      if (d.id != null) it.setAttribute("data-id", String(d.id));
      it.setAttribute("data-name", d.internal || "");
      var nm = mk("span"); nm.className = "dn"; nm.textContent = d.name || d.internal || "(unnamed)";
      it.appendChild(nm);
      if (d.isDefault) { var ck = mk("span"); ck.className = "dck"; ck.textContent = "\u2713"; it.appendChild(ck); }
      it.addEventListener("click", function (e) {
        if (e.stopPropagation) e.stopPropagation();
        select(kind, d);
      });
      menu.appendChild(it);
    });
    return menu;
  }

  /* ── open / load ───────────────────────────────────────────────────────── */
  function open(kind) {
    var pill = pillFor(kind);
    var route = ROUTES[kind];
    if (!pill || !route) return null;
    if (state.open === kind) { close(); return null; }
    close();
    state.open = kind;
    pill.setAttribute("aria-expanded", "true");

    var loading = mk("div");
    loading.className = "devmenu";
    loading.innerHTML = '<div class="devitem empty">Loading\u2026</div>';
    place(loading, pill);
    document.body.appendChild(loading);
    state.menu = loading;

    var a = api();
    if (!a || typeof a.get !== "function") { tst("err", "Device list unavailable"); return null; }
    a.get(route.path).then(function (res) {
      if (!res || !res.ok) { tst("err", "Device list failed (" + ((res && res.status) || "network") + ")"); close(); return; }
      var m = models();
      var items = (typeof m.devices === "function") ? m.devices(res.data || {}) : [];
      var menu = buildMenu(kind, items);
      if (state.open !== kind) return;         /* closed while loading */
      place(menu, pillFor(kind) || pill);
      if (state.menu && state.menu.parentNode) state.menu.parentNode.replaceChild(menu, state.menu);
      state.menu = menu;
      /* start the highlight on the current selection, else the first item */
      var start = 0;
      var list = menuItems();
      for (var i = 0; i < list.length; i++) { if (list[i].classList.contains("on")) { start = i; break; } }
      setHi(start);
    }, function () { tst("err", "Device list failed"); close(); });
    return route;
  }

  function toggle(kind) { return open(kind); }

  function select(kind, dev) {
    var route = ROUTES[kind];
    if (!route) return null;
    var pill = pillFor(kind);
    var params = route.aux ? { name: dev.internal || "" } : { name: dev.internal || "", node_id: dev.id };
    close();
    var a = api();
    if (!a || typeof a.post !== "function") { tst("err", "Device change unavailable"); return null; }
    var r = a.post(route.path, params);
    if (!r || typeof r.then !== "function") { tst("err", "Device change unavailable"); return null; }
    r.then(function (res) {
      if (res && res.ok) {
        var shown = dev.name || dev.internal || "";
        setLabel(pill, route.aux && !shown ? "None" : shown);
        tst("ok", route.label + ": " + (shown || "None"));
      } else {
        tst("err", route.label + " change failed (" + ((res && res.status) || "network") + ")");
      }
    }, function () { tst("err", route.label + " change failed"); });
    return params;
  }

  function current() { return state.open; }
  function isOpen() { return !!state.open; }

  /* ── hydration (once, quiet) ─────────────────────────────────────────────
     The titlebar still carries the template's placeholder names until a device
     is chosen, so on load each pill reads its route and shows the CURRENT
     selection (`is_default`). Quiet GETs: with no backend answering (the pixel
     harness serves static files only) every read fails silently and the label
     is left untouched, keeping the resting render byte-identical. */
  function hydrateOne(kind, route) {
    var a = api();
    if (!a || typeof a.get !== "function") return;
    var r;
    try { r = a.get(route.path, null, { quiet: true }); } catch (e) { return; }
    if (!r || typeof r.then !== "function") return;
    r.then(function (res) {
      if (!res || !res.ok) return;
      var m = models();
      var items = (typeof m.devices === "function") ? m.devices(res.data || {}) : [];
      var sel = null;
      for (var i = 0; i < items.length; i++) { if (items[i].isDefault) { sel = items[i]; break; } }
      if (!sel) return;
      var text = sel.name || sel.internal || "";
      if (route.aux && !sel.internal) text = "None";
      setLabel(pillFor(kind), text);
    }, function () { /* silent: no backend */ });
  }

  function hydrate() {
    Object.keys(ROUTES).forEach(function (kind) { hydrateOne(kind, ROUTES[kind]); });
  }

  /* ── event takeover ────────────────────────────────────────────────────── */
  function onClick(e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var pill = t.closest(".dev[data-dev]");
    if (pill) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      toggle(pill.getAttribute("data-dev"));
      return;
    }
    if (t.closest(".devmenu")) return;                 /* handled per item */
    if (state.open) close();                            /* click-away */
  }

  function onKey(e) {
    var k = e.key;
    var t = e.target;
    var onPill = t && t.closest ? t.closest(".dev[data-dev]") : null;

    /* open from a focused pill */
    if (onPill && (k === "Enter" || k === " " || k === "Spacebar")) {
      if (e.preventDefault) e.preventDefault();
      if (e.stopPropagation) e.stopPropagation();
      toggle(onPill.getAttribute("data-dev"));
      return;
    }
    if (!state.open) return;

    if (k === "Escape") { if (e.preventDefault) e.preventDefault(); close(); return; }
    if (k === "ArrowDown" || k === "ArrowUp") {
      if (e.preventDefault) e.preventDefault();
      moveHi(k === "ArrowDown" ? 1 : -1);
      return;
    }
    if (k === "Enter") {
      if (e.preventDefault) e.preventDefault();
      var it = menuItems()[state.hi];
      if (it) it.click();
      return;
    }
  }

  function init() {
    hydrate();
    if (state.bound) return;
    state.bound = true;
    document.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKey, false);
    if (window.addEventListener) window.addEventListener("resize", function () { if (state.open) close(); });
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.devices = {
    init: init,
    open: open,
    close: close,
    toggle: toggle,
    select: select,
    hydrate: hydrate,
    isOpen: isOpen,
    current: current,
    ROUTES: ROUTES
  };
})();
