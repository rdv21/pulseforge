/* PulseForge shell — theme + accent + finish (P2-SHELL).
   Owns the appearance controls, which now live in the Settings WING pane
   (SPEC 4.6; relocated from the retired #tmenu popover): accent swatches
   (.sw2[data-ac]) · finish segment (#segFinish[data-f]) · theme segment
   (#segTheme[data-t]) · wing-width slider (#wingRange). Each sets
   html[data-accent|data-finish|data-theme] and persists via PF.store
   (localStorage["pf-ui"] {accent,finish,theme,wing}).
   The old popover openers (#btnTheme, #bmTheme) and its outside-click dismiss
   are gone with the popover: the wing's own rail tab opens the pane, so there
   is nothing left to toggle.

   Registers:  PF.shell.theme = { init, setAccent, setFinish, setTheme, setWing } */
(function () {
  "use strict";

  var ACCENTS = ["cyan", "blue", "indigo", "violet", "magenta", "rose", "amber", "emerald", "lime", "custom"];
  var SKIN_ATTR = { accent: "accent", finish: "finish", theme: "theme" };
  /* Hex shown on each preset swatch. Duplicated from css/tokens.css so the
     swatch's resting background can be painted from JS without a data-* read.
     `custom` is filled by the user's own pick (a stored hex). */
  var ACCENT_HEX = {
    cyan: "#9CD4F7", blue: "#8FB6F5", indigo: "#A99BF7", violet: "#C0A2F7",
    magenta: "#E79BF7", rose: "#F79BC8", amber: "#E3B261", emerald: "#7FE3B0",
    lime: "#B6E36F"
  };
  var WING_MIN = 260;
  var WING_MAX = 420;

  var html = function () { return document.documentElement; };

  function storeSet(patch) {
    var st = window.PF && window.PF.store;
    if (st && typeof st.set === "function") {
      try { st.set(patch); } catch (e) { /* store is best-effort */ }
    }
  }

  /* `key` may be "accent"|"finish"|"theme" (the data-* attribute name) OR an
     internal alias: `sync(key, val, true)` only touches the DOM, without
     persisting or re-driving segmented controls. */
  function applyData(key, val) {
    html().setAttribute("data-" + key, val);
  }

  /* The chosen CUSTOM hex (persisted as `accentCustom`). A custom accent sets
     --ac/--acd INLINE on <html>, which outranks the tokens.css rule; every
     preset accent clears those inline overrides so the token wins again. */
  function setAccentVars(a, hex) {
    var de = html();
    if (!de || !de.style) return;
    function setProp(k, v) {
      if (typeof de.style.setProperty === "function") { try { de.style.setProperty(k, v); return; } catch (e) {} }
      try { de.style[k] = v; } catch (e) {}
    }
    function delProp(k) {
      if (typeof de.style.removeProperty === "function") { try { de.style.removeProperty(k); return; } catch (e) {} }
      try { de.style[k] = ""; } catch (e) {}
    }
    if (a === "custom" && hex) {
      setProp("--ac", hex);
      setProp("--acd", darken(hex, 0.34));
      if (de.setAttribute) de.setAttribute("data-accent-hex", hex);
    } else {
      delProp("--ac");
      delProp("--acd");
      if (de.removeAttribute) de.removeAttribute("data-accent-hex");
    }
  }
  /* Mix a #rrggbb toward black by `amt` (0..1). Pure, no deps. */
  function darken(hex, amt) {
    var m = /^#?([0-9a-f]{6})$/i.exec(String(hex || ""));
    if (!m) return hex;
    var n = parseInt(m[1], 16), r = (n >> 16) & 255, g = (n >> 8) & 255, b = n & 255;
    function c(v) { var t = Math.round(v * (1 - amt)); t = t < 0 ? 0 : (t > 255 ? 255 : t); return ("0" + t.toString(16)).slice(-2); }
    return "#" + c(r) + c(g) + c(b);
  }

  function sel(selector, attr, val) {
    var items = document.querySelectorAll(selector);
    for (var i = 0; i < items.length; i++) {
      if (items[i].getAttribute(attr) === val) items[i].classList.add("on");
      else items[i].classList.remove("on");
    }
  }

  function setAccent(a, silent, hex) {
    if (ACCENTS.indexOf(a) < 0) a = "cyan";
    applyData("accent", a);
    if (a === "custom") {
      var h = hex || html().getAttribute("data-accent-hex") || state.customHex || "#9CD4F7";
      state.customHex = h;
      setAccentVars("custom", h);
      if (!silent) storeSet({ accent: "custom", accentCustom: h });
    } else {
      setAccentVars(a, null);
      if (!silent) storeSet({ accent: a });
    }
    sel(".sw2[data-ac]", "data-ac", a);
    paintSwatchHex();
    return a;
  }

  /* Paint each preset swatch's background from ACCENT_HEX (and the custom tile
     from the saved hex) so the DOM stays the single source for the colours. */
  function paintSwatchHex() {
    var list = document.querySelectorAll(".sw2[data-ac]");
    for (var i = 0; i < list.length; i++) {
      var a = list[i].getAttribute("data-ac");
      if (a === "custom") { if (state.customHex) list[i].style.background = state.customHex; continue; }
      if (ACCENT_HEX[a]) list[i].style.background = ACCENT_HEX[a];
    }
  }

  function setFinish(f, silent) {
    var v = (f === "blur") ? "blur" : "flat";
    applyData("finish", v);
    sel("#segFinish button", "data-f", v);
    if (!silent) storeSet({ finish: v });
    return v;
  }

  function setTheme(t, silent) {
    var v = (t === "light") ? "light" : "dark";
    applyData("theme", v);
    sel("#segTheme button", "data-t", v);
    if (!silent) storeSet({ theme: v });
    return v;
  }

  /* Repaint ONLY the numeric readout (no --wingw write, no window resize).
     Used while the wing-width slider is being dragged. */
  function paintWingVal(px) {
    var n = parseInt(px, 10);
    if (!isFinite(n)) return;
    var out = document.getElementById("wingVal");
    if (out) out.textContent = String(n);
  }

  function setWing(px, silent) {
    var n = parseInt(px, 10);
    if (!isFinite(n)) n = WING_MIN;
    n = Math.max(WING_MIN, Math.min(WING_MAX, n));
    html().style.setProperty("--wingw", n + "px");
    var out = document.getElementById("wingVal");
    if (out) out.textContent = String(n);
    var range = document.getElementById("wingRange");
    if (range) range.value = String(n);
    if (!silent) storeSet({ wing: n });
    return n;
  }

  /* Cycle helpers — used by the palette's cycle/toggle commands. */
  function cycleAccent() {
    var cur = html().getAttribute("data-accent") || "cyan";
    return setAccent(ACCENTS[(ACCENTS.indexOf(cur) + 1) % ACCENTS.length]);
  }
  function toggleFinish() {
    var cur = html().getAttribute("data-finish") || "flat";
    return setFinish(cur === "flat" ? "blur" : "flat");
  }
  function toggleTheme() {
    var cur = html().getAttribute("data-theme") || "dark";
    return setTheme(cur === "dark" ? "light" : "dark");
  }

  /* ── custom accent picker (mounted from PF.shell.colorPicker) ──────────────
     The + tile toggles a DROPDOWN picker into #acPickerHost, positioned under
     the tile, animated like the app's menus. Click-away commits nothing extra
     (the colour is applied LIVE on input) and hides it. A native
     <input type="color"> opens an OS popup that cannot live in the frameless
     WebEngine host, so the wheel is the custom module (js/shell/colorpicker.js).
     Defensive: absent module => the tile just selects the last custom colour. */
  var pickerInst = null;
  function pickerHost() { return document.getElementById("acPickerHost"); }
  function isPickerOpen() { var h = pickerHost(); return !!(h && h.classList && h.classList.contains("show")); }
  function closeCustomPicker() {
    var host = pickerHost();
    if (host && host.classList) host.classList.remove("show");
    if (pickerInst && typeof pickerInst.destroy === "function") { try { pickerInst.destroy(); } catch (e) {} }
    pickerInst = null;
  }
  /* Place the dropdown under the custom tile, clamped to the viewport. */
  function placeCustomPicker(tile) {
    var host = pickerHost();
    if (!host || !tile || typeof tile.getBoundingClientRect !== "function") return;
    var r = tile.getBoundingClientRect();
    var w = 200;
    var left = r.left;
    if (left + w > (window.innerWidth || 1200) - 8) left = (window.innerWidth || 1200) - w - 8;
    host.style.position = "fixed";
    host.style.left = Math.max(8, left) + "px";
    host.style.top = (r.bottom + 7) + "px";
  }
  function openCustomPicker(tile) {
    var host = pickerHost();
    if (!host) return null;
    var cp = window.PF && window.PF.shell && window.PF.shell.colorPicker;
    if (host.classList) host.classList.add("show");
    placeCustomPicker(tile);
    if (!cp || typeof cp.mount !== "function") {
      /* no wheel available: just apply the last custom hex */
      setAccent("custom", false, state.customHex || "#9CD4F7");
      return null;
    }
    if (pickerInst && typeof pickerInst.destroy === "function") { try { pickerInst.destroy(); } catch (e) {} }
    pickerInst = cp.mount(host, {
      value: state.customHex || "#9CD4F7",
      title: "Custom accent",
      a11yLabel: "Custom accent colour",
      onInput: function (hex) { setAccent("custom", false, hex); },
      onCommit: function (hex) { setAccent("custom", false, hex); closeCustomPicker(); }
    });
    return pickerInst;
  }
  function toggleCustomPicker(tile) {
    if (isPickerOpen()) { closeCustomPicker(); return false; }
    openCustomPicker(tile);
    return true;
  }

  var bound = false;
  var state = { customHex: null };

  function init() {
    if (bound) return;
    bound = true;
    var i;

    /* ── switchers ── */
    var sws = document.querySelectorAll(".sw2[data-ac]");
    for (i = 0; i < sws.length; i++) {
      (function (s) {
        var ac = s.getAttribute("data-ac");
        s.addEventListener("click", function () {
          if (ac === "custom") { toggleCustomPicker(s); return; }
          setAccent(ac);
        });
        s.addEventListener("keydown", function (e) {
          if (e.key === "Enter" || e.key === " ") {
            if (e.preventDefault) e.preventDefault();
            s.dispatchEvent(new Event("click", { bubbles: true }));
          }
        });
      })(sws[i]);
    }

    var fin = document.querySelectorAll("#segFinish button[data-f]");
    for (i = 0; i < fin.length; i++) {
      (function (b) {
        b.addEventListener("click", function () { setFinish(b.getAttribute("data-f")); });
      })(fin[i]);
    }

    var th = document.querySelectorAll("#segTheme button[data-t]");
    for (i = 0; i < th.length; i++) {
      (function (b) {
        b.addEventListener("click", function () { setTheme(b.getAttribute("data-t")); });
      })(th[i]);
    }

    /* ── wing width ──
       The slider must NOT resize the wing while the user is still choosing: a
       live --wingw write resizes the OS window on every pointer move (the page's
       MutationObserver on <html> style fires requestResize), which makes the
       whole UI thrash and the control un-grabbable. So `input` only repaints the
       numeric readout; `setWing` (which writes --wingw + persists) runs once on
       RELEASE (`change`). */
    var range = document.getElementById("wingRange");
    if (range) {
      range.addEventListener("input", function () { paintWingVal(range.value); });
      range.addEventListener("change", function () { setWing(range.value); });
    }
    /* click-away hides the custom picker (the colour is already applied live) */
    document.addEventListener("pointerdown", function (e) {
      if (!isPickerOpen()) return;
      var t = e.target;
      if (t && t.closest && (t.closest("#acPickerHost") || t.closest('.sw2.custom'))) return;
      closeCustomPicker();
    }, true);

    /* ── boot-time restore of the persisted skin ──
       The retired demo layer used to read localStorage and apply the saved
       accent/finish/theme/wing before this module ran. That ownership is now
       HERE (theme owns its own persistence end-to-end), so a reload keeps the
       user's skin. Applied `silent`, so it neither re-persists nor changes the
       resting pixel baseline when no profile is saved (the pixel harness clears
       localStorage before boot).
       TWO SOURCES: localStorage is the fast cache; the durable copy lives in
       config.json (/api/ui-state) because the WebEngine profile never flushes
       localStorage on the app's hard exit. Apply the cache first (instant, no
       flash), then re-apply the durable copy when GET /api/ui-state answers. */
    var de = html();
    /* Only keys ACTUALLY persisted may override the boot markup: reading the
       store's merged defaults would clobber the template's own resting values
       (e.g. --wingw). Parse the raw blob so a key that was never saved leaves
       the authored markup untouched. */
    function applySaved(saved){
      if (!saved || typeof saved !== "object") return;
      if (typeof saved.accentCustom === "string") state.customHex = saved.accentCustom;
      if (typeof saved.accent === "string") setAccent(saved.accent, true, saved.accentCustom);
      if (typeof saved.finish === "string") setFinish(saved.finish, true);
      if (typeof saved.theme === "string") setTheme(saved.theme, true);
      if (saved.wing != null) setWing(saved.wing, true);
      paintSwatchHex();
    }
    var saved = null;
    try { saved = JSON.parse(localStorage.getItem("pf-ui") || "null"); } catch (e) { saved = null; }
    applySaved(saved);
    /* Durable copy: the value that survives a hard restart. Quiet, and a
       no-backend harness (static render) simply never resolves. */
    var store = window.PF && window.PF.store;
    if (store && typeof store.hydrate === "function") {
      try { store.hydrate(function(m){ applySaved(m); }); } catch (e) { /* best-effort */ }
    }
    paintSwatchHex();
    /* Normalise the menu `.on` classes to whatever skin is now active (authored
       or restored) — attribute-only, no layout change. */
    setAccent(de.getAttribute("data-accent") || "cyan", true);
    setFinish(de.getAttribute("data-finish") || "flat", true);
    setTheme(de.getAttribute("data-theme") || "dark", true);
  }

  window.PF = window.PF || {};
  window.PF.shell = window.PF.shell || {};
  window.PF.shell.theme = {
    init: init,
    accents: ACCENTS,
    accentHex: ACCENT_HEX,
    setAccent: setAccent,
    setAccentHex: function (hex) { return setAccent("custom", false, hex); },
    customHex: function () { return state.customHex; },
    setFinish: setFinish,
    setTheme: setTheme,
    setWing: setWing,
    cycleAccent: cycleAccent,
    toggleFinish: toggleFinish,
    toggleTheme: toggleTheme,
    SKIN_ATTR: SKIN_ATTR
  };
})();