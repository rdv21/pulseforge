/* PulseForge shell — bookmark rail (P2-SHELL).
   Owns the four `.bm[data-p]` tabs (SPEC 4.2). Behaviour mirrors the demo mock:
   clicking a tab opens the wing on that pane (one at a time); clicking the
   ALREADY ACTIVE tab toggles the wing CLOSED. The wing boots CLOSED and
   open/closed is NOT persisted — only `patch.tab` (which pane) is stored.

   Registers:  PF.shell.rail = { init, open, toggle, current, isOpen } */
(function () {
  "use strict";

  function tabs() {
    return Array.prototype.slice.call(document.querySelectorAll(".bm[data-p]"));
  }

  function wing() {
    return document.getElementById("wing");
  }

  function panes() {
    return Array.prototype.slice.call(document.querySelectorAll(".pane"));
  }

  function current() {
    var on = document.querySelector(".bm[data-p].on");
    return on ? on.dataset.p : null;
  }

  function isOpen() {
    var w = wing();
    return !!(w && w.classList.contains("open"));
  }

  function storeSet(patch) {
    var st = window.PF && window.PF.store;
    if (st && typeof st.set === "function") {
      try { st.set(patch); } catch (e) { /* store is best-effort */ }
    }
  }

  /* Apply one resolved state to the DOM. Idempotent, so the test can assert
     determinism and boot can force the closed state. */
  function apply(p) {
    var i;
    var ts = tabs();
    for (i = 0; i < ts.length; i++) {
      if (p && ts[i].dataset.p === p) ts[i].classList.add("on");
      else ts[i].classList.remove("on");
    }
    var w = wing();
    if (w) {
      if (p) w.classList.add("open");
      else w.classList.remove("open");
    }
    var ps = panes();
    for (i = 0; i < ps.length; i++) {
      if (p && ps[i].dataset.pane === p) ps[i].classList.add("on");
      else ps[i].classList.remove("on");
    }
    var wb = document.getElementById("wingBody");
    if (wb) wb.scrollTop = 0;
  }

  /* open(null) closes the wing; open(p) opens pane p and remembers `tab`. */
  function open(p) {
    apply(p || null);
    storeSet({ tab: p || null });
    return p || null;
  }

  /* Click semantics: active tab -> close; any other tab -> open that pane. */
  function toggle(p) {
    if (isOpen() && current() === p) return open(null);
    return open(p);
  }

  var bound = false;

  function init() {
    if (bound) return;
    bound = true;

    /* Capture-phase ownership: the demo layer registered its own rail handler at
       load (before this module's init), so a plain element listener here would
       run SECOND and toggle the wing back shut. Taking over in the capture phase
       and stopping propagation supersedes the demo handler, leaving exactly one
       handler (this one). */
    document.addEventListener("click", function (e) {
      var t = e.target;
      var b = (t && t.closest) ? t.closest(".bm[data-p]") : null;
      if (!b) return;
      e.stopPropagation();
      toggle(b.dataset.p);
    }, true);

    /* Boot rule (SPEC 11.5): wings start closed. Neutralise any reopen a mock
       layer performed before this module's init(). Do not touch `tab`. */
    apply(null);
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.rail = {
    init: init,
    open: open,
    toggle: toggle,
    current: current,
    isOpen: isOpen
  };
})();