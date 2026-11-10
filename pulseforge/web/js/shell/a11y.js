/* PulseForge shell — accessibility layer (P6-B).
   NET-NEW (SPEC §10 correction #7): the template shipped ZERO role/aria/tabindex/
   focus/prefers-reduced-motion. The static HTML now carries what can be expressed
   there (roles, names, tablists, sliders, dialog semantics). This module applies
   only what the DOM cannot express statically, i.e. state that CHANGES as the user
   interacts:

     rail tabs        aria-selected + roving tabindex (role=tablist in index.html)
     strip toggles    aria-checked  on .tbtn (STR/MUTE)
     mic switches     aria-checked  on .sw[data-sw]
     accent radios    aria-checked  on .sw2[role=radio]
     segment buttons  aria-pressed  on #segFinish/#segTheme buttons
     faders/sliders   aria-valuenow on .fader[data-fader] and .trimh
     palette listbox  role=option/id/aria-selected on .palItem + aria-activedescendant
     palette opener   aria-expanded on #btnPal (the old #btnTheme/#bmTheme
                      popover openers are gone — appearance lives in the wing)

   Contract / safety:
     * NEVER throws — every public path is wrapped; a failure is a silent no-op.
     * NO automatic I/O at rest (no fetch, no timers that fire, no socket): the
       resting pixel baseline must be backend- and timing-independent (P3 rule).
     * NO resting-pixel change: this module writes role / aria attributes /
       tabindex / id only — never style, never class, never layout. Mutations are
       observed with attributeFilter:["class"], so our own attribute writes
       cannot re-trigger the observer.
     * Does NOT trap focus; it only makes existing controls reachable and labelled.

   Registers:  PF.shell.a11y = { init, sync, reducedMotion } */
(function () {
  "use strict";

  var bound = false;

  /* ── defensive helpers ─────────────────────────────────────────────────── */
  function safe(fn) {
    try { return fn(); } catch (e) { return undefined; }
  }

  function qsa(sel) {
    return safe(function () {
      return Array.prototype.slice.call(document.querySelectorAll(sel));
    }) || [];
  }

  function txt(el) {
    return el && el.textContent ? String(el.textContent).replace(/\s+/g, " ").trim() : "";
  }

  function set(el, name, val) {
    if (!el || !el.setAttribute) return;
    safe(function () { el.setAttribute(name, String(val)); });
  }

  function get(el, name) {
    if (!el || !el.getAttribute) return null;
    return safe(function () { return el.getAttribute(name); });
  }

  /* Reduced-motion is honoured by a CSS block in app.css; expose the flag so a
     host (or a future JS animation) can read it without re-querying. */
  var reducedMotion = false;
  safe(function () {
    if (window.matchMedia) reducedMotion = !!window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  });

  /* ── labels ────────────────────────────────────────────────────────────── */
  function stripName(el) {
    var s = el.closest ? el.closest(".strip") : null;
    var n = s ? s.querySelector(".sname") : null;
    return txt(n);
  }

  function faderLabel(f) {
    var col = f.closest ? f.closest(".fcol") : null;
    var lab = col ? col.querySelector(".fcLab") : null;
    var kind = String(txt(lab)).toUpperCase();
    var suffix = (kind === "STR" || kind === "S") ? "stream level" : "volume";
    var name = stripName(f);
    return (name ? name + " " : "") + suffix;
  }

  function switchLabel(sw) {
    var block = sw.closest ? sw.closest(".block") : null;
    if (block) { var bn = block.querySelector(".bn"); return txt(bn) + " switch"; }
    var row = sw.closest ? (sw.closest(".swpill") || sw.closest(".row")) : null;
    if (row) {
      var rn = row.querySelector(".rn");
      if (rn) return txt(rn) + " switch";
      var sp = row.querySelector("span");
      if (sp) return txt(sp) + " switch";
    }
    return "switch";
  }

  function toggleLabel(b) {
    var name = stripName(b);
    var what = String(txt(b)).toUpperCase().indexOf("MUTE") >= 0 ? "mute" : "stream";
    return (name ? name + " " : "") + what;
  }

  /* ── sync passes (idempotent; zero I/O; attributes only) ───────────────── */

  /* Rail tabs: role=tablist lives in index.html; here we sync selection and a
     roving tabindex so Tab reaches the active tab and arrows move between them. */
  function syncTabs() {
    var tabs = qsa("#rail .bm[data-p]");
    if (!tabs.length) return;
    var active = -1;
    for (var i = 0; i < tabs.length; i++) if (tabs[i].classList && tabs[i].classList.contains("on")) active = i;
    if (active < 0) active = 0;
    for (var j = 0; j < tabs.length; j++) {
      var on = (j === active);
      set(tabs[j], "role", "tab");
      set(tabs[j], "aria-selected", on ? "true" : "false");
      set(tabs[j], "tabindex", on ? "0" : "-1");
      if (!get(tabs[j], "aria-label")) set(tabs[j], "aria-label", txt(tabs[j].querySelector(".tl")) || "panel");
    }
  }

  /* Strip STR/MUTE toggles -> role=switch + aria-checked from the `.on` class. */
  function syncStripToggles() {
    qsa(".strip .tbtn").forEach(function (b) {
      set(b, "role", "switch");
      set(b, "aria-checked", (b.classList && b.classList.contains("on")) ? "true" : "false");
      if (!get(b, "aria-label")) set(b, "aria-label", toggleLabel(b));
    });
  }

  /* Mic switches (.sw[data-sw]) -> role=switch + aria-checked. */
  function syncSwitches() {
    qsa(".sw[data-sw]").forEach(function (sw) {
      set(sw, "role", "switch");
      set(sw, "tabindex", "0");
      set(sw, "aria-checked", (sw.classList && sw.classList.contains("on")) ? "true" : "false");
      if (!get(sw, "aria-label")) set(sw, "aria-label", switchLabel(sw));
    });
  }

  /* Faders -> role=slider + range + live value (0-100 integer). */
  function syncFaders() {
    qsa(".strip .fader[data-fader]").forEach(function (f) {
      set(f, "role", "slider");
      set(f, "tabindex", "0");
      set(f, "aria-valuemin", "0");
      set(f, "aria-valuemax", "100");
      if (!get(f, "aria-label")) set(f, "aria-label", faderLabel(f));
      syncFader(f);
    });
  }

  function syncFader(f) {
    var v = parseFloat(f && f.dataset ? f.dataset.val : NaN);
    if (!isFinite(v)) v = parseFloat(get(f, "data-val"));
    if (!isFinite(v)) return;
    set(f, "aria-valuenow", Math.round(v * 100));
    set(f, "aria-valuetext", Math.round(v * 100) + "%");
  }

  /* Clip trim handles -> role=slider; value only known once the user drags
     (the demo writes an inline left/right %). At rest no inline value exists,
     so aria-valuenow is simply omitted rather than invented. */
  function syncTrim() {
    qsa(".trimh").forEach(function (h) {
      set(h, "role", "slider");
      set(h, "tabindex", "0");
      set(h, "aria-valuemin", "0");
      set(h, "aria-valuemax", "100");
      var v;
      if (h.classList && h.classList.contains("l")) v = parseFloat(h.style ? h.style.left : NaN);
      else { var r = parseFloat(h.style ? h.style.right : NaN); v = isFinite(r) ? (100 - r) : NaN; }
      if (isFinite(v)) set(h, "aria-valuenow", Math.round(v));
    });
  }

  /* Accent swatches -> aria-checked; segments -> aria-pressed. */
  function syncRadios() {
    qsa(".sw2[data-ac]").forEach(function (s) {
      set(s, "role", "radio");
      set(s, "tabindex", "0");
      set(s, "aria-checked", (s.classList && s.classList.contains("on")) ? "true" : "false");
      if (!get(s, "aria-label")) set(s, "aria-label", "Accent " + String(get(s, "data-ac") || ""));
    });
    qsa("#segFinish button[data-f],#segTheme button[data-t]").forEach(function (b) {
      set(b, "aria-pressed", (b.classList && b.classList.contains("on")) ? "true" : "false");
    });
  }

  /* Palette listbox: give every rendered command role=option, a stable id, and
     selection; point the searchbox at the active one. */
  function syncPalette() {
    var list = document.getElementById("palList");
    if (!list) return;
    var items = qsa("#palList .palItem");
    var selId = null;
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      if (it.classList && it.classList.contains("sel")) {
        set(it, "role", "option");
        set(it, "aria-selected", "true");
        selId = i;
      } else {
        set(it, "role", "option");
        set(it, "aria-selected", "false");
      }
      if (!get(it, "id")) set(it, "id", "pf-pal-opt-" + i);
    }
    var input = document.getElementById("palIn");
    var expanded = safe(function () {
      var p = document.getElementById("palette");
      return !!(p && p.classList && p.classList.contains("show"));
    });
    set(input, "aria-expanded", expanded ? "true" : "false");
    if (input) {
      if (selId != null && items[selId]) set(input, "aria-activedescendant", get(items[selId], "id"));
      else safe(function () { input.removeAttribute && input.removeAttribute("aria-activedescendant"); });
    }
  }

  /* Menu / palette openers report their expanded state. */
  function syncOpeners() {
    var palOpen = safe(function () {
      var p = document.getElementById("palette");
      return !!(p && p.classList && p.classList.contains("show"));
    });
    var b = document.getElementById("btnPal");
    if (b) set(b, "aria-expanded", palOpen ? "true" : "false");
  }

  function syncAll() {
    safe(syncTabs);
    safe(syncStripToggles);
    safe(syncSwitches);
    safe(syncFaders);
    safe(syncTrim);
    safe(syncRadios);
    safe(syncPalette);
    safe(syncOpeners);
  }

  /* ── fader value mirroring (does not touch the existing drag code path) ── */
  var fadersWired = false;
  function wireFaders() {
    if (fadersWired) return;
    fadersWired = true;
    qsa(".strip .fader[data-fader]").forEach(function (f) {
      if (f.__pfA11yWire) return;
      f.__pfA11yWire = true;
      ["pointerup", "pointercancel", "dblclick"].forEach(function (ev) {
        f.addEventListener(ev, function () { safe(function () { syncFader(f); }); });
      });
    });
  }

  /* ── mutation watch ─────────────────────────────────────────────────────
     Coalesced: any class change or subtree insertion anywhere re-runs a cheap
     idempotent sync on the NEXT microtask. attributeFilter:["class"] keeps our
     own attribute writes (role/aria/tabindex/id) from re-triggering the loop. */
  var scheduled = false;
  var observer = null;

  function schedule() {
    if (scheduled) return;
    scheduled = true;
    var run = function () { scheduled = false; syncAll(); };
    if (typeof queueMicrotask === "function") queueMicrotask(run);
    else if (typeof Promise === "function") { try { Promise.resolve().then(run); } catch (e) { setTimeout(run, 0); } }
    else setTimeout(run, 0);
  }

  function watch() {
    if (observer) return;
    if (typeof MutationObserver === "undefined") return;
    var target = document.body || document.documentElement;
    if (!target) return;
    safe(function () {
      observer = new MutationObserver(function () { schedule(); });
      observer.observe(target, { childList: true, subtree: true, attributes: true, attributeFilter: ["class"] });
    });
  }

  /* Arrow-key movement within a tablist/radiogroup is pure focus movement
     (native Enter/Space activation is untouched); no focus trap, no capture
     phase, and it never calls preventDefault outside its own containers. */
  function onKeydown(e) {
    safe(function () {
      var k = e.key;
      if (k !== "ArrowLeft" && k !== "ArrowRight" && k !== "ArrowUp" && k !== "ArrowDown") return;
      var t = e.target;
      if (!t || !t.closest) return;
      var group = t.closest('#rail[role=tablist],[role=radiogroup],[id="mtabs"]');
      if (!group) return;
      var items = Array.prototype.slice.call(group.querySelectorAll('[role="tab"],[role="radio"]'));
      if (items.length < 2) return;
      var idx = items.indexOf(t);
      if (idx < 0) return;
      var delta = (k === "ArrowDown" || k === "ArrowRight") ? 1 : -1;
      var next = items[(idx + delta + items.length) % items.length];
      if (next && next.focus) { e.preventDefault(); next.focus(); }
    });
  }

  /* PF-ux-4: a focusable `role="button"` span/div does NOT synthesise a click
     on Enter/Space, so every such affordance (close ✕, pad ✎/✕, etc.) must be
     activated explicitly. Delegated ONCE at the WINDOW bubble phase — after any
     owner's own document-level keydown — so an element whose owner already
     handles the key (and calls preventDefault/stopPropagation) is never
     double-fired. This also covers spans that land in the DOM later, so future
     affordances cannot be left inert. Native controls are skipped: the browser
     already activates <button>/<a>/<input>/<select>/<textarea>. */
  function onButtonActivate(e) {
    safe(function () {
      if (!e || e.defaultPrevented) return;
      var k = e.key;
      if (k !== "Enter" && k !== " " && k !== "Spacebar") return;
      var t = e.target;
      if (!t || !t.closest) return;
      var b = t.closest('[role="button"][tabindex="0"]');
      if (!b) return;
      var tag = b.tagName ? String(b.tagName).toUpperCase() : "";
      if (tag === "BUTTON" || tag === "A" || tag === "INPUT" ||
          tag === "SELECT" || tag === "TEXTAREA") return;   /* native: built-in */
      if (e.preventDefault) e.preventDefault();
      if (typeof b.click === "function") b.click();
    });
  }

  function init() {
    if (bound) return;
    bound = true;
    safe(syncAll);
    safe(wireFaders);
    safe(watch);
    safe(function () { document.addEventListener("keydown", onKeydown, false); });
    safe(function () { window.addEventListener("keydown", onButtonActivate, false); });
    /* one late pass: the shell modules (rail/theme/palette) settle their state
       during their own init()s, which run before this one in EXPECT order. */
    safe(schedule);
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.a11y = {
    init: init,
    sync: syncAll,
    reducedMotion: reducedMotion
  };
})();
