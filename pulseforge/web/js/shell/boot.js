/* PulseForge shell boot (assembler).
   It: (a) guards every expected PF module so a not-yet-written file is a
   harmless no-op, (b) mounts each present module via its guarded init(), and
   (c) enforces the wing-closed boot rule (SPEC 11.5). Loaded LAST.

   The P1 demo layer (js/demo.js) was retired: it is no longer loaded, and each
   module now renders its own structure (shell/strips.js renders the mixer; the
   wing panes + pop-out inners are static template markup). */
(function(){
  "use strict";

  /* Flat module paths — every module self-registers DIRECTLY on PF
     (`window.PF.api = ...`, `window.PF.shell.strips = ...`), never under a
     nested `PF.core.*` namespace. The previous dotted form (`"core.api"`)
     resolved to `PF.core.api` and reported every core module missing. */
  var EXPECT = [
    "api", "ws", "store", "view", "models", "mic.eqDisplay", "mic.spectrum",
    "shell.toasts", "shell.rail", "shell.theme", "shell.palette", "shell.strips",
    "shell.a11y", "shell.window", "shell.devices", "shell.settings",
    "panels.soundboard", "soundBrowser", "soundAurora", "soundboardPopout",
    "panels.mic", "panels.capture", "panels.routing",
    "editors.clip", "editors.clip-sessions", "editors.mic-settings"
  ];

  /* ALIASES — a module whose FROZEN name (CLIP-EDITOR-SPEC §4.2) is not the
     dotted EXPECT path. `js/editors/clip-sessions.js` self-registers as
     `PF.clipSessions` (the spec's name), NOT `PF.editors["clip-sessions"]`, so
     without this the not-yet-written file would sit in `missing` forever and
     the app's health check (`PF.shell.boot.missing == []`, SPEC §4.1 live
     proof) would stop meaning anything in every later wave. Either registration
     works: the alias is resolved first, then the dotted path. */
  var ALIAS = { "editors.clip-sessions": "clipSessions" };
  function resolve(name){
    var a = ALIAS[name];
    if (a){ var alt = pf(a); if (alt && (typeof alt === "object" || typeof alt === "function")) return alt; }
    return pf.apply(null, name.split("."));
  }

  /* LOAD ORDER (the frozen contract — scripts execute in index.html order, so
     each entry below must sit AFTER its dependencies):
       core  →  shell  →  panels  →  editors  →  shell/boot (this file, LAST)
     `js/editors/clip-sessions.js` loads immediately after `js/editors/clip.js`
     and before boot, so its `PF.clipSessions` export exists when boot mounts it.
     The pop-out tab-strip shell is an INLINE script at the tail of index.html
     (after boot) — it needs PF.editors.clip + PF.soundboardPopout, both already
     mounted by then, and it is a no-op on the main window. */

  /* Safe accessor: never throws when PF or a sub-namespace is missing. */
  function pf(){
    var o = window.PF;
    for (var i = 0; i < arguments.length; i++){
      if (o == null) return undefined;
      o = o[arguments[i]];
    }
    return o;
  }

  /* (a) Guard each expected module: report presence, never throw. */
  var present = [], missing = [];
  for (var i = 0; i < EXPECT.length; i++){
    var mod = resolve(EXPECT[i]);
    if (mod && (typeof mod === "object" || typeof mod === "function")) present.push(EXPECT[i]);
    else missing.push(EXPECT[i]);
  }

  /* (b) Mount each present module. Modules self-register on PF.* and render /
         bind their own DOM (ids/classes preserved verbatim); boot calls init()
         once, guarded, in the frozen EXPECT order. Errors are collected, never
         thrown, and surfaced on PF.shell.boot. */
  var errors = [];
  for (var m = 0; m < EXPECT.length; m++){
    var mod2 = resolve(EXPECT[m]);
    if (mod2 && typeof mod2.init === "function"){
      try { mod2.init(); }
      catch (e) { errors.push(EXPECT[m] + ": " + ((e && e.message) || e)); }
    }
  }

  /* (c) Wing boot rule (SPEC 11.5): the wing starts CLOSED. Neutralise any
         reopen so boot is deterministic. We do NOT persist open/closed — only
         wing width + which tab. */
  function closeWing(){
    var wing = document.getElementById("wing");
    if (wing) wing.classList.remove("open");
    var bms = document.querySelectorAll(".bm[data-p]");
    for (var k = 0; k < bms.length; k++) bms[k].classList.remove("on");
    var panes = document.querySelectorAll(".pane");
    for (var j = 0; j < panes.length; j++) panes[j].classList.remove("on");
  }
  closeWing();

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.boot = {
    version: "P1",
    present: present,
    missing: missing,
    errors: errors,
    closeWing: closeWing
  };
})();
