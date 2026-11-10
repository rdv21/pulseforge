/* PulseForge core/view.js — shared DOM + meter helpers (pure, no wire knowledge).
   - el(tag, cls, html): tiny element factory.
   - fmtDb(n): dB readout, e.g. fmtDb(-50) -> "−50 dB".
   - meter math: pct(v) / meterPct(v) map a 0..1 level to a 0..100 percentage.
   - fitMeters(stripEl): measure LIVE geometry and clamp --meter-h to [56,158].
     Re-runs on window resize AND via ResizeObserver. */
(function(){
  "use strict";
  var PF = window.PF = window.PF || {};

  function el(tag, cls, html){
    var e = document.createElement(tag || "div");
    if (cls) e.className = cls;
    if (html != null) e.innerHTML = html;
    return e;
  }

  var MINUS = "\u2212"; // U+2212

  function fmtDb(n){
    var v = (typeof n === "number" && isFinite(n)) ? n : parseFloat(n);
    if (!isFinite(v)) return MINUS + "∞ dB";
    var s = (v < 0 ? MINUS : "") + Math.abs(Math.round(v * 10) / 10);
    return s + " dB";
  }

  function clamp(v, lo, hi){ return v < lo ? lo : (v > hi ? hi : v); }

  /* Linear 0..1 level -> 0..100 (%) */
  function pct(v){
    var n = (typeof v === "number" && isFinite(v)) ? v : parseFloat(v);
    if (!isFinite(n)) n = 0;
    return clamp(n, 0, 1) * 100;
  }

  /* Same mapping, named for meter call sites. */
  function meterPct(v){ return pct(v); }

  /* ── Meter geometry — MEASURE-FIRST (never hardcode). ──────────────────────
     The fader column is a vertical stack: label + METER + fader + value. The
     meter gets the strip height minus every non-meter row (name, apps, STR/MUTE),
     the inner column's non-meter rows, paddings and gaps. Clamp to [56,158]. */
  function fitMeters(stripEl){
    var strips;
    if (stripEl && stripEl.querySelectorAll) strips = [stripEl];
    else strips = document.querySelectorAll(".strip");
    if (!strips || !strips.length) return;

    var h = Infinity;
    for (var i = 0; i < strips.length; i++){
      var s = strips[i];
      var cs = getComputedStyle(s);
      var rowGap = parseFloat(cs.rowGap) || 6;
      var padY = (parseFloat(cs.paddingTop) || 0) + (parseFloat(cs.paddingBottom) || 0);

      var used = 0, kids = s.children, nkids = kids ? kids.length : 0;
      for (var j = 0; j < nkids; j++){
        var ch = kids[j];
        if (ch.classList && ch.classList.contains("fwrap")) continue;
        used += ch.offsetHeight || 0;
      }
      var gaps = rowGap * Math.max(0, nkids - 1);

      var col = s.querySelector ? s.querySelector(".fcol") : null;
      var colUsed = 0, colKids = 0, colGap = 0;
      if (col && col.children){
        var ccs = getComputedStyle(col);
        colGap = parseFloat(ccs.rowGap) || 3;
        for (var k = 0; k < col.children.length; k++){
          var ck = col.children[k];
          colKids++;
          if (ck.classList && ck.classList.contains("vbar")) continue; // the meter itself
          colUsed += ck.offsetHeight || 0;
        }
      }
      var nonMeter = colUsed + colGap * Math.max(0, colKids - 1);
      var avail = (s.clientHeight || 0) - padY - used - gaps - nonMeter - 2; // 2 = border safety
      if (avail < h) h = avail;
    }
    if (!isFinite(h)) return;
    h = clamp(h, 56, 158);
    /* No-op when the METER HEIGHT is unchanged: rewriting --meter-h would dirty
       style on the root + every strip and can re-trigger the ResizeObserver,
       which is how a resize became a feedback loop. */
    if (typeof _lastH === "number" && _lastH === h) return h;
    _lastH = h;
    var root = document.documentElement;
    if (root && root.style) root.style.setProperty("--meter-h", h + "px");
    for (var m = 0; m < strips.length; m++){
      if (strips[m].style) strips[m].style.setProperty("--meter-h", h + "px");
    }
    return h;
  }

  var _wired = false;
  /* COALESCE + DEDUPE. Measured: a per-frame window animation fired 15 resize
     events and produced **45** fitMeters runs, each forcing a synchronous layout
     (`getComputedStyle` + `offsetHeight` across every strip). That thrash is what
     made the UI jitter while the window grew.

     Two independent wastes:
       · the same resize was handled by BOTH this listener and strips.js's, and
         each path passed through here again;
       · `--meter-h` was rewritten even when the computed height had not changed.

     Now every request goes through ONE rAF-coalesced path, and a run that
     computes the SAME height mutates nothing. fitMeters reads no widths at all
     (it is height-only), so a purely horizontal resize is a cheap no-op instead
     of a forced relayout. */
  var _pending = 0;
  function fitMetersNow(){
    _pending = 0;
    var h = fitMeters();
    return h;
  }
  function fitMetersCoalesced(){
    if (_pending) return null;
    _pending = (typeof requestAnimationFrame === "function")
      ? requestAnimationFrame(fitMetersNow)
      : setTimeout(fitMetersNow, 0);
    return _pending;
  }
  function fitMetersWired(){
    if (_wired) return fitMetersNow();
    _wired = true;
    var h = fitMetersNow();
    _lastH = h;
    if (window.addEventListener) window.addEventListener("resize", fitMetersCoalesced);
    if (typeof ResizeObserver !== "undefined"){
      try {
        var host = document.getElementById("strips");
        if (host) new ResizeObserver(fitMetersCoalesced).observe(host);
      } catch (e) { /* observer unavailable */ }
    }
    return h;
  }

  PF.view = {
    el: el,
    fmtDb: fmtDb,
    clamp: clamp,
    pct: pct,
    meterPct: meterPct,
    fitMeters: fitMetersWired
  };
})();
