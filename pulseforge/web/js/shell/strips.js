/* PulseForge shell — channel strips (P2-SHELL).
   Owns the 6 strips the mock layer renders into #strips (SPEC 4.1): faders,
   toggles, meters. The DOM contract is the demo/template markup (.fader[data-fader]
   .fcol, .tbtn, .vf[data-vu], .strip[data-ch]).

   Writes (backend is truth; no optimistic UI, §11.6):
     VOL fader    -> POST /api/mixer/volume          {channel,value}
     STR fader    -> POST /api/mixer/stream-volume   {channel,value}
     STR toggle   -> POST /api/mixer/stream          {channel,on}
     MUTE toggle  -> POST /api/mixer/mute            {channel,on}
   Semantic params only: PF.api is the single wire boundary and encodes the
   backend's real keys (channel / volume / enabled / muted).

   Faders THROTTLE >=40 ms (mixer/volume ~13.5 ms PipeWire write) and emit the
   LAST value on drag-end. Meters are fed by PF.ws.start(onVu) (push-only).
   fitMeters delegates to PF.view.fitMeters so the resting pixel geometry is
   identical to the demo layer's.

   Registers:  PF.shell.strips = { init, onVu, applyVu, setAllMuted, fitMeters,
                                   THROTTLE_MS } */
(function () {
  "use strict";

  var THROTTLE_MS = 40;    /* > mixer/volume's ~13.5 ms write cost */
  var METER_MIN = 56;
  var METER_MAX = 158;

  /* ── rendered structure (SPEC §4.1) ──────────────────────────────────────
     The six channel strips are RENDERED here, not by a mock: the P1 demo
     layer is retired and the shell owns the mixer DOM. The markup below is
     byte-for-byte the template's own render (the demo's `col()`), so the
     resting appearance is unchanged. `fitMeters` (view.js) supplies the
     per-strip `--meter-h` at runtime; a11y.js supplies role/aria. */
  var CH = [
    { id: "master", name: "MASTER", master: true, apps: "Main + Stream" },
    { id: "game",   name: "GAME",   apps: "cs2.exe" },
    { id: "chat",   name: "CHAT",   apps: "Discord" },
    { id: "media",  name: "MEDIA",  apps: "Spotify" },
    { id: "aux",    name: "AUX",    apps: "Firefox" },
    { id: "mic",    name: "MIC",    mic: true, apps: "" }
  ];

  function colHTML(label, cls, val, mx) {
    return '<div class="fcol"><span class="fcLab ' + cls + '">' + label + '</span>'
      + '<div class="vbar"><div class="vf' + (cls === "s" ? " st" : "") + '" data-vu data-max="' + mx + '"></div>'
      + '<div class="peak" style="bottom:0"></div><div class="clipLed"></div></div>'
      + '<div class="fader" data-fader data-val="' + val + '"><div class="ftrack"></div><div class="ffill"></div><div class="fhand"></div></div>'
      + '<span class="pct mono">' + Math.round(val * 100) + '%</span></div>';
  }

  /* The resting `.apps` text is the template's own authored placeholder (the
     per-strip app label shown before any backend read). `refreshApps()` replaces
     it with the LIVE routed app names for each channel. Keeping the placeholder
     in the markup is what holds the resting render byte-identical (the pixel
     harness serves no /api). */
  function renderStrips() {
    var host = document.getElementById("strips");
    if (!host) return;
    if (host.querySelector(".strip")) return;   /* idempotent: never double-render */
    host.innerHTML = "";
    for (var i = 0; i < CH.length; i++) {
      var c = CH[i];
      var el = document.createElement("div");
      el.className = "strip" + (c.master ? " master" : "") + (c.mic ? " mic" : "");
      el.dataset.ch = c.id;
      var apps = (c.apps && c.apps.join) ? c.apps.join(", ") : c.apps;
      var cols = c.master
        ? colHTML("M", "m", "0.90", "94") + colHTML("S", "s", "0.72", "72")
        : (c.mic ? colHTML("VOL", "m", "0.88", "42")
                 : colHTML("STR", "s", "0.60", "66") + colHTML("VOL", "m", "0.78", "82"));
      /* The MIC strip carries a settings GEAR (owner: "add a gear to the top
         right of the mic vu and slider panel"). Only MIC changes, so every
         other strip's markup stays byte-identical. The gear opens the Mic
         Settings window through the editors dispatcher (host OS window in the
         desktop app, inline overlay in a browser) — the same route the old
         "Open full mic editor" button used. */
      var head = c.mic
        ? '<div class="srow"><div class="sname">' + c.name + '</div>'
          + '<button class="sgear" id="btnMicGear" title="Mic settings" aria-label="Open mic settings">\u2699</button></div>'
        : '<div class="sname">' + c.name + '</div>';
      el.innerHTML = head
        + '<div class="apps" data-apps="">' + apps + '</div>'
        + '<div class="fwrap">' + cols + '</div>'
        + (c.master ? "" : '<div class="tg"><button class="tbtn on g">STR</button><button class="tbtn">MUTE</button></div>');
      host.appendChild(el);
      if (c.mic) wireMicGear(el);
    }
  }

  /* Open Mic Settings from the strip gear. Reuses the editor dispatcher so the
     desktop host raises the real OS window and a browser falls back inline. */
  function wireMicGear(strip) {
    var g = strip.querySelector("#btnMicGear");
    if (!g) return;
    g.addEventListener("click", function (e) {
      if (e.stopPropagation) e.stopPropagation();
      if (e.preventDefault) e.preventDefault();
      var E = window.PF && window.PF.editors;
      if (E && typeof E.openEditor === "function") { try { E.openEditor("mic-settings"); return; } catch (x) {} }
      var ed = E && E["mic-settings"];
      if (ed && typeof ed.open === "function") { try { ed.open(); } catch (x) {} }
    });
  }

  /* ── channel display: live routed-app names ──────────────────────────────
     Each strip's `.apps` line lists the apps currently routed to that channel.
     Groups are deduped (a browser holds several sink-inputs; the label should
     read "Zen", not "Zen, Zen, Zen"). MASTER has no app list (it is the summed
     bus) and keeps its authored label; MIC likewise (it is an input, not a
     routed group). Empty groups read "none" rather than blank so the row keeps
     its height. NO AUTO-I/O: only refreshApps() reads, on an explicit call or
     the WS apps nudge — never at rest. */
  function setAppsLabel(strip, text) {
    var el = strip.querySelector(".apps");
    if (el) el.textContent = text;
  }
  function applyApps(byGroup) {
    var strips = document.querySelectorAll(".strip[data-ch]");
    for (var i = 0; i < strips.length; i++) {
      var ch = strips[i].dataset.ch;
      if (ch === "master") continue;            /* summed bus: keep authored label */
      if (ch === "mic") { setAppsLabel(strips[i], ""); continue; }
      var names = (byGroup && byGroup[ch]) || [];
      setAppsLabel(strips[i], names.length ? names.join(", ") : "none");
    }
  }
  function refreshApps() {
    var api = window.PF && window.PF.api;
    if (!api || typeof api.get !== "function") return null;
    var r;
    try { r = api.get("/api/apps", null, { quiet: true }); } catch (e) { return null; }
    if (!r || typeof r.then !== "function") return null;
    r.then(function (res) {
      if (!res || !res.ok) return;
      var m = window.PF.models;
      var byGroup = (m && typeof m.appsByGroup === "function") ? m.appsByGroup(res.data || {}) : {};
      try { applyApps(byGroup); } catch (e) {}
    }, function () {});
    return r;
  }
  function onWsMsg(msg) {
    if (msg && msg.type === "apps") { try { refreshApps(); } catch (e) {} }
  }

  var raf = (typeof window !== "undefined" && window.requestAnimationFrame)
    ? window.requestAnimationFrame
    : function (cb) { return setTimeout(function () { cb(Date.now()); }, 16); };

  /* per-fader throttle state, keyed by the .fader element */
  function stateFor(f) {
    if (!f.__pfFader) {
      f.__pfFader = {
        timer: 0, pending: null, sent: null, last: 0,
        channel: null, kind: "vol", inFlight: false, again: false
      };
    }
    return f.__pfFader;
  }

  function post(path, params) {
    var a = window.PF && window.PF.api;
    if (a && typeof a.post === "function") {
      try { return a.post(path, params); } catch (e) { return null; }
    }
    return null;
  }

  function sendWrite(f) {
    var st = stateFor(f);
    if (!st.channel) return;
    var isMic = (st.channel === "mic");
    var path = isMic
      ? "/api/mic/volume"
      : (st.kind === "str" ? "/api/mixer/stream-volume" : "/api/mixer/volume");
    var val = st.pending;
    st.sent = val;
    st.again = false;
    st.inFlight = true;

    function done() {
      st.inFlight = false;
      if (st.again) { st.again = false; sendWrite(f); }
    }

    /* mic routes take `volume`; mixer routes take {channel, value} */
    var params = isMic ? { value: val } : { channel: st.channel, value: val };
    var res = post(path, params);
    if (res && typeof res.then === "function") res.then(done, done);
    else done();
  }

  /* Throttled write: at most one POST per THROTTLE_MS; the newest desired value
     is what is sent (intermediate moves collapse to the last one). */
  function enqueue(f, value) {
    var st = stateFor(f);
    st.pending = value;
    if (st.inFlight) { st.again = true; return; }
    var now = Date.now();
    var elapsed = now - st.last;
    if (elapsed >= THROTTLE_MS) {
      st.last = now;
      sendWrite(f);
    } else if (!st.timer) {
      st.timer = setTimeout(function () {
        st.timer = 0;
        st.last = Date.now();
        sendWrite(f);
      }, Math.max(0, THROTTLE_MS - elapsed));
    }
  }

  /* Emit the final value on drag-end: flush the pending move unless it is
     already the last value we sent. */
  function flush(f) {
    var st = stateFor(f);
    if (st.timer) { clearTimeout(st.timer); st.timer = 0; }
    if (st.pending == null || st.pending === st.sent) return;
    if (st.inFlight) { st.again = true; return; }
    st.last = 0;
    sendWrite(f);
  }

  function channelOf(f) {
    var s = f.closest ? f.closest(".strip") : null;
    return (s && s.dataset && s.dataset.ch) ? s.dataset.ch : null;
  }

  function kindOf(f) {
    var col = f.closest ? f.closest(".fcol") : null;
    var lab = col ? col.querySelector(".fcLab") : null;
    var text = lab ? lab.textContent.trim().toUpperCase() : "";
    return (text === "STR" || text === "S") ? "str" : "vol";
  }

  /* Paint one fader: handle + fill + pct. Geometry matches the demo exactly. */
  function setFader(f, v) {
    v = Math.max(0, Math.min(1, v));
    var h = f.querySelector(".fhand");
    var fl = f.querySelector(".ffill");
    var pct = v * 100;
    if (h) h.style.bottom = pct + "%";
    if (fl) fl.style.height = pct + "%";
    f.dataset.val = String(v);
    var col = f.closest(".fcol");
    var p = col ? col.querySelector(".pct") : null;
    if (p) p.textContent = Math.round(pct) + "%";
  }

  function disabled() {
    var de = document.documentElement;
    return !!(de && de.hasAttribute && de.hasAttribute("data-pf-no-bind"));
  }

  /* Set a toggle button's on/off visual WITHOUT issuing a write (used when
     applying saved state; never posts). */
  function setToggle(b, on) {
    b.classList.toggle("on", !!on);
    b.classList.remove("g", "r");
    var k = toggleKind(b);
    if (on) b.classList.add(k === "mute" ? "r" : "g");
  }

  /* Apply one channel's saved state to its strip (faders + toggles). Backend is
     truth (no optimistic UI): only apply fields that are actually present. */
  function applyChannelState(strip, data) {
    if (!strip || !data) return;
    var faders = strip.querySelectorAll(".fader[data-fader]");
    for (var i = 0; i < faders.length; i++) {
      var f = faders[i];
      if (kindOf(f) === "str") {
        if (data.stream_volume != null) setFader(f, num(data.stream_volume));
      } else if (data.volume != null) {
        setFader(f, num(data.volume));
      }
    }
    var btns = strip.querySelectorAll(".tbtn");
    for (var j = 0; j < btns.length; j++) {
      var b = btns[j];
      var k = toggleKind(b);
      if (k === "stream") setToggle(b, data.stream_enabled === true);
      else if (k === "mute") setToggle(b, data.mute === true || data.muted === true);
    }
  }

  /* Load saved state for every channel on init so the faders/toggles reflect
     what is persisted (not the mock's placeholder values). Reads only; each
     GET is guarded and tolerant — a missing route leaves the resting view
     unchanged (never throws, never blanks a strip). */
  function loadState() {
    var api = window.PF && window.PF.api;
    if (!api || typeof api.get !== "function") return;
    var strips = document.querySelectorAll(".strip[data-ch]");
    for (var i = 0; i < strips.length; i++) {
      (function (strip) {
        var ch = strip.dataset.ch;
        if (!ch) return;
        var isMic = (ch === "mic");
        var path = isMic ? "/api/mic/state" : "/api/mixer/channel";
        var params = isMic ? null : { channel: ch };
        var res;
        try { res = api.get(path, params, { quiet: true }); } catch (e) { return; }
        if (!res || typeof res.then !== "function") return;
        res.then(function (r) {
          if (r && r.ok && r.data) { try { applyChannelState(strip, r.data); } catch (e) {} }
        });
      })(strips[i]);
    }
  }

  function bindFader(f) {
    if (f.__pfBound) return;
    f.__pfBound = true;
    var st = stateFor(f);
    st.channel = channelOf(f);
    st.kind = kindOf(f);
    setFader(f, parseFloat(f.dataset.val) || 0.8);
    if (disabled()) return;

    function valFrom(e) {
      var r = f.getBoundingClientRect();
      return 1 - ((e.clientY - r.top) / r.height);
    }
    var dragging = false;
    f.addEventListener("pointerdown", function (e) {
      dragging = true;
      try { f.setPointerCapture(e.pointerId); } catch (x) {}
      setFader(f, valFrom(e));
      e.preventDefault();
    });
    f.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      setFader(f, valFrom(e));
      enqueue(f, Math.max(0, Math.min(1, parseFloat(f.dataset.val) || 0)));
    });
    f.addEventListener("pointerup", function () {
      if (!dragging) return;
      dragging = false;
      flush(f);
    });
    f.addEventListener("dblclick", function () {
      setFader(f, 1);
      enqueue(f, 1);
      flush(f);
    });
  }

  /* .tbtn semantics by label: STR -> stream toggle, MUTE -> mute toggle. Any
     other label (the master strip's M/S, which have no backend bus — SPEC 6.2
     marks MASTER M+S MISSING) toggles visually but issues no write. */
  function toggleKind(b) {
    var label = b.textContent.trim().toUpperCase();
    if (label.indexOf("MUTE") >= 0) return "mute";
    if (label.indexOf("STR") >= 0) return "stream";
    return null;
  }

  function toggleToast(ch, kind, on) {
    var t = window.PF && window.PF.toasts;
    if (!t || typeof t.info !== "function") return;
    var name = (ch || "channel").toUpperCase();
    var what = (kind === "mute" ? "MUTE" : "STR");
    t[mutedKind(kind, on)](name + " " + what + " " + (on ? "enabled" : "disabled"));
  }
  function mutedKind(kind, on) { return (kind === "mute" && on) ? "err" : "info"; }

  function bindToggle(b) {
    if (b.__pfBound) return;
    b.__pfBound = true;
    var kind = toggleKind(b);
    if (disabled()) return;
    b.addEventListener("click", function () {
      var on = !b.classList.contains("on");
      b.classList.toggle("on", on);
      b.classList.remove("g", "r");
      b.classList.add(kind === "mute" ? "r" : "g");
      if (!kind) return;
      var s = b.closest(".strip");
      var ch = (s && s.dataset && s.dataset.ch) ? s.dataset.ch : null;
      if (!ch) return;
      var isMic = (ch === "mic");
      var path = isMic
        ? (kind === "mute" ? "/api/mic/mute" : "/api/mic/stream")
        : (kind === "mute" ? "/api/mixer/mute" : "/api/mixer/stream");
      /* mic routes take on->muted/enabled only; mixer routes take {channel, on} */
      var params = isMic ? { on: on } : { channel: ch, on: on };
      post(path, params);
      toggleToast(ch, kind, on);
    });
  }

  /* ── meters ──
     The VU feed arrives at ~30fps and every sample used to be written STRAIGHT
     into `height`, so the bar stepped between frames and read as jagged. We now
     ease toward each sample with ASYMMETRIC ballistics (quick attack, slower
     release — what a real meter does) on a self-terminating rAF loop: it runs
     only while a meter is still converging and stops the instant it settles, so
     there is no idle CPU cost. With NO VU feed (the static pixel harness) the
     loop never starts and nothing is painted, leaving the resting render
     exactly as it was. The peak-hold marker and clip LED follow the TRUE sample
     rather than the eased display, so a real transient still registers at full
     height even while the bar is still rising to meet it. */
  var lastVu = null;
  var vuScheduled = false;
  var vuAnim = 0;                 /* rAF id while meters are converging */
  var VU_RISE = 0.5;              /* fraction of the gap closed per frame (up) */
  var VU_FALL = 0.16;             /* ...and per frame (down) — slower = smoother */
  var VU_EPS = 0.1;               /* converge threshold, in percent */

  function num(v) { return (typeof v === "number" && isFinite(v)) ? v : 0; }

  function vuChannels(payload) {
    var d = (payload && payload.data) ? payload.data : payload;
    return (d && d.channels) ? d.channels : {};
  }

  function peakFor(stripCh, kind, payload) {
    var d = (payload && payload.data) ? payload.data : payload;
    if (!d) return 0;
    if (stripCh === "master") return num(d.master);
    if (stripCh === "mic") return num(d.mic);
    var c = vuChannels(payload)[stripCh];
    if (!c) return 0;
    return kind === "str" ? num(c.stream) : num(c.main);
  }

  /* Cached meter DOM nodes (PF-perf-11): built once per render/layout change
     and reused every rAF frame, so `step()` never re-queries the tree. Each
     entry carries the resolved strip channel, meter kind, fill, peak marker
     and clip LED. `fitMeters` (which runs after a re-render or resize)
     invalidates it; `step()` lazily rebuilds if it is ever null. */
  var vuEls = null;

  function buildVuEls() {
    /* `data-vu` lives on the inner fill `.vf` (the element whose height
       animates), NOT on the `.vbar` track — matching the real markup produced
       by demo.js: '<div class="vbar"><div class="vf" data-vu ...>'. */
    var bars = Array.prototype.slice.call(document.querySelectorAll(".strip .vf[data-vu]"));
    var out = [];
    for (var i = 0; i < bars.length; i++) {
      var m = bars[i];
      var strip = m.closest(".strip");
      out.push({
        m: m,
        peak: m.parentNode ? m.parentNode.querySelector(".peak") : null,
        led: m.parentNode ? m.parentNode.querySelector(".clipLed") : null,
        ch: strip ? strip.dataset.ch : null,
        kind: meterKind(m)
      });
    }
    vuEls = out;
    return out;
  }

  function meterKind(m) {
    var col = m.closest(".fcol");
    var lab = col ? col.querySelector(".fcLab") : null;
    var labText = lab ? lab.textContent.trim().toUpperCase() : "";
    return (labText === "STR" || labText === "S") ? "str" : "vol";
  }

  function step() {
    vuAnim = 0;
    /* Rebuild if the cache was never built, is empty, or its sentinel node has
       been detached by a re-render that did not go through fitMeters — so any
       structural change self-heals instead of leaving meters frozen. */
    var bars = (vuEls && vuEls.length > 0 && vuEls[0].m.isConnected !== false)
      ? vuEls : buildVuEls();
    var moving = false;
    for (var i = 0; i < bars.length; i++) {
      var e = bars[i];
      var m = e.m;
      var peak = peakFor(e.ch, e.kind, lastVu);
      var target = Math.max(0, Math.min(100, peak * 100));
      var shown = (typeof m._shown === "number") ? m._shown : 0;
      var gap = target - shown;
      if (Math.abs(gap) <= VU_EPS) {
        shown = target;
      } else {
        shown += gap * (gap > 0 ? VU_RISE : VU_FALL);
        moving = true;
      }
      m._shown = shown;
      m.style.height = shown.toFixed(1) + "%";
      /* peak-hold + clip LED ride the TRUE sample, not the eased display */
      var hold = parseFloat(m.dataset.hold) || 0;
      if (target > hold) hold = target; else hold = Math.max(0, hold - 1.6);
      m.dataset.hold = String(hold);
      if (e.peak) e.peak.style.bottom = hold + "%";
      if (e.led) e.led.classList.toggle("on", target >= 98);
    }
    if (moving) vuAnim = raf(step);
  }

  function schedulePaint() {
    if (vuAnim || vuScheduled) return;   /* a converging loop already reads lastVu */
    vuScheduled = true;
    raf(function () {
      vuScheduled = false;
      step();
    });
  }

  function onVu(payload) {
    lastVu = payload;
    schedulePaint();
  }

  function applyVu(payload) { onVu(payload); }

  function setAllMuted(muted) {
    var btns = document.querySelectorAll(".strip .tbtn");
    for (var i = 0; i < btns.length; i++) {
      var b = btns[i];
      if (!toggleKind(b) || b.textContent.indexOf("MUTE") < 0) continue;
      var s = b.closest(".strip");
      var ch = (s && s.dataset && s.dataset.ch) ? s.dataset.ch : null;
      b.classList.toggle("on", muted);
      b.classList.toggle("r", muted);
      if (ch) {
        if (ch === "mic") post("/api/mic/mute", { on: muted });
        else post("/api/mixer/mute", { channel: ch, on: muted });
      }
    }
    var t = window.PF && window.PF.toasts;
    if (t && typeof t[muted ? "err" : "ok"] === "function") {
      t[muted ? "err" : "ok"](muted ? "All channels muted" : "All channels unmuted");
    }
  }

  /* Prefer PF.view.fitMeters (single implementation, shared with the demo);
     fall back to a faithful copy if the core module is not present. */
  function fitMeters() {
    vuEls = null;   /* DOM may have re-rendered/resized: rebuild meter cache */
    var v = window.PF && window.PF.view;
    if (v && typeof v.fitMeters === "function") { try { return v.fitMeters(); } catch (e) { /* fall through */ } }
    return fallbackFitMeters();
  }

  function fallbackFitMeters() {
    var strips = Array.prototype.slice.call(document.querySelectorAll(".strip"));
    if (!strips.length) return;
    var h = Infinity;
    strips.forEach(function (s) {
      var cs = getComputedStyle(s);
      var rowGap = parseFloat(cs.rowGap) || 6;
      var padY = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);
      var used = 0;
      Array.prototype.slice.call(s.children).forEach(function (ch) {
        if (ch.classList.contains("fwrap")) return;
        used += ch.offsetHeight;
      });
      var gaps = rowGap * Math.max(0, s.children.length - 1);
      var col = s.querySelector(".fcol");
      var colUsed = 0, colKids = 0, colGap = 0;
      if (col) {
        var ccs = getComputedStyle(col);
        colGap = parseFloat(ccs.rowGap) || 3;
        Array.prototype.slice.call(col.children).forEach(function (ch) {
          colKids++;
          if (ch.classList.contains("vbar")) return;
          colUsed += ch.offsetHeight;
        });
      }
      var nonMeter = colUsed + colGap * Math.max(0, colKids - 1);
      var avail = s.clientHeight - padY - used - gaps - nonMeter - 2;
      h = Math.min(h, avail);
    });
    if (!isFinite(h)) return;
    h = Math.max(METER_MIN, Math.min(METER_MAX, h));
    document.documentElement.style.setProperty("--meter-h", h + "px");
  }

  var bound = false;
  var ro = null;

  function init() {
    var i;
    renderStrips();
    var faders = document.querySelectorAll(".strip .fader[data-fader]");
    for (i = 0; i < faders.length; i++) bindFader(faders[i]);
    var toggles = document.querySelectorAll(".strip .tbtn");
    for (i = 0; i < toggles.length; i++) bindToggle(toggles[i]);
    fitMeters();

    /* reflect saved state (backend is truth); reads only, tolerant */
    loadState();

    /* channel display: replace the authored placeholder app names with the LIVE
       routed set. Skipped in a pop-out window (html[data-popout] hides #app, so
       the strips are invisible there and the read would be pure waste). */
    if (!isPopout()) refreshApps();

    if (!bound) {
      bound = true;
      /* NOTE: FITMTERS WIRING LIVES IN core/view.js ONLY. This module used to add
         its OWN `window.resize` listener AND a second ResizeObserver, so every
         resize ran fitMeters 2-3x (measured: 15 resize events -> 45 runs), each
         forcing a synchronous layout — which is what made the UI jitter while the
         window animated. `PF.view.fitMeters()` (called just above) already wires
         a coalesced listener + observer, so doing it again here was pure
         duplicate work. Kept `ro` declared for API stability. */
      /* apps appear/exit -> the backend signposts {"type":"apps"}; repaint the
         per-channel app labels. (Only in a window that can show them.) */
      var ws0 = window.PF && window.PF.ws;
      if (ws0 && typeof ws0.subscribe === "function" && !isPopout()) {
        try { ws0.subscribe(onWsMsg); } catch (e) {}
      }
    }

    /* subscribe to the VU push (push-only; never poll levels) */
    var w = window.PF && window.PF.ws;
    if (w && typeof w.start === "function") { try { w.start(onVu); } catch (e) {} }
  }

  function isPopout() {
    var w = window.PF && window.PF.shell && window.PF.shell.window;
    return !!(w && typeof w.isPopout === "function" && w.isPopout());
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.strips = {
    init: init,
    onVu: onVu,
    applyVu: applyVu,
    setAllMuted: setAllMuted,
    fitMeters: fitMeters,
    refreshApps: refreshApps,
    applyApps: applyApps,
    THROTTLE_MS: THROTTLE_MS
  };
})();