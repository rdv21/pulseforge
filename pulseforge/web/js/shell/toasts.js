/* PulseForge shell — toasts (P2-SHELL).
   Replaces the demo layer's private toast() stub with the shell's own typed
   toast surface. Structure matches the template markup exactly
   (.toast + .ok/.info/.err, .i icon span, slide-in + auto-dismiss 2200 ms).

   Registers:  PF.shell.toasts = { init, show }
               PF.toasts       = { ok, info, err }        (SPEC 4.7) */
(function () {
  "use strict";

  var HOLD_MS = 2200;   /* template auto-dismiss */
  var OUT_MS = 240;     /* template slide-out, .toast.out animation */

  function host() {
    return document.getElementById("toasts");
  }

  function glyph(kind) {
    if (kind === "err") return "\u26a0";   /* ⚠ */
    if (kind === "ok") return "\u2713";    /* ✓ */
    return "\u25cf";                       /* ● */
  }

  /* kind: "ok" | "info" | "err" (anything else falls back to info). */
  function show(msg, kind) {
    kind = (kind === "ok" || kind === "err") ? kind : "info";
    var h = host();
    if (!h) return null;

    var el = document.createElement("div");
    el.className = "toast " + kind;

    var ic = document.createElement("span");
    ic.className = "i";
    ic.textContent = glyph(kind);

    var tx = document.createElement("span");
    tx.textContent = String(msg == null ? "" : msg);

    el.appendChild(ic);
    el.appendChild(tx);
    h.appendChild(el);

    setTimeout(function () {
      el.classList.add("out");
      setTimeout(function () {
        if (el.parentNode) el.parentNode.removeChild(el);
        else if (typeof el.remove === "function") el.remove();
      }, OUT_MS);
    }, HOLD_MS);

    return el;
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};

  window.PF.shell.toasts = {
    /* Nothing to bind: PF.toasts is a pure function surface. Present so boot.js
       can mount the module in the frozen EXPECT order. */
    init: function () {},
    show: show
  };

  window.PF.toasts = {
    ok: function (m) { return show(m, "ok"); },
    info: function (m) { return show(m, "info"); },
    err: function (m) { return show(m, "err"); }
  };
})();