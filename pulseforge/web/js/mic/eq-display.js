/* PulseForge mic/eq-display.js — the 10-band parametric EQ display.

   A faithful web port of the GOOD old QML widget
   (pulseforge/qml/components/ParametricEQ.qml). Owner: feature A.
   Contract: pf-redesign/MIC-REDESIGN-CONTRACT.md.

   Fidelity carried over from the QML original:
     · warped log-frequency axis (freqWarp 0.7 → F0 sits centre-left, 4 kHz
       lands ~85% across) with a subtle grid (60…12k, −12…+12 dB)
     · VOCAL ZONE annotations SUB / F0 / BODY / BITE / BRIL / AIR
     · the response curve is the SUM OF BELL FILTERS (bellResponse), sampled
       log-uniformly — not a polyline through the 8 handles
     · 10 draggable points (drag = gain, wheel = Q, double-click = reset);
       clicking a point SELECTS it so the editor's per-band TYPE control
       (`setBandType`) knows which band it edits
     · a LIVE mic spectrum drawn behind the curve, exponentially smoothed
       (smoothFactor 0.7) and tinted brighter when the energy is concentrated
       in the vocal range (85 Hz – 4 kHz, >60 % of total power)

   DOM discipline: the tree is built ONCE inside the host; everything else is
   mutated only on a gesture or an explicit setter call. No timers, no rAF, and
   no writes while the display is at rest — the pixel gate compares resting
   renders. The spectrum animates with requestAnimationFrame ONLY while it is
   enabled AND still settling; it stops on its own the moment it converges.

   The band set carries a per-band FILTER TYPE (CAMPAIGN D-6): `setBands`
   preserves `b.type` and `inst.setBandType(idx,type)` updates it without a
   commit (the editor posts it). Ignored visually (the curve is still the sum of
   bell responses of the gains); carried so the commit path is faithful.

   Registers: PF.mic.eqDisplay = { mount, ZONES, EQ_FREQS, FILTER_TYPES,
                                  DEFAULT_TYPE, GRID_FREQS, WARP } */
(function () {
  "use strict";

  var SVGNS = "http://www.w3.org/2000/svg";
  var VERSION = "A4";

  /* The full RBJ filter-type set the DSP accepts (CAMPAIGN D-6 / §11.1). Order
     matches the reference enum intent; the first is the default. */
  var FILTER_TYPES = [
    "PeakingEQ", "LowShelf", "HighShelf", "LowPass",
    "HighPass", "BandPass", "Notch", "AllPass"
  ];
  var DEFAULT_TYPE = "PeakingEQ";

  function el(tag, attrs) {
    var n = document.createElementNS(SVGNS, tag);
    if (attrs) for (var k in attrs) {
      if (Object.prototype.hasOwnProperty.call(attrs, k)) n.setAttribute(k, attrs[k]);
    }
    return n;
  }
  function num(v, d) { var f = parseFloat(v); return (isFinite(f) ? f : d); }
  function clamp(v, a, b) { return v < a ? a : (v > b ? b : v); }

  /* Vocal zones + descriptions, verbatim from the QML (producerhive chart). */
  var ZONES = [
    { low: 20, high: 80, label: "SUB", desc: "roll off" },
    { low: 100, high: 300, label: "F0", desc: "fundamental" },
    { low: 350, high: 600, label: "BODY", desc: "warmth" },
    { low: 1000, high: 4000, label: "BITE", desc: "presence" },
    { low: 5000, high: 8000, label: "BRIL", desc: "sibilance" },
    { low: 8000, high: 12000, label: "AIR", desc: "breathiness" }
  ];

  /* QML grid marks (vertical: Hz, horizontal: dB). UI-FIX-1(b): the axis runs
     60 Hz..16 kHz (AXIS_FMIN/AXIS_FMAX), so the freq grid spans that range too
     (the old set stopped at 12 kHz, leaving the right fifth unmarked). */
  var GRID_FREQS = [60, 100, 200, 500, 1000, 2000, 4000, 8000, 16000];
  var GRID_DB = [-12, -6, 0, 6, 12];

  /* Backend band set (GET /api/mic/eq/bands) — the resting shape before a read.
     10 bands (Sonar defaults, dsp-params §4): a 10-node editor even before the
     first read so the display is complete at rest. */
  var EQ_FREQS = [60, 100, 200, 500, 1000, 1500, 3000, 6000, 10000, 16000];

  /* Axis (UI-fixes): the W4 port mounted 20..20000 Hz, which pushed the empty
     SUB band (20-80 Hz) out to a THIRD of the plot width (32.5%) and left the
     useful vocal range off-centre. Restore a vocal-centred axis: 60 Hz..16 kHz
     with WARP 0.75 puts SUB at ~11% (a thin roll-off at the far left), centres
     the 100 Hz..8 kHz body of the voice, and still covers every editor band
     centre (60 Hz..16 kHz) exactly at x=0 / x=W. See UI-FIX-1. */
  var WARP = 0.75;         /* QML freqWarp family: <1 expands lows/mids, squeezes highs */
  var AXIS_FMIN = 60;      /* plot x-axis low edge  (Hz) */
  var AXIS_FMAX = 16000;   /* plot x-axis high edge (Hz) */
  var CURVE_N = 224;       /* curve samples (QML used 256) */
  var SMOOTH = 0.7;        /* QML smoothFactor: higher = slower fade */
  var EPS = 0.002;         /* spectrum converges → the rAF loop stops */
  var VOICE_LO = 85;       /* QML vocalFundamentalLow  */
  var VOICE_HI = 4000;     /* QML vocalIntelligibilityHigh */
  var VOICE_ENERGY_MIN = 0.05;
  var VOICE_SHARE = 0.6;

  function defaultBands() {
    var out = [];
    for (var i = 0; i < EQ_FREQS.length; i++) out.push({ freq: EQ_FREQS[i], gain: 0, q: 1, type: DEFAULT_TYPE });
    return out;
  }
  function fmtFreq(f) { return f >= 1000 ? (f / 1000) + "k" : String(Math.round(f)); }

  /* ── QML bell filter: gain * exp(-(log2(f/center)^2) / (q/2)^2) ─────────── */
  function bellResponse(f, center, gain, q) {
    if (gain === 0 || !(center > 0)) return 0;
    var logRatio = Math.log(f / center) / Math.LN2;
    var width = q / 2.0;
    return gain * Math.exp(-(logRatio * logRatio) / (width * width));
  }

  function mount(host, opts) {
    if (!host) return null;
    opts = opts || {};

    var W = 400, H = 150;                       /* taller curve area; CSS `.micEq .eq`
                                                   sets aspect-ratio 400/150 so the SVG scales
                                                   UNIFORMLY (circles stay round, text undistorted) */
    var minDb = (opts.minDb == null) ? -12 : num(opts.minDb, -12);
    var maxDb = (opts.maxDb == null) ? 12 : num(opts.maxDb, 12);
    if (!(maxDb > minDb)) { minDb = -12; maxDb = 12; }
    var fMin = num(opts.freqMin, AXIS_FMIN), fMax = num(opts.freqMax, AXIS_FMAX);
    if (!(fMax > fMin)) { fMin = AXIS_FMIN; fMax = AXIS_FMAX; }
    var LF0 = Math.log(fMin), LF1 = Math.log(fMax);

    /* UI-FIX-1(a): the plot area FILLS its container vertically — no dead 10 px
       top/bottom margin. 0 dB stays centred (H/2); +maxDb maps to y=0 and
       −maxDb to y=H, so the drawn grid/curve band is the whole box (was
       10..H−10 = 86.7% of the height). The spectrum keeps a small top pad so a
       full-level trace never collides with the +maxDb gridline. */
    var MID = H / 2;                            /* 0 dB (QML dbToY) */
    var TOP = 0;                                /* +maxDb  (plot fills the container) */
    var BOT = H;                                /* −maxDb */
    var SPEC_TOP = 6, SPEC_BOT = H;             /* spec pads: small top, flush bottom */

    var raf = (typeof requestAnimationFrame === "function") ? requestAnimationFrame
      : ((typeof window !== "undefined" && typeof window.requestAnimationFrame === "function")
        ? function (cb) { return window.requestAnimationFrame(cb); } : null);
    var caf = (typeof cancelAnimationFrame === "function") ? cancelAnimationFrame
      : ((typeof window !== "undefined" && typeof window.cancelAnimationFrame === "function")
        ? function (id) { return window.cancelAnimationFrame(id); } : null);

    var inst = { id: opts.id || "eq", W: W, H: H, version: VERSION };
    var bands = [], points = [], commitFn = null, selectFn = null, selected = -1;
    var specOn = true, specFreq = [], specTarget = [], specShown = [];
    var rafId = 0, voice = false, unsub = null, destroyed = false;

    /* ── transforms (QML freqToX / xToFreq / dbToY / yToDb / specToY) ────── */
    function xOf(f) {
      var lin = (Math.log(clamp(f, fMin, fMax)) - LF0) / (LF1 - LF0);
      lin = clamp(lin, 0, 1);
      return Math.pow(lin, WARP) * W;
    }
    function freqOfX(x) {
      var lin = Math.pow(clamp(x / W, 0, 1), 1 / WARP);
      return Math.exp(LF0 + lin * (LF1 - LF0));
    }
    function yOf(db) {
      var t = (clamp(db, minDb, maxDb) - minDb) / (maxDb - minDb);
      return BOT - t * (BOT - TOP);
    }
    function dbOfY(y) {
      var t = (BOT - clamp(y, TOP, BOT)) / (BOT - TOP);
      return Math.round((minDb + t * (maxDb - minDb)) * 10) / 10;
    }
    function specY(level) { return SPEC_BOT - clamp(level, 0, 1) * (SPEC_BOT - SPEC_TOP); }

    /* ── build (ONCE) ────────────────────────────────────────────────────── */
    host.innerHTML = "";
    var svg = el("svg", {
      class: "eq", viewBox: "0 0 " + W + " " + H, preserveAspectRatio: "none",
      "aria-label": opts.a11yLabel || "8-band parametric EQ", role: "img"
    });
    var gZones = el("g", { class: "eqz" });
    var gGrid = el("g", { class: "eqgrid" });
    var specPath = el("polygon", { class: "eqspec", points: "" });
    var curve = el("polyline", { class: "eqline", points: "" });
    var gPts = el("g", { class: "eqpts" });
    svg.appendChild(gZones);
    svg.appendChild(gGrid);
    svg.appendChild(specPath);
    svg.appendChild(curve);
    svg.appendChild(gPts);
    host.appendChild(svg);

    /* vocal zones: subtle band + a label centred on the zone (QML onPaint) */
    for (var zi = 0; zi < ZONES.length; zi++) {
      var z = ZONES[zi];
      var zx1 = xOf(z.low), zx2 = xOf(z.high);
      gZones.appendChild(el("rect", {
        class: "eqzone" + (z.label === "BODY" ? " hot" : ""),
        x: zx1.toFixed(2), y: 0, width: Math.max(1, zx2 - zx1).toFixed(2), height: H
      }));
      var zt = el("text", { class: "eqzlab", x: ((zx1 + zx2) / 2).toFixed(2), y: 8, "text-anchor": "middle" });
      zt.textContent = z.label;
      gZones.appendChild(zt);
    }

    /* grid: horizontal dB marks (0 dB heavier) + vertical freq marks */
    for (var gi = 0; gi < GRID_DB.length; gi++) {
      var gy = yOf(GRID_DB[gi]);
      gGrid.appendChild(el("line", {
        class: "eqg" + (GRID_DB[gi] === 0 ? " zero" : ""),
        x1: 0, y1: gy.toFixed(2), x2: W, y2: gy.toFixed(2)
      }));
    }
    for (var fi = 0; fi < GRID_FREQS.length; fi++) {
      var fx = xOf(GRID_FREQS[fi]);
      gGrid.appendChild(el("line", { class: "eqg", x1: fx.toFixed(2), y1: 0, x2: fx.toFixed(2), y2: H }));
      /* axis labels reuse `.eqzlab` so they are styled without a new CSS class;
         `.eqax` is the opt-in hook if the foundation wants to split them. */
      var ft = el("text", { class: "eqzlab eqax", x: fx.toFixed(2), y: H - 2, "text-anchor": "middle" });
      ft.textContent = fmtFreq(GRID_FREQS[fi]);
      gGrid.appendChild(ft);
    }

    /* ── paint ───────────────────────────────────────────────────────────── */
    function eqResponse(f) {
      var total = 0;
      for (var i = 0; i < bands.length; i++) {
        total += bellResponse(f, bands[i].freq, bands[i].gain, bands[i].q);
      }
      return total;
    }
    function curvePoints() {
      var p = [];
      for (var i = 0; i < CURVE_N; i++) {
        var t = i / (CURVE_N - 1);
        var f = fMin * Math.pow(fMax / fMin, t);
        p.push(xOf(f).toFixed(2) + "," + yOf(eqResponse(f)).toFixed(2));
      }
      return p.join(" ");
    }
    function redraw() {
      curve.setAttribute("points", curvePoints());
      for (var i = 0; i < points.length; i++) {
        points[i].setAttribute("cx", xOf(bands[i].freq).toFixed(2));
        points[i].setAttribute("cy", yOf(bands[i].gain).toFixed(2));
      }
    }
    function drawSpectrum() {
      if (!specOn || specFreq.length < 2) {
        if (specPath.getAttribute("points")) specPath.setAttribute("points", "");
        return false;
      }
      var pts = ["0," + SPEC_BOT];
      for (var i = 0; i < specFreq.length; i++) {
        pts.push(xOf(specFreq[i]).toFixed(2) + "," + specY(specShown[i]).toFixed(2));
      }
      pts.push(W + "," + SPEC_BOT);
      specPath.setAttribute("points", pts.join(" "));
      var want = "eqspec" + (voice ? " voice" : "");
      if (specPath.getAttribute("class") !== want) {
        /* PF-visual-5: colour lives only in the .eqspec / .eqspec.voice rules
           (app.css), which derive from var(--green). No inline style bridge. */
        specPath.setAttribute("class", want);
      }
      return true;
    }

    /* voice detection: is the energy concentrated in 85 Hz–4 kHz? (QML) */
    function detectVoice(levels) {
      if (levels.length < 2) { voice = false; return; }
      var vocal = 0, total = 0;
      for (var i = 0; i < levels.length; i++) {
        var e = levels[i] * levels[i];
        total += e;
        if (specFreq[i] >= VOICE_LO && specFreq[i] <= VOICE_HI) vocal += e;
      }
      voice = (total > VOICE_ENERGY_MIN) && (vocal / total > VOICE_SHARE);
    }

    /* ── spectrum animation: only while enabled AND still settling ───────── */
    function schedule() {
      if (rafId || destroyed || !raf || !specOn) return;
      rafId = raf(frame);
    }
    function frame() {
      rafId = 0;
      var settling = false;
      for (var i = 0; i < specShown.length; i++) {
        var t = specTarget[i] || 0;
        var d = (t - specShown[i]) * (1 - SMOOTH);
        if (Math.abs(d) > EPS) { specShown[i] += d; settling = true; }
        else if (specShown[i] !== t) { specShown[i] = t; settling = true; }
      }
      drawSpectrum();
      if (settling) schedule();
    }

    /* ── setters ─────────────────────────────────────────────────────────── */
    function applyPointSel() {
      for (var i = 0; i < points.length; i++) points[i].classList.toggle("sel", i === selected);
    }
    function syncPoints() {
      if (points.length !== bands.length) {
        while (gPts.firstChild) gPts.removeChild(gPts.firstChild);
        points = [];
        for (var i = 0; i < bands.length; i++) {
          var c = el("circle", { class: "eqpt", r: 5.5, cx: 0, cy: 0 });
          c.setAttribute("data-idx", String(i));
          wirePoint(c, i);
          gPts.appendChild(c);
          points.push(c);
        }
      }
    }
    function normType(t) {
      var s = String(t == null ? "" : t);
      return (FILTER_TYPES.indexOf(s) >= 0) ? s : DEFAULT_TYPE;
    }
    inst.setBands = function (list) {
      var src = list || [];
      bands = [];
      for (var i = 0; i < src.length; i++) {
        var b = src[i] || {};
        bands.push({
          freq: num(b.freq, EQ_FREQS[i] || 1000),
          gain: num(b.gain, 0),
          q: num(b.q, 1),
          type: normType(b.type)
        });
      }
      syncPoints();
      redraw();
      return inst;
    };
    inst.bands = function () {
      var out = [];
      for (var i = 0; i < bands.length; i++) {
        out.push({ freq: bands[i].freq, gain: bands[i].gain, q: bands[i].q, type: bands[i].type });
      }
      return out;
    };
    /* one band, no commit — for a caller that already posted the change itself */
    inst.setBand = function (idx, freq, gain, q, type) {
      if (idx < 0 || idx >= bands.length) return inst;
      var b = bands[idx];
      if (freq != null && isFinite(parseFloat(freq))) b.freq = parseFloat(freq);
      if (gain != null && isFinite(parseFloat(gain))) b.gain = parseFloat(gain);
      if (q != null && isFinite(parseFloat(q))) b.q = parseFloat(q);
      if (type != null) b.type = normType(type);
      redraw();
      return inst;
    };
    /* Per-band FILTER TYPE (D-6). No commit: the editor owns the POST so the
       type never posts twice (the display already commits gains on gesture). */
    inst.setBandType = function (idx, type) {
      if (idx < 0 || idx >= bands.length) return inst;
      bands[idx].type = normType(type);
      return inst;
    };
    inst.bandType = function (idx) {
      return (idx >= 0 && idx < bands.length) ? bands[idx].type : DEFAULT_TYPE;
    };
    /* The band the user last touched (drag/wheel/dbl-click/click). Defaults to
       band 0 so the editor's TYPE control always has a target. */
    inst.selected = function () { return selected; };
    inst.select = function (idx) {
      if (idx == null || idx < 0 || idx >= bands.length) return inst;
      selected = idx;
      applyPointSel();
      if (selectFn) { try { selectFn(idx); } catch (e) {} }
      return inst;
    };
    inst.onSelect = function (fn) { selectFn = fn; return inst; };
    /* 0..1 normalized, 0 = TOP = +maxDb (the window.__eqA/__eqB contract) */
    inst.setLevels = function (levels) {
      if (!levels || !levels.length) return inst;
      for (var i = 0; i < bands.length && i < levels.length; i++) {
        if (levels[i] == null) continue;
        bands[i].gain = Math.round((maxDb - clamp(num(levels[i], 0), 0, 1) * (maxDb - minDb)) * 10) / 10;
      }
      redraw();
      return inst;
    };
    inst.setSpectrum = function (list) {
      var l = (list && list.length) ? list : [];
      var lv = [], fr = [];
      for (var i = 0; i < l.length; i++) {
        var p = l[i] || {};
        fr.push(num(p.freq, 0));
        lv.push(clamp(num(p.level, 0), 0, 1));
      }
      /* frequencies FIRST: voice detection reads the CURRENT frame's bins */
      specFreq = fr;
      detectVoice(lv);
      if (lv.length !== specShown.length) {
        specTarget = lv; specShown = lv.slice();                  /* QML: snap on change */
        drawSpectrum();
        return inst;
      }
      specTarget = lv;
      /* only animate when the frame actually differs (QML repainted blindly; a
         no-op frame here would wake rAF for nothing and break resting pixels) */
      var differs = false;
      for (var k = 0; k < lv.length; k++) {
        if (Math.abs(lv[k] - specShown[k]) > EPS) { differs = true; break; }
      }
      if (!differs) { drawSpectrum(); return inst; }
      schedule();
      return inst;
    };
    inst.setSpectrumEnabled = function (on) {
      specOn = !!on;
      if (!specOn) {
        if (rafId && caf) { try { caf(rafId); } catch (e) {} }
        rafId = 0;
        specFreq = []; specTarget = []; specShown = []; voice = false;
        drawSpectrum();
      }
      return inst;
    };
    inst.spectrumEnabled = function () { return specOn; };
    inst.voiceActive = function () { return voice; };
    inst.onCommit = function (fn) { commitFn = fn; return inst; };
    inst.xOf = xOf;
    inst.freqOfX = freqOfX;
    inst.yOf = yOf;
    inst.dbOfY = dbOfY;
    inst.destroy = function () {
      destroyed = true;
      if (rafId && caf) { try { caf(rafId); } catch (e) {} }
      rafId = 0;
      if (unsub) { try { unsub(); } catch (e) {} unsub = null; }
      host.innerHTML = "";
      points = [];
      bands = [];
      selected = -1;
    };

    /* ── gestures: drag = gain · wheel = Q · double-click = reset ────────── */
    function svgY(evt) {
      var y = num(evt && evt.clientY, 0);
      var r = svg.getBoundingClientRect ? svg.getBoundingClientRect() : null;
      if (r && r.height) y = ((y - num(r.top, 0)) / r.height) * H;
      return y;
    }
    function wirePoint(c, i) {
      var dragging = false;
      c.addEventListener("pointerdown", function (e) {
        dragging = true;
        c.classList.add("on");
        /* a touch/click on a node SELECTS it (the TYPE control edits `selected`) */
        selected = i;
        applyPointSel();
        if (selectFn) { try { selectFn(i); } catch (x) {} }
        if (e && e.preventDefault) e.preventDefault();
        if (c.setPointerCapture && e && e.pointerId != null) {
          try { c.setPointerCapture(e.pointerId); } catch (x) {}
        }
      });
      c.addEventListener("pointermove", function (e) {
        if (!dragging || !bands[i]) return;
        bands[i].gain = dbOfY(svgY(e));
        redraw();
      });
      function end() {
        if (!dragging) return;
        dragging = false;
        c.classList.remove("on");
        if (commitFn && bands[i]) commitFn(i, bands[i].freq, bands[i].gain, bands[i].q || 1);
      }
      c.addEventListener("pointerup", end);
      c.addEventListener("pointercancel", end);
      c.addEventListener("dblclick", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        if (!bands[i]) return;
        bands[i].gain = 0;
        redraw();
        if (commitFn) commitFn(i, bands[i].freq, 0, bands[i].q || 1);
      });
      c.addEventListener("wheel", function (e) {
        if (e && e.preventDefault) e.preventDefault();
        if (!bands[i]) return;
        selected = i;
        applyPointSel();
        if (selectFn) { try { selectFn(i); } catch (x) {} }
        var q = (bands[i].q || 1) + ((e && e.deltaY < 0) ? 0.2 : -0.2);   /* QML step */
        bands[i].q = clamp(Math.round(q * 10) / 10, 0.3, 6.0);
        if (commitFn) commitFn(i, bands[i].freq, bands[i].gain, bands[i].q);
      }, { passive: false });
    }

    /* ── consume PF.mic.spectrum (feature D). Absent ⇒ silent idle. ──────── */
    function onSpec(list) { if (!destroyed && specOn) inst.setSpectrum(list); }
    try {
      var mic = window.PF && window.PF.mic;
      var sp = mic && mic.spectrum;
      if (sp && typeof sp.subscribe === "function") {
        if (typeof sp.unsubscribe === "function") unsub = function () { sp.unsubscribe(onSpec); };
        sp.subscribe(onSpec);
        if (typeof sp.start === "function") { try { sp.start(); } catch (e) {} }
        if (typeof sp.latest === "function") {
          var cur = null;
          try { cur = sp.latest(); } catch (e) { cur = null; }
          if (cur && cur.length) inst.setSpectrum(cur);
        }
      }
    } catch (e) { unsub = null; }

    inst.setBands(opts.initialBands || defaultBands());
    return inst;
  }

  window.PF = window.PF || {};
  window.PF.mic = window.PF.mic || {};
  window.PF.mic.eqDisplay = {
    version: VERSION,
    mount: mount,
    ZONES: ZONES,
    EQ_FREQS: EQ_FREQS,
    FILTER_TYPES: FILTER_TYPES,
    DEFAULT_TYPE: DEFAULT_TYPE,
    GRID_FREQS: GRID_FREQS,
    WARP: WARP,
    AXIS_FMIN: AXIS_FMIN,
    AXIS_FMAX: AXIS_FMAX
  };
})();
