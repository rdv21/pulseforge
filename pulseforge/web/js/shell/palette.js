/* PulseForge shell — command palette (P2-SHELL).
   Owns #palette/#palCard/#palIn/#palList (SPEC 4.5): ⌘K/Ctrl+K toggles it, live
   search filters, ArrowUp/Down move the selection, Enter runs, Escape / backdrop
   close. The 14 commands replace the demo's local stubs with the real surface:
   panes via PF.shell.rail, skin via PF.shell.theme, mute-all via
   PF.shell.strips, capture/publish/audition via PF.api.

   Ownership: the palette's opening/rendering used to live in demo.js. Once this
   module is live it takes over those entry points (cmd-key, #btnPal, #palIn,
   backdrop) via capture-phase listeners + stopPropagation, so the demo's
   handlers cannot double-fire. demo.js still owns everything outside this
   module's scope (cover art, EQ, pop-out dragging, app routing).

   Registers:  PF.shell.palette = { init, open, close, toggle, isOpen, run, commands } */
(function () {
  "use strict";

  /* The 14 commands — icons + labels copied verbatim from the template. Runs are
     wired to the shell surface instead of the demo's local stubs. */
  var CMDS = [
    { ic: "\u23fa", t: "Capture mix \u2014 all channels", run: function () { doCapture(); } },
    { ic: "\ud83c\udf9b", t: "Open Soundboard", run: function () { openPane("sb"); } },
    { ic: "\ud83c\udf99", t: "Open Mic chain", run: function () { openPane("mic"); } },
    { ic: "\u23fa", t: "Open Capture", run: function () { openPane("cap"); } },
    { ic: "\u2194", t: "Open App Routing", run: function () { openPane("rt"); } },
    { ic: "\ud83c\udf9a", t: "Open Mic Settings (Simple)", run: function () { openPane("mic"); openEditorPop("#popMic"); } },
    { ic: "\u2702", t: "Open Clip Editor", run: function () { openEditorPop("#popClip"); } },
    { ic: "\ud83c\udfa8", t: "Cycle accent colour", run: function () { cycleAccent(); } },
    { ic: "\u25d0", t: "Toggle flat / blurred", run: function () { toggleFinish(); } },
    { ic: "\u2600", t: "Toggle dark / light", run: function () { toggleTheme(); } },
    { ic: "\ud83d\udd07", t: "Mute all channels", run: function () { setAllMuted(true); } },
    { ic: "\ud83d\udd0a", t: "Unmute all channels", run: function () { setAllMuted(false); } },
    { ic: "\ud83d\udd00", t: "Audition channel in editor", run: function () { audition(); } },
    { ic: "\u2605", t: "Publish clip", run: function () { publish(); } }
  ];

  var idx = 0;
  var items = [];
  var bound = false;

  function $(sel) { return document.querySelector(sel); }

  function toast(msg, kind) {
    if (window.PF && window.PF.toasts && typeof window.PF.toasts[kind] === "function") {
      window.PF.toasts[kind](msg);
    }
  }

  function post(path, params) {
    var a = window.PF && window.PF.api;
    if (a && typeof a.post === "function") { try { return a.post(path, params); } catch (e) { return null; } }
    return null;
  }

  /* ── delegated run targets (each guarded; PF.* may not be present yet) ── */
  function openPane(p) {
    var r = window.PF && window.PF.shell && window.PF.shell.rail;
    if (r && typeof r.open === "function") { r.open(p); return; }
    var t = document.querySelector('.bm[data-p="' + p + '"]');
    if (t) t.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window }));
  }

  /* Same geometry as the template's openPop: show, then clamp into the viewport. */
  function showPop(sel) {
    var p = $(sel);
    if (!p) return;
    p.classList.add("show");
    var r = p.getBoundingClientRect();
    if (r.right > window.innerWidth - 8) p.style.left = Math.max(8, window.innerWidth - r.width - 24) + "px";
    if (r.left < 8) p.style.left = "24px";
    if (r.bottom > window.innerHeight - 8) p.style.top = Math.max(8, window.innerHeight - r.height - 24) + "px";
  }

  /* Open an editor, PREFERRING a real OS window: in the desktop host the
     QWebChannel bridge raises the pop-out. A plain browser (and the pop-out
     window itself) falls back to the inline overlay. */
  function openEditorPop(sel) {
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    var route = (sel === "#popMic") ? "mic" : "clip";
    if (w && typeof w.openPopout === "function" &&
        !(typeof w.isPopout === "function" && w.isPopout())) {
      if (w.openPopout(route)) return true;
    }
    showPop(sel);
    return false;
  }

  function cycleAccent() {
    var th = window.PF && window.PF.shell && window.PF.shell.theme;
    var a = th && typeof th.cycleAccent === "function"
      ? th.cycleAccent()
      : (document.documentElement.getAttribute("data-accent") || "cyan");
    toast("Accent: " + a, "info");
  }
  function toggleFinish() {
    var th = window.PF && window.PF.shell && window.PF.shell.theme;
    var f = th && typeof th.toggleFinish === "function"
      ? th.toggleFinish()
      : (document.documentElement.getAttribute("data-finish") || "flat");
    toast("Finish: " + f, "info");
  }
  function toggleTheme() {
    var th = window.PF && window.PF.shell && window.PF.shell.theme;
    var t = th && typeof th.toggleTheme === "function"
      ? th.toggleTheme()
      : (document.documentElement.getAttribute("data-theme") || "dark");
    toast("Theme: " + t, "info");
  }
  function setAllMuted(muted) {
    var s = window.PF && window.PF.shell && window.PF.shell.strips;
    if (s && typeof s.setAllMuted === "function") {
      s.setAllMuted(muted);
      toast(muted ? "All channels muted" : "All channels unmuted", muted ? "err" : "ok");
      return;
    }
    /* fallback (no strips module): reflect on the toggle buttons only */
    var btns = document.querySelectorAll(".tbtn");
    for (var i = 0; i < btns.length; i++) {
      if (btns[i].textContent.indexOf("MUTE") < 0) continue;
      btns[i].classList.toggle("on", muted);
      btns[i].classList.toggle("r", muted);
    }
    toast(muted ? "All channels muted" : "All channels unmuted", muted ? "err" : "ok");
  }
  function clipEditor() {
    return window.PF && window.PF.editors && window.PF.editors.clip;
  }

  /* §6.5 "audition channel" maps to the backend's per-channel transport and is a
     TOGGLE, exactly like the equivalent editor action (PF.editors.clip.audition:
     start -> stop). A one-shot start left the recorder running with no way to
     stop it from the palette (PF-bug-14), so a repeat run stops the channel we
     started instead of starting a second one. */
  var auditioning = null;
  function audition() {
    if (auditioning) {
      post("/api/soundboard/channel/stop", { channel: auditioning });
      toast("Audition stopped", "info");
      auditioning = null;
      return null;
    }
    auditioning = "game";
    post("/api/soundboard/channel/start", { channel: auditioning });
    toast("Auditioning: Game", "info");
    return null;
  }

  /* Publish the LOADED subject, matching the editor's own Publish flow
     (PF.editors.clip): a mix/capture goes through /mix/publish and a single clip
     through /clip/publish, and BOTH inspect the response's path/conflict (the
     editor resolves a name clash via /clip/publish/resolve) rather than trusting
     a bare HTTP 200. Delegating keeps ONE writer and ONE conflict path
     (PF-bug-14: the old code always used /clip/publish and reported success on a
     200 that actually carried {path:null, conflict:{...}}). */
  function publish() {
    var C = clipEditor();
    if (C) {
      var mix = true;                         /* the editor's own default is a mix */
      try {
        if (typeof C.showingMix === "function") mix = !!C.showingMix();
        else if (typeof C.subjectOf === "function") mix = (C.subjectOf().kind === "mix");
      } catch (e) { mix = true; }
      var fn = mix ? C.publishMix : C.publishClip;
      if (typeof fn === "function") { try { fn.call(C); return; } catch (e2) { /* fall through */ } }
    }
    /* No clip-editor module: publish the SINGLE clip but still honour conflict
       state — a 200 with {path:null, conflict:{...}} is a FAILURE, not a save. */
    var inp = document.getElementById("clTitle");
    var name = (inp && inp.value) ? inp.value : "Teamfight Mix";
    var res = post("/api/soundboard/clip/publish", { name: name, overwrite: "false" });
    if (res && typeof res.then === "function") {
      res.then(function (r) {
        var d = (r && r.data) || {};
        if (d.path) { toast("Published \u201c" + name + "\u201d \u2192 ~/Music/Soundboard REC/", "ok"); return; }
        if (d.conflict) { toast("Name in use \u2014 \u201c" + name + "\u201d not saved", "err"); return; }
        if (r && r.ok) { toast("Publish returned no path", "err"); return; }
        toast("Publish failed", "err");
      });
    }
  }
  function pad(n) { return String(n).padStart(2, "0"); }
  function doCapture() {
    var d = new Date();
    var name = "capture_" + d.toISOString().slice(0, 10) + "_" + pad(d.getHours()) + pad(d.getMinutes());
    var nm = document.getElementById("clName");
    if (nm) nm.textContent = name;
    openEditorPop("#popClip");
    var msg = document.getElementById("tbMsg");
    if (msg) msg.textContent = "Captured mix \u2192 editor";
    var b = document.getElementById("btnCap");
    if (b) { b.style.transform = "scale(.96)"; setTimeout(function () { b.style.transform = ""; }, 140); }
    var res = post("/api/soundboard/capture-all", {});
    if (res && typeof res.then === "function") {
      res.then(function (r) { if (r && r.ok) toast("Captured all channels \u2014 opened in editor", "ok"); });
    } else {
      toast("Captured all channels \u2014 opened in editor", "ok");
    }
  }

  /* ── palette ── */
  function isOpen() {
    var p = $("#palette");
    return !!(p && p.classList.contains("show"));
  }

  function render(q) {
    q = (q || "").toLowerCase();
    items = CMDS.filter(function (c) { return !q || c.t.toLowerCase().indexOf(q) >= 0; });
    idx = 0;
    var h = $("#palList");
    if (!h) return;
    h.innerHTML = "";
    if (!items.length) {
      var e = document.createElement("div");
      e.className = "palItem";
      e.textContent = "No matching command";
      h.appendChild(e);
      return;
    }
    items.forEach(function (c, i) {
      var d = document.createElement("div");
      d.className = "palItem" + (i === 0 ? " sel" : "");
      var ic = document.createElement("span");
      ic.className = "ic";
      ic.textContent = c.ic;
      var tx = document.createElement("span");
      tx.textContent = c.t;
      d.appendChild(ic);
      d.appendChild(tx);
      d.addEventListener("click", function () { run(i); });
      h.appendChild(d);
    });
  }

  function open() {
    var p = $("#palette");
    if (!p) return;
    p.classList.add("show");
    var i = $("#palIn");
    if (i) { i.value = ""; i.focus(); }
    render("");
  }

  function close() {
    var p = $("#palette");
    if (p) p.classList.remove("show");
  }

  function toggle() { if (isOpen()) close(); else open(); }

  function run(i) {
    var c = items[i];
    close();
    if (c && typeof c.run === "function") c.run();
  }

  function move(delta) {
    if (!items.length) return;
    idx = Math.max(0, Math.min(items.length - 1, idx + delta));
    var its = document.querySelectorAll(".palItem");
    for (var i = 0; i < its.length; i++) its[i].classList.toggle("sel", i === idx);
  }

  function init() {
    if (bound) return;
    bound = true;

    /* capture-phase ownership: supersede the demo's palette entry points */
    document.addEventListener("click", function (e) {
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest("#btnPal")) {          /* render harness + titlebar button */
        e.preventDefault();
        e.stopPropagation();
        toggle();
        return;
      }
      if (t.id === "palette") {            /* backdrop */
        e.stopPropagation();
        close();
      }
    }, true);

    document.addEventListener("keydown", function (e) {
      var t = e.target;
      if ((e.ctrlKey || e.metaKey) && String(e.key).toLowerCase() === "k") {
        e.preventDefault();
        e.stopPropagation();
        toggle();
        return;
      }
      if (t && t.id === "palIn") {
        var k = e.key;
        if (k === "ArrowDown" || k === "ArrowUp") {
          e.preventDefault(); e.stopPropagation();
          move(k === "ArrowDown" ? 1 : -1);
        } else if (k === "Enter") {
          e.preventDefault(); e.stopPropagation();
          run(idx);
        }
      }
    }, true);

    document.addEventListener("input", function (e) {
      var t = e.target;
      if (t && t.id === "palIn") { e.stopPropagation(); render(t.value); }
    }, true);
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.palette = {
    init: init,
    open: open,
    close: close,
    toggle: toggle,
    isOpen: isOpen,
    run: run,
    commands: CMDS
  };
})();