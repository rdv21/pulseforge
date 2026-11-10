/* PulseForge shell — custom in-page colour picker.
   NET-NEW. A reusable, dependency-free colour picker built entirely with DOM +
   <canvas>.

   WHY CUSTOM (not <input type="color">): the desktop host is a frameless
   QtWebEngine (QQuick) window on Wayland. Any NATIVE browser popup — a native
   <select> menu, the OS colour dialog behind <input type="color"> — is created
   in a SEPARATE OS popup surface that the host destroys within ~1-2 frames, so
   it is invisible and useless. Therefore the picker is drawn IN-PAGE and never
   opens a native dialog, window.prompt, or any out-of-page surface.

   DOM discipline: the tree is built ONCE inside hostEl; it mutates only on a
   gesture or an explicit setter call. No timers, no rAF loops, no network I/O,
   no toasts. A missing 2d context degrades gracefully (never throws).

   Registers:  PF.shell.colorPicker = { mount, hexToRgb, rgbToHsv, hsvToHex, normalize } */
(function () {
  "use strict";

  var DEFAULT = "#9CD4F7";
  var SV_W = 160, SV_H = 120, HUE_W = 160, HUE_H = 14;

  /* ── colour maths (pure, no deps) ─────────────────────────────────────── */
  function clamp01(x) { return x < 0 ? 0 : (x > 1 ? 1 : x); }

  /* Accept "#RGB"/"#RRGGBB" case-insensitively (also without '#') and return
     "#RRGGBB" uppercase, or "" when not parseable. */
  function normalize(hex) {
    var s = String(hex == null ? "" : hex).trim().replace(/^#/, "").toUpperCase();
    if (/^[0-9A-F]{3}$/.test(s)) {
      s = s.charAt(0) + s.charAt(0) + s.charAt(1) + s.charAt(1) + s.charAt(2) + s.charAt(2);
    }
    if (!/^[0-9A-F]{6}$/.test(s)) return "";
    return "#" + s;
  }

  function hexToRgb(hex) {
    var h = normalize(hex) || DEFAULT;
    return {
      r: parseInt(h.slice(1, 3), 16),
      g: parseInt(h.slice(3, 5), 16),
      b: parseInt(h.slice(5, 7), 16)
    };
  }

  function rgbToHsv(r, g, b) {
    r = (r || 0) / 255; g = (g || 0) / 255; b = (b || 0) / 255;
    var max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
    var h = 0;
    if (d > 0) {
      if (max === r) h = ((g - b) / d) % 6;
      else if (max === g) h = (b - r) / d + 2;
      else h = (r - g) / d + 4;
      h *= 60;
      if (h < 0) h += 360;
    }
    return { h: h, s: max === 0 ? 0 : d / max, v: max };
  }

  function hsvToHex(h, s, v) {
    h = ((h % 360) + 360) % 360; s = clamp01(s); v = clamp01(v);
    var c = v * s, hp = h / 60, x = c * (1 - Math.abs((hp % 2) - 1)), m = v - c;
    var rgb;
    if (hp < 1) rgb = [c, x, 0];
    else if (hp < 2) rgb = [x, c, 0];
    else if (hp < 3) rgb = [0, c, x];
    else if (hp < 4) rgb = [0, x, c];
    else if (hp < 5) rgb = [x, 0, c];
    else rgb = [c, 0, x];
    function b2(n) { var t = Math.round((n + m) * 255); return (t < 16 ? "0" : "") + t.toString(16); }
    return ("#" + b2(rgb[0]) + b2(rgb[1]) + b2(rgb[2])).toUpperCase();
  }

  /* ── helpers ──────────────────────────────────────────────────────────── */
  function css(el, prop, val) { if (el && el.style) { try { el.style[prop] = val; } catch (e) { /* ignore */ } } }
  function mk(tag, cls) {
    var el = document.createElement(tag);
    if (cls) el.setAttribute("class", cls);
    return el;
  }
  function hasCtx(cv) {
    if (!cv || typeof cv.getContext !== "function") return null;
    try { return cv.getContext("2d") || null; } catch (e) { return null; }
  }

  /* ── mount ────────────────────────────────────────────────────────────── */
  function mount(hostEl, opts) {
    if (!hostEl || typeof hostEl.appendChild !== "function") return null;
    opts = opts || {};

    var value = normalize(opts.value) || DEFAULT;
    var rgb0 = hexToRgb(value), hsv = rgbToHsv(rgb0.r, rgb0.g, rgb0.b);
    var h = hsv.h, s = hsv.s, v = hsv.v;
    var drag = "";
    var destroyed = false;

    /* build once */
    var root = mk("div", "pfcp");
    var cap = mk("div", "pfcp-cap");
    var sv = mk("canvas", "pfcp-sv");
    var hue = mk("canvas", "pfcp-hue");
    var row = mk("div", "pfcp-row");
    var prev = mk("div", "pfcp-prev");
    var hex = mk("input", "pfcp-hex");
    var use = mk("button", "pfcp-use");

    sv.width = SV_W; sv.height = SV_H;
    hue.width = HUE_W; hue.height = HUE_H;
    cap.textContent = opts.title || "Custom accent";
    sv.setAttribute("aria-label", (opts.a11yLabel || "Custom colour") + " saturation and value");
    hue.setAttribute("aria-label", (opts.a11yLabel || "Custom colour") + " hue");
    hex.type = "text";
    hex.setAttribute("maxlength", "7");
    hex.setAttribute("aria-label", opts.a11yLabel || "Custom colour");
    use.type = "button";
    use.textContent = "Use";
    use.setAttribute("aria-label", "Use this colour");

    /* Layout is CSS-owned (see css/app.css `.pfcp*`) so the picker matches the
       app's design language and animates like a dropdown. Only the live preview
       colour is set inline (paint()). */
    row.appendChild(prev);
    row.appendChild(hex);
    row.appendChild(use);
    root.appendChild(cap);
    root.appendChild(sv);
    root.appendChild(hue);
    root.appendChild(row);
    hostEl.appendChild(root);

    var svCtx = hasCtx(sv), hueCtx = hasCtx(hue);

    function hexValue() { return hsvToHex(h, s, v); }

    function paintSv() {
      if (!svCtx) return;
      try {
        var g = svCtx.createLinearGradient(0, 0, SV_W, 0);
        g.addColorStop(0, "#FFFFFF");
        g.addColorStop(1, hsvToHex(h, 1, 1));
        svCtx.fillStyle = g;
        svCtx.fillRect(0, 0, SV_W, SV_H);
        var g2 = svCtx.createLinearGradient(0, 0, 0, SV_H);
        g2.addColorStop(0, "rgba(0,0,0,0)");
        g2.addColorStop(1, "#000000");
        svCtx.fillStyle = g2;
        svCtx.fillRect(0, 0, SV_W, SV_H);
        svCtx.beginPath();
        svCtx.arc(s * SV_W, (1 - v) * SV_H, 4, 0, Math.PI * 2);
        svCtx.stroke();
      } catch (e) { /* degrade gracefully */ }
    }

    function paintHue() {
      if (!hueCtx) return;
      try {
        var g = hueCtx.createLinearGradient(0, 0, HUE_W, 0);
        for (var i = 0; i <= 6; i++) g.addColorStop(i / 6, hsvToHex(i * 60, 1, 1));
        hueCtx.fillStyle = g;
        hueCtx.fillRect(0, 0, HUE_W, HUE_H);
        hueCtx.beginPath();
        hueCtx.arc((h / 360) * HUE_W, HUE_H / 2, 5, 0, Math.PI * 2);
        hueCtx.stroke();
      } catch (e) { /* degrade gracefully */ }
    }

    function paint() {
      paintSv(); paintHue();
      css(prev, "background", hexValue());
      if (hex.value !== hexValue()) hex.value = hexValue();
    }

    function rectOf(el) {
      if (el && typeof el.getBoundingClientRect === "function") {
        try {
          var r = el.getBoundingClientRect();
          if (r && r.width) return r;
        } catch (e) { /* ignore */ }
      }
      return { left: 0, top: 0, width: el === hue ? HUE_W : SV_W, height: el === hue ? HUE_H : SV_H };
    }

    function fireInput() { if (typeof opts.onInput === "function") { try { opts.onInput(hexValue()); } catch (e) { /* ignore */ } } }
    function fireCommit() { if (typeof opts.onCommit === "function") { try { opts.onCommit(hexValue()); } catch (e) { /* ignore */ } } }

    function fromSv(ev) {
      var r = rectOf(sv);
      s = clamp01((ev.clientX - r.left) / (r.width || SV_W));
      v = clamp01(1 - (ev.clientY - r.top) / (r.height || SV_H));
    }
    function fromHue(ev) {
      var r = rectOf(hue);
      h = clamp01((ev.clientX - r.left) / (r.width || HUE_W)) * 360;
    }

    function down(axis) {
      return function (ev) {
        if (destroyed) return;
        drag = axis;
        try { if (ev.pointerId != null && typeof ev.target.setPointerCapture === "function") ev.target.setPointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
        if (axis === "sv") fromSv(ev); else fromHue(ev);
        paint(); fireInput();
        if (ev.preventDefault) ev.preventDefault();
      };
    }
    function move(ev) {
      if (destroyed || !drag) return;
      if (drag === "sv") fromSv(ev); else fromHue(ev);
      paint(); fireInput();
    }
    function up() { drag = ""; }
    function onHexKey(ev) {
      if (destroyed) return;
      var k = ev.key;
      if (k === "Escape") return;                       /* the host closes it */
      if (k === "Enter") {
        applyHex(hex.value);
        fireCommit();
        if (ev.preventDefault) ev.preventDefault();
      }
    }
    function onHexChange() {
      if (destroyed) return;
      applyHex(hex.value);
      fireInput();
    }
    function onUse() { if (!destroyed) fireCommit(); }

    function applyHex(text) {
      var n = normalize(text);
      if (!n) return false;
      var c = hexToRgb(n), q = rgbToHsv(c.r, c.g, c.b);
      h = q.h; s = q.s; v = q.v;
      paint();
      return true;
    }

    /* listeners: reachable for removal on destroy */
    var onDownSv = down("sv"), onDownHue = down("hue");
    sv.addEventListener("pointerdown", onDownSv);
    hue.addEventListener("pointerdown", onDownHue);
    sv.addEventListener("pointermove", move);
    hue.addEventListener("pointermove", move);
    sv.addEventListener("pointerup", up);
    hue.addEventListener("pointerup", up);
    sv.addEventListener("pointercancel", up);
    hue.addEventListener("pointercancel", up);
    hex.addEventListener("change", onHexChange);
    hex.addEventListener("keydown", onHexKey);
    use.addEventListener("click", onUse);

    hex.value = hexValue();
    paint();

    return {
      setValue: function (v2) {
        if (destroyed) return;
        if (!applyHex(v2)) return;
        hex.value = hexValue();
      },
      getValue: function () { return hexValue(); },
      destroy: function () {
        if (destroyed) return;
        destroyed = true;
        drag = "";
        sv.removeEventListener("pointerdown", onDownSv);
        hue.removeEventListener("pointerdown", onDownHue);
        sv.removeEventListener("pointermove", move);
        hue.removeEventListener("pointermove", move);
        sv.removeEventListener("pointerup", up);
        hue.removeEventListener("pointerup", up);
        sv.removeEventListener("pointercancel", up);
        hue.removeEventListener("pointercancel", up);
        hex.removeEventListener("change", onHexChange);
        hex.removeEventListener("keydown", onHexKey);
        use.removeEventListener("click", onUse);
        if (root.parentNode && typeof root.parentNode.removeChild === "function") root.parentNode.removeChild(root);
        svCtx = null; hueCtx = null;
      }
    };
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.colorPicker = {
    mount: mount,
    normalize: normalize,
    hexToRgb: hexToRgb,
    rgbToHsv: rgbToHsv,
    hsvToHex: hsvToHex
  };
})();
