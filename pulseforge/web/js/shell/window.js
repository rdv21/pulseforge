/* PulseForge shell — standalone window controls (P7+ frameless host).

   Owns the frameless-host affordances:
     • titlebar Minimize / Close buttons (both minimize to tray — owner decision)
     • drag-to-move on the titlebar blank area (QML startSystemMove via the host)
     • 8 resize edges (QML startSystemResize)
     • "grow with the wing": the OS window is sized to content, so opening the
       side wing widens the window and closing it narrows it — the mixer section
       (#main, fixed --main-w) NEVER shrinks.

   GATED on html[data-standalone], which the desktop host sets by loading the
   page with ?standalone=1. A plain browser open — including the pixel harness —
   never sets it, so the resting look is byte-identical there and this module is
   inert (its DOM additions are not created).

   Host bridge (QWebChannel, object name `bridge`, bound to THIS window):
     resize(w, h) · move() · resizeBegin(edges) · hide() · quit()
   `edges` are Qt edge bits: Top=1 Left=2 Right=4 Bottom=8.

   Registers:  PF.shell.window = { init, isStandalone, minimize, close, quit,
                 requestResize, contentSize, current, hasBridge } */
(function () {
  "use strict";

  var STANDALONE = /(?:^|[?&])standalone=1(?:&|$)/.test(window.location.search || "");
  /* Settings > Window: "remember size & position" is passed IN by the host via the
     URL (no /api read at rest — the pixel harness serves static files only).
     `rw`/`rh` carry the last user-resized geometry (wing-closed). When remember is
     on the page does NOT force the fixed content size at boot; it keeps the size
     the host applied and treats `rw` as the wing-closed base width. */
  var REMEMBER = /(?:^|[?&])remember=1(?:&|$)/.test(window.location.search || "");
  function urlNum(key) {
    var m = new RegExp("[?&]" + key + "=(\\d+)").exec(window.location.search || "");
    var n = m ? parseInt(m[1], 10) : NaN;
    return isFinite(n) && n > 0 ? n : 0;
  }
  var REMEMBER_W = urlNum("rw"), REMEMBER_H = urlNum("rh");
  /* A pop-out window (Clip Editor / Mic Settings) loads with ?popout=1 + a hash.
     It must show ONLY its editor, not the whole app, so html[data-popout] hides
     the main shell (see css/app.css). Without this the pop-out OS windows
     rendered the full app chrome under the editor. */
  var POPOUT = /(?:^|[?&])popout=1(?:&|$)/.test(window.location.search || "");

  var state = { standalone: STANDALONE, popout: POPOUT, bridge: null, lastW: 0, lastH: 0,
                bound: false, popBound: false, animateNext: false,
                remember: REMEMBER, baseW: 0, baseH: 0 };

  function html() { return document.documentElement; }
  function el(id) { return document.getElementById(id); }
  function notify(msg, kind) {
    var t = window.PF && window.PF.toasts;
    if (t && typeof t[kind || "info"] === "function") { try { t[kind || "info"](msg); } catch (e) {} }
  }

  if (STANDALONE) html().setAttribute("data-standalone", "");
  if (POPOUT) html().setAttribute("data-popout", "");

  function isStandalone() { return state.standalone; }
  function isPopout() { return state.popout; }
  function hasBridge() { return !!(state.bridge); }
  function current() { return { w: state.lastW, h: state.lastH }; }

  /* ── host bridge (QWebChannel) ─────────────────────────────────────────── */
  function doConnect() {
    try {
      if (typeof QWebChannel === "undefined" || typeof qt === "undefined") return;
      new QWebChannel(qt.webChannelTransport, function (ch) {
        state.bridge = (ch && ch.objects) ? ch.objects.bridge : null;
        if (state.bridge) {
          if (state.remember) {
            /* Keep the host-applied (remembered) geometry; seed the base from it
               so a later wing toggle grows/shrinks around the remembered size.
               The HOST persists geometry (see Controller._publish), so the page
               never needs to report it back. */
            if (REMEMBER_W) { state.baseW = REMEMBER_W; state.baseH = REMEMBER_H || 0; }
          } else {
            requestResize(); settleResize();   /* size to content once linked, then hold it */
          }
        }
      });
    } catch (e) { /* presence-only: the mock in a browser simply has none */ }
  }
  function connectBridge() {
    /* Both the main window AND a pop-out window carry a bridge: the pop-out
       needs its own so the editor's ✕ can ask the host to close its OS window. */
    if (!state.standalone && !state.popout) return;
    if (typeof QWebChannel !== "undefined") { doConnect(); return; }
    if (typeof qt === "undefined") return;
    var s = document.createElement("script");
    /* The page is served over http://127.0.0.1:8765/ (Chromium blocks the
       cross-scheme qrc:// load: "Not allowed to load local resource"), so the
       QtWebChannel client is VENDORED into the served web tree instead. Loaded
       relative to index.html, exactly like the other shell scripts. */
    s.src = "js/vendor/qwebchannel.js";
    s.onload = doConnect;
    s.onerror = function () {
      notify("Window controls unavailable: could not load the desktop bridge client", "error");
    };
    document.head.appendChild(s);
  }
  /* ARITY MATTERS with QWebChannel: a call whose argument count does not match
     the host slot's declared signature is SILENTLY DROPPED (no JS throw, no host
     call). The host declares move/hide/quit as @Slot() and resizeBegin as
     @Slot(int), so always passing two arguments broke everything except
     resize(w, h). Dispatch by the caller's real argument count. */
  function bridgeCall(name, a, b) {
    var br = state.bridge;
    if (!br || typeof br[name] !== "function") return false;
    try {
      if (arguments.length >= 3) br[name](a, b);
      else if (arguments.length === 2) br[name](a);
      else br[name]();
      return true;
    } catch (e) { return false; }
  }

  /* ── window controls ───────────────────────────────────────────────────── */
  function minimize() {
    if (bridgeCall("hide")) return true;
    /* Reached ONLY when the host bridge is not linked — this IS the desktop app,
       so the old "available in the desktop app" wording was misleading. Say what
       actually went wrong instead. */
    notify("Window controls unavailable: desktop bridge not connected", "error");
    return false;
  }
  /* The owner decided the ✕ ALSO minimizes to tray (audio keeps running).
     Quit lives on the tray icon's right-click menu in the host. */
  function close() { return minimize(); }
  function quit() { if (!bridgeCall("quit")) notify("Window controls unavailable: desktop bridge not connected", "error"); }

  /* ── pop-out OS windows (host bridge) ────────────────────────────────────
     Chromium cannot create a second top-level OS window, so the editors ask the
     host (QWebChannel `bridge`) to raise the real Clip/Mic window. Returns true
     when the host accepted the call; false in a plain browser, where the caller
     falls back to showing the editor inline. */
  function openPopout(route) {
    var r = String(route == null ? "" : route).trim().toLowerCase();
    if (!r) return false;
    return bridgeCall("openPopout", r);
  }
  function closePopout(route) {
    var r = String(route == null ? "" : route).trim().toLowerCase();
    if (!r) return false;
    return bridgeCall("closePopout", r);
  }
  /* Inside a pop-out: dismiss THIS OS window (the editor's ✕ is the page's only
     affordance for closing it, since the pop-out is not frameless-with-controls). */
  function closeSelf() {
    if (!state.popout) return false;
    return bridgeCall("close");
  }

  /* ── content-driven window size (grows with the wing) ────────────────────
     THE WINDOW ANIMATES, DRIVEN PER-FRAME FROM HERE.

     Measured on this box, animating a toplevel's width:
       · QML `Behavior on width` ............  6 commits / 600ms, ~65px steps  (steppy)
       · width set every 16ms from the page ..  37 commits / 600ms, ~10px steps (smooth)
     So the platform is NOT the limit — driving the width ourselves each
     animation frame is. `Behavior` coalesced/quantised the updates until the
     motion visibly stepped; a per-frame sweep commits essentially every frame.

     The window therefore eases from its current size to the content target over
     the wing's own duration and curve (cubic-bezier(.4,0,.2,1), solved exactly),
     so the edge and the wing travel together.

     Timing bias, to avoid the window ever clipping the wing mid-flight:
       · GROW  is slightly SHORTER (280ms) — the window is always wide enough
                for the wing to slide into;
       · SHRINK is slightly LONGER (340ms) — the window is always at least as
                wide as the collapsing wing needs.
     BOOT/settle (force) and the wing-WIDTH slider both stay INSTANT: an edge
     resize must never feel rubber-banded. */
  function cssPx(name, fallback) {
    var v = getComputedStyle(html()).getPropertyValue(name);
    var n = parseFloat(v);
    return isFinite(n) ? n : fallback;
  }
  function wingOpen() { var w = el("wing"); return !!(w && w.classList.contains("open")); }
  function contentSize() {
    var gutter = cssPx("--gutter", 18);
    var mainW = el("main") ? el("main").offsetWidth : cssPx("--main-w", 864);
    var railW = el("rail") ? el("rail").offsetWidth : cssPx("--railw", 72);
    var wingW = wingOpen() ? cssPx("--wingw", 350) : 0;
    var tbH = el("tb") ? el("tb").offsetHeight : 51;
    var mainH = cssPx("--main-h", 486);
    var baseW = state.remember && state.baseW ? state.baseW : (gutter * 2 + mainW + railW);
    var baseH = state.remember && state.baseH ? state.baseH : (gutter * 2 + tbH + mainH);
    return {
      /* remember: the user's wing-closed width is the base; opening the wing
         ADDS the wing width to it. Otherwise the fixed content size. */
      w: Math.round(state.remember ? baseW + wingW : baseW + wingW),
      h: Math.round(baseH)
    };
  }

  /* The window width with the wing CLOSED (the value the wing's open width is
     ADDED to). remember-mode uses the user's saved wing-closed width; otherwise
     the fixed content size. Used by applyResize's safety net. */
  function wingClosedWidth() {
    if (state.remember && state.baseW) return state.baseW;
    var gutter = cssPx("--gutter", 18);
    var mainW = el("main") ? el("main").offsetWidth : cssPx("--main-w", 864);
    var railW = el("rail") ? el("rail").offsetWidth : cssPx("--railw", 72);
    return Math.round(gutter * 2 + mainW + railW);
  }

  /* Apply a size in one instant commit. SAFETY NET: while the wing is OPEN (its
     class present) the window can never be narrower than the wing — key off the
     wing's OPEN state, not the live-width read, so a frame where the read is
     momentarily 0 still floors to the closed base rather than snapping the window
     shut (that one-frame snap is a visible jitter). With no wing open the
     requested size stands verbatim, so a CLOSE can shrink freely. */
  function applyResize(w, h) {
    if (wingOpen()) {
      var floor = wingClosedWidth() + Math.max(liveWingPx(), 0);
      if (w < floor) w = Math.round(floor);
    }
    if (!bridgeCall("resize", w, h)) return false;   /* not linked yet: retry later */
    state.lastW = w; state.lastH = h;
    return true;
  }

  /* ── exact CSS `cubic-bezier(.4,0,.2,1)` ────────────────────────────────
     Solved rather than approximated so the window edge and the wing's CSS
     transition follow the SAME curve (an approximation makes them drift apart
     mid-flight, which reads as the wing lagging the edge). */
  var BEZ = [0.4, 0.0, 0.2, 1.0];
  function bezierAt(p) {
    var x1 = BEZ[0], y1 = BEZ[1], x2 = BEZ[2], y2 = BEZ[3];
    function cx(t) { var u = 1 - t; return 3 * u * u * t * x1 + 3 * u * t * t * x2 + t * t * t; }
    function cy(t) { var u = 1 - t; return 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t; }
    /* invert x(p) -> t by bisection, then read y(t) */
    var lo = 0, hi = 1, t = p;
    for (var i = 0; i < 18; i++) {
      t = (lo + hi) / 2;
      if (cx(t) < p) lo = t; else hi = t;
    }
    return cy(t);
  }

  var GROW_MS = 280;                 /* slightly ahead of the wing (.3s) */
  var SHRINK_MS = 340;               /* slightly behind it: never clip */
  var animRaf = 0;
  var animGen = 0;                   /* invalidates an in-flight sweep */

  function nowMs() {
    return (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now();
  }
  function cancelAnim() {
    animGen++;
    state.animating = false;
    if (animRaf && typeof cancelAnimationFrame === "function") { try { cancelAnimationFrame(animRaf); } catch (e) {} }
    animRaf = 0;
  }

  /* The wing's CURRENT ANIMATED width, in CSS px, read from its computed
     `flex-basis`. WHY flex-basis and not the box: during the wing's .3s
     transition, `--wingw` is already the TARGET so it is useless, and
     `getBoundingClientRect().width` is the RENDERED box — which flex-shrink
     COMPRESSES whenever the window is momentarily narrower than the row, so it
     reports the symptom (the clipped width), not the intent. `flex-basis` is the
     interpolated, uncompressed value the transition is actually driving.
     Used by applyResize's safety floor and the wing-WIDTH (slider) path. */
  function liveWingPx() {
    var w = el("wing");
    if (w) {
      try {
        var n = parseFloat(getComputedStyle(w).getPropertyValue("flex-basis"));
        if (isFinite(n)) return n;
      } catch (e) { /* fall through */ }
    }
    return wingOpen() ? cssPx("--wingw", 350) : 0;
  }

  /* The wing transition duration (the window's own travel uses the same curve). */
  var WING_MS = 300;

  /* Animate the OS window from `fromW` to `tw` while the WING FOLLOWS the
     window's APPLIED width.

     WHY WING-FOLLOWS-WINDOW (and not window-follows-wing): the OS window's
     applied size TRAILS the request by the compositor's configure/ack latency
     (~1–3 frames). Any schedule that drives the window toward a content-derived
     target therefore picks ONE of two errors mid-sweep — the window is narrower
     than the content (the rail, packed after the wing, re-CLIPS and re-REVEALS
     every frame) or wider (the right edge overshoots and retracts). BOTH read as
     the reported "elements jitter right and back to position".

     Fix: drive the window per-frame (smooth commits) and, each frame, set the
     wing's width from the window's APPLIED `innerWidth` — so the content width
     is DEFINED as the window width and can never disagree with it. The wing's
     own CSS `flex-basis` transition is disabled for the sweep (it would fight
     the JS) and restored on landing, when the `.open` class takes over. */
  function animateTo(tw, th, duration) {
    cancelAnim();
    var gen = animGen;
    var fromW = state.lastW, fromH = state.lastH;
    if (!fromW || !fromH) { applyResize(tw, th); return; }
    if (fromW === tw && fromH === th) return;
    var growing = tw >= fromW;
    var baseW = wingClosedWidth();               /* window width, wing CLOSED */
    var wingTarget = Math.max(tw - baseW, 0);
    var wEl = el("wing");
    var hadTransition = wEl ? wEl.style.transition : "";
    if (wEl) {
      wEl.style.transition = "none";             /* JS owns the wing this sweep */
      setWingWidth(wEl, (window.innerWidth || fromW) - baseW, wingTarget);
    }
    var t0 = nowMs();
    var prevW = fromW;
    state.animating = true;
    function frame() {
      if (gen !== animGen) return;                 /* superseded by a newer request */
      var p = Math.min(1, (nowMs() - t0) / duration);
      var w = Math.round(fromW + (tw - fromW) * bezierAt(p));
      /* Monotonic per direction — never re-clip / re-reveal. */
      if (growing ? (w < prevW) : (w > prevW)) w = prevW;
      prevW = w;
      if (typeof window !== "undefined") window.__pfReqW = w;
      /* The wing tracks the window's APPLIED width (content == window). */
      if (wEl) setWingWidth(wEl, (window.innerWidth || w) - baseW, wingTarget);
      var h = Math.round(fromH + (th - fromH) * bezierAt(p));
      applyResize(w, h);
      if (p < 1) animRaf = requestAnimationFrame(frame);
      else {
        animRaf = 0; state.animating = false;
        if (wEl) {                               /* hand the wing back to CSS */
          wEl.style.transition = hadTransition;
          wEl.style.flexBasis = ""; wEl.style.width = "";
        }
        applyResize(tw, th);                     /* land exactly */
      }
    }
    animRaf = requestAnimationFrame(frame);
  }

  /* Clamp the wing to [0, wingTarget] from the desired window width. */
  function setWingWidth(wEl, desired, wingTarget) {
    var ww = desired;
    if (!(ww > 0)) ww = 0;
    if (ww > wingTarget) ww = wingTarget;
    wEl.style.flexBasis = ww + "px";
    wEl.style.width = ww + "px";
  }

  function requestResize(force) {
    if (!state.standalone) return null;
    /* An in-flight wing animation OWNS the size — a stray observer fire or a
       boot `settleResize` re-assert must not interrupt it mid-sweep. That snap
       (the window jumping to the wing-CLOSED size for one frame while the wing is
       still open) was the intermittent visible glitch. The animation lands on the
       correct target anyway, so skipping here is safe; a later call re-asserts. */
    if (state.animating) return null;
    var t = contentSize();
    /* Guard against a resize feedback loop: only act when the TARGET changes
       AND the host actually accepted the call.
       The second condition matters at BOOT: `init()` runs requestResize()
       before the WebChannel script has loaded (it is injected asynchronously),
       so the bridge is absent then. Recording the target on a call the host
       never received poisons the memo — the post-link requestResize() then
       sees a "matching" target and returns early, and the host is NEVER told
       the content size. The OS window is then left at whatever size the
       compositor restored (KWin "remember window positions" replays the
       previous session's geometry), so a wing that was open at shutdown
       leaves the next launch sized as if the wing were still open. Only memo a
       resize the bridge confirmed; retry until it lands. */
    if (!force && t.w === state.lastW && t.h === state.lastH) return t;

    /* force = boot / post-link settle / any non-gesture: land instantly. */
    if (force) { cancelAnim(); applyResize(t.w, t.h); return t; }

    /* A user gesture: animate, biased by direction so the edge never clips the
       wing. `animate` is set by observeLayout only for a wing OPEN/CLOSE — a
       wing-WIDTH drag arrives with animate=false and stays instant. */
    if (state.animateNext) {
      state.animateNext = false;
      var growing = !state.lastW || t.w >= state.lastW;
      animateTo(t.w, t.h, growing ? GROW_MS : SHRINK_MS);
      return t;
    }

    cancelAnim();
    applyResize(t.w, t.h);
    return t;
  }

  /* Re-assert the content size for the first few seconds after link.
     The compositor may replay the PREVIOUS session's geometry a moment after
     the window maps (KWin "remember window positions" re-applies the stored
     size — the app's own bridge.resize then gets overwritten back to the old
     width). Bounded and boot-only: it stops after this window, so a later
     manual edge-resize is never fought. Force the re-assert past the
     memo guard, or an identical target would be skipped. */
  var SETTLE_MS = [400, 1000, 2000, 3500];
  function settleResize() {
    for (var i = 0; i < SETTLE_MS.length; i++) {
      (function (ms) { setTimeout(function () { requestResize(true); }, ms); })(SETTLE_MS[i]);
    }
  }

  /* ── drag + resize (QML startSystemMove / startSystemResize) ───────────── */
  function wireDrag() {
    var tb = el("tb");
    if (!tb) return;
    tb.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 && e.button !== undefined) return;
      var t = e.target;
      if (t && t.closest && t.closest("button,input,select,a,.dev,.tbtn2,.wc")) return;
      if (bridgeCall("move")) { tb.classList.add("dragging"); if (e.preventDefault) e.preventDefault(); }
    });
    document.addEventListener("pointerup", function () { tb.classList.remove("dragging"); });
  }

  var EDGE = { n: 1, w: 2, e: 4, s: 8, nw: 3, ne: 5, sw: 10, se: 12 };
  function wireResize() {
    if (!state.standalone) return;
    Object.keys(EDGE).forEach(function (k) {
      var h = document.createElement("div");
      h.className = "rz " + k;
      h.setAttribute("data-rz", k);
      h.addEventListener("pointerdown", function (e) {
        if (e.button !== 0 && e.button !== undefined) return;
        if (bridgeCall("resizeBegin", EDGE[k])) { if (e.preventDefault) e.preventDefault(); }
      });
      document.body.appendChild(h);
    });
  }

  /* Keep the window matched to content when the wing opens/closes or its width
     is changed. MutationObserver (NOT a ResizeObserver writing to the observed
     element — that self-loops). The lastW/lastH guard above breaks any cycle:
     a WING-WIDTH drag therefore still tracks the pointer 1:1 (instant, never
     eased), and a theme/finish change doesn't move the window at all. */
  function observeLayout() {
    if (!state.standalone || typeof MutationObserver === "undefined") return;
    var wing = el("wing");
    var lastOpen = wingOpen();
    var mo = new MutationObserver(function () {
      var nowOpen = wingOpen();
      var flipped = nowOpen !== lastOpen;
      if (flipped) lastOpen = nowOpen;
      /* ANIMATE ONLY A WING OPEN/CLOSE. A wing-WIDTH change (slider drag) must
         track the pointer 1:1 and a theme/finish change must not move the window
         at all — both arrive with the open state unchanged, so they stay instant. */
      state.animateNext = flipped;
      requestResize();
    });
    if (wing) mo.observe(wing, { attributes: true, attributeFilter: ["class", "style"] });
    mo.observe(html(), { attributes: true, attributeFilter: ["style", "data-finish"] });
  }

  /* The Window buttons are injected ONLY in standalone mode, so the browser /
     pixel-harness render of index.html is byte-identical (the gate must not
     move). They go at the end of the titlebar, after the connection dot. */
  function injectControls() {
    var tb = el("tb");
    if (!tb || el("btnMin")) return;
    var sep = document.createElement("span");
    sep.className = "tbsep"; sep.setAttribute("aria-hidden", "true");
    tb.appendChild(sep);
    var bMin = document.createElement("button");
    bMin.className = "wc"; bMin.id = "btnMin";
    bMin.title = "Minimize to tray"; bMin.setAttribute("aria-label", "Minimize to tray");
    bMin.textContent = "\u2014";                 /* — */
    bMin.addEventListener("click", function (e) { if (e.preventDefault) e.preventDefault(); minimize(); });
    tb.appendChild(bMin);
    var bQuit = document.createElement("button");
    bQuit.className = "wc quit"; bQuit.id = "btnQuit";
    bQuit.title = "Close to tray"; bQuit.setAttribute("aria-label", "Close to tray");
    bQuit.textContent = "\u2715";                 /* ✕ */
    bQuit.addEventListener("click", function (e) { if (e.preventDefault) e.preventDefault(); close(); });
    tb.appendChild(bQuit);
  }

  /* A pop-out OS window is frameless (like mainWin), so its editor header is the
     titlebar: dragging it moves the OS window via the host's startSystemMove.
     Its ✕ is the editor's own [data-close] (editors/*.js -> closeSelf()). */
  function initPopout() {
    if (state.popBound) return;
    state.popBound = true;
    /* Delegated, and scoped to the VISIBLE editor. Both editors' markup is
       present in the page, so binding the first `.ph2` hit #popClip's header
       even inside the Mic window — the drag then did nothing. Acting at gesture
       time on `.pop.show .ph2` also sidesteps the boot order (window.js inits
       before editors/clip.js has applied the hash and shown the right one). */
    document.addEventListener("pointerdown", function (e) {
      if (e.button !== 0 && e.button !== undefined) return;
      var t = e.target;
      if (!t || !t.closest) return;
      var head = t.closest(".ph2, .pftabs");
      if (!head) return;
      /* The tab strip is BODY-LEVEL (not inside a .pop), so the visible-editor
         guard only applies to the in-card .ph2 header (the Mic window). The
         strip is only ever painted in the tabbed pop-out (html[data-pfview]). */
      if (head.classList && head.classList.contains("pftabs")) {
        if (!document.documentElement.hasAttribute("data-pfview")) return;
      } else {
        var pop = head.closest(".pop");
        if (!pop || !pop.classList.contains("show")) return;   /* visible editor only */
      }
      if (t.closest("[data-close],button,input,select,a")) return;
      if (moveSelf()) { if (e.preventDefault) e.preventDefault(); }
    }, false);
  }
  function moveSelf() { if (!state.popout) return false; return bridgeCall("move"); }

  function init() {
    connectBridge();
    if (state.popout) { initPopout(); return; }   /* pop-out: chrome lives on the editor */
    if (!state.standalone) return;          /* browser: nothing else to do */
    if (state.bound) return;
    state.bound = true;

    injectControls();
    wireDrag();
    wireResize();
    observeLayout();
    requestResize();
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.window = {
    init: init,
    isStandalone: isStandalone,
    isPopout: isPopout,
    hasBridge: hasBridge,
    minimize: minimize,
    close: close,
    quit: quit,
    requestResize: requestResize,
    contentSize: contentSize,
    current: current,
    openPopout: openPopout,
    closePopout: closePopout,
    closeSelf: closeSelf,
    moveSelf: moveSelf
  };
})();
