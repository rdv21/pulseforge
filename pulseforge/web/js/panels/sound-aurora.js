/* PulseForge panels/sound-aurora.js — Agent C (SPEC §4.3)

   DRIVER, NOT A RENDERER. The aurora itself is 100% CSS, already ported
   verbatim into css/app.css (.aurora-host / .aurora-host i / keyframes
   aurA|aurB|aurC, seeded per pad by --sd). This module's whole job is to
   toggle state on the pads that the live playing list names:

     PF.soundAurora.attach(padEl, {seed})  // ensure .aurora-host (4 <i>), seed
                                           //   --sd, add .play
     PF.soundAurora.detach(padEl)          // remove .play (host stays; it is
                                           //   display:none => paints nothing)
     PF.soundAurora.sync(playingList)      // {page,index}[] reconciled against
                                           //   the LIVE pads; idempotent
     PF.soundAurora.setPlaying(list)       // alias of sync (harmless)

   ZERO COST / ZERO PAINT AT REST:
     * This file touches NO DOM at load time — no host child, no class, no
       style, no CSS injection. The pixel harness (no WS) therefore renders
       byte-identically to the stub.
     * .aurora-host is `display:none` unless its pad also carries .play, so an
       installed-but-idle host is not painted, animated or laid out.
     * No timers, no rAF, no polling. The CSS animation is the animation; the
       backend WS push is the clock (start / clip-end / Stop-all all arrive as
       a new playing list, an empty list detaches everything).

   WS: uses the GENERAL subscriber PF.ws.subscribe(fn) (NOT the 'vu' callback).
   Message shape consumed:
     {"type":"soundboard","data":{"playing":[{"page":0,"index":3}],"preview":false}}
   Only `data.playing` is used; `preview` is intentionally ignored (preview is
   a browser-overlay concern, it does not light a pad).

   Everything is guarded: a missing PF.ws.subscribe, a backend that never
   pushes, malformed payloads or non-element arguments must never throw. */
(function () {
  "use strict";

  var PF = window.PF = window.PF || {};

  var HOST_CLASS = "aurora-host";
  var PLAY_CLASS = "play";
  var LAYERS = 4;                      /* four <i> blobs, per the ported CSS */

  /* ── tiny guards ───────────────────────────────────────────────────────── */
  function isEl(el) {
    return !!(el && el.nodeType === 1 && el.classList &&
              typeof el.classList.add === "function");
  }

  function readInt(el, attr, dflt) {
    if (!el || typeof el.getAttribute !== "function") return dflt;
    var v = el.getAttribute(attr);
    if (v === null || v === "") return dflt;
    var n = parseInt(v, 10);
    return isFinite(n) ? n : dflt;
  }

  function pageOf(pad)  { return readInt(pad, "data-page", 0); }
  function indexOf(pad) { return readInt(pad, "data-index", -1); }

  /* Per-pad negative delay seed — mirrors the approved mock exactly
     ( --sd = -(index*1.7 + page*0.9)s ), so two pads never share a phase and
     the composite never visibly repeats for a clip of any length. */
  function seedFor(page, index) {
    if (!isFinite(index) || index < 0) return 0;
    return Math.round(-(index * 1.7 + page * 0.9) * 10) / 10;
  }

  /* number (seconds) -> "-3.4s"; an explicit string is passed through. */
  function sdValue(seed) {
    if (typeof seed === "number" && isFinite(seed)) return seed + "s";
    if (typeof seed === "string" && seed) return seed;
    return null;
  }

  function hasSd(pad) {
    try {
      return !!(pad.style && typeof pad.style.getPropertyValue === "function" &&
                pad.style.getPropertyValue("--sd"));
    } catch (e) { return false; }
  }

  /* ── the one DOM mutation: make sure the host exists ───────────────────── */
  function ensureHost(pad, seed) {
    if (!isEl(pad)) return null;
    var host = null, i, kids = pad.children || [];

    for (i = 0; i < kids.length; i++) {
      if (kids[i] && kids[i].classList && kids[i].classList.contains(HOST_CLASS)) {
        host = kids[i];
        break;
      }
    }

    if (!host) {
      host = document.createElement("div");
      host.className = HOST_CLASS;
      host.setAttribute("aria-hidden", "true");
      for (i = 0; i < LAYERS; i++) host.appendChild(document.createElement("i"));
      /* first child, matching the mock's DOM order */
      pad.insertBefore(host, pad.firstChild || null);
    } else if ((host.children ? host.children.length : 0) < LAYERS) {
      while (host.children.length < LAYERS) host.appendChild(document.createElement("i"));
    }

    /* Write --sd once per pad (a custom-property write forces a style recalc,
       so never do it on every push). */
    if (!hasSd(pad)) {
      var v = sdValue(seed);
      if (v === null) v = sdValue(seedFor(pageOf(pad), indexOf(pad)));
      if (v !== null) { try { pad.style.setProperty("--sd", v); } catch (e) {} }
    }
    return host;
  }

  /* ── frozen interface ──────────────────────────────────────────────────── */
  function attach(pad, opts) {
    if (!isEl(pad)) return false;
    try {
      ensureHost(pad, opts && opts.seed);
      pad.classList.add(PLAY_CLASS);
      return true;
    } catch (e) { return false; }
  }

  function detach(pad) {
    if (!isEl(pad)) return false;
    try {
      pad.classList.remove(PLAY_CLASS);
      return true;
    } catch (e) { return false; }
  }

  /* Reconcile the live pads against playingList = [{page,index}].
     Idempotent; NEVER creates or replaces pad nodes — only class toggles and
     the (cached) host child. Returns the number of pads left playing. */
  function sync(playingList) {
    if (typeof document === "undefined" || !document.querySelectorAll) return 0;

    var want = {}, i, e, p, ix;
    if (playingList && playingList.length) {
      for (i = 0; i < playingList.length; i++) {
        e = playingList[i];
        if (!e) continue;
        p = Number(e.page); ix = Number(e.index);
        if (!isFinite(p) || !isFinite(ix) || ix < 0) continue;
        want[p + ":" + ix] = true;
      }
    }

    var pads;
    try {
      /* scope to the carousel when the new markup is present, else the whole
         document (the spec's wording; keeps the stub-era page working) */
      pads = document.querySelectorAll("#sbSlides .pad");
      if (!pads || !pads.length) pads = document.querySelectorAll(".pad");
    } catch (err) { return 0; }

    var playing = 0;
    for (i = 0; i < pads.length; i++) {
      var pad = pads[i];
      if (!isEl(pad)) continue;
      var key = pageOf(pad) + ":" + indexOf(pad);
      if (want[key]) {
        if (!pad.classList.contains(PLAY_CLASS)) attach(pad);
        else ensureHost(pad);          /* repair a host lost to a re-render */
        playing++;
      } else if (pad.classList.contains(PLAY_CLASS)) {
        detach(pad);                    /* only touch DOM when state differs */
      }
    }
    return playing;
  }

  /* ── WS wiring (general subscriber, never the 'vu' callback) ───────────── */
  function onMessage(msg) {
    try {
      if (!msg || msg.type !== "soundboard") return;
      var data = msg.data || {};
      sync(data.playing || []);
    } catch (e) { /* a bad push must not break the stream */ }
  }

  var subscribed = false;

  function subscribe() {
    if (subscribed) return true;
    if (!PF.ws || typeof PF.ws.subscribe !== "function") return false;
    try {
      PF.ws.subscribe(onMessage);
      subscribed = true;
      return true;
    } catch (e) { return false; }
  }

  /* Registering does not open a socket (strips.js owns start()); if ws.js were
     somehow not loaded yet, retry once the document is parsed. */
  subscribe();
  if (!subscribed && typeof document !== "undefined" && document.addEventListener) {
    document.addEventListener("DOMContentLoaded", subscribe);
  }

  /* ── export (object must exist at boot) ────────────────────────────────── */
  PF.soundAurora = {
    attach: attach,
    detach: detach,
    sync: sync,
    setPlaying: sync,        /* alias (SPEC §4.3 convenience) */
    onMessage: onMessage     /* exposed so a test can feed a push w/o a socket */
  };
})();
