/* PulseForge mic/spectrum.js — live mic spectrum subscriber.
   Owner: feature D (wires the backend push). Contract:
   pf-redesign/MIC-REDESIGN-CONTRACT.md §"PF.mic.spectrum".

   Source: WS {"type":"spectrum","data":[{freq,level},...]}, broadcast by
   `backend/web_server.py` in `_vu_loop` (~15fps) straight off the mic chain's
   `get_spectrum()` — the SAME 64-point log-spaced, dB-normalized data the QML
   widget reads from `micSpectrumUpdated`.

   Frozen API: PF.mic.spectrum = { start, subscribe, unsubscribe, latest }.
   Tolerant by design: absent PF.ws / absent push / malformed payload stays
   empty and silent and NEVER throws. Subscribers are always handed an ARRAY.
   Reconnect after a socket drop is inherited from PF.ws (its own backoff), so
   this module only has to (re)subscribe to the message stream. */
(function () {
  "use strict";

  var subs = [];        // live subscriber callbacks
  var last = [];        // last delivered (sanitized) payload
  var started = false;  // start() has fully succeeded
  var hooked = false;   // onMsg is registered on PF.ws

  function source() {
    try {
      var w = window.PF && window.PF.ws;
      return (w && typeof w.subscribe === "function") ? w : null;
    } catch (e) { return null; }
  }

  /* Sanitize a payload to exactly [{freq:Number, level:Number}]. Returns null
     when `data` is not an array at all (a malformed spectrum message → ignore);
     otherwise returns an array with non-numeric points filtered out. This is
     the contract the EQ display consumes (inst.setSpectrum). */
  function sanitize(data) {
    if (!Array.isArray(data)) return null;
    var out = [];
    for (var i = 0; i < data.length; i++) {
      var p = data[i];
      if (!p || typeof p !== "object") continue;
      var f = Number(p.freq), l = Number(p.level);
      if (!isFinite(f) || !isFinite(l)) continue;
      out.push({ freq: f, level: l });
    }
    return out;
  }

  function deliver(list) {
    last = list;
    var snapshot = subs.slice();       // reentrancy-safe: a subscriber may (un)subscribe
    for (var i = 0; i < snapshot.length; i++) {
      try { snapshot[i](last); } catch (e) { /* one bad subscriber must not break the rest */ }
    }
  }

  function onMsg(msg) {
    if (!msg || typeof msg !== "object" || msg.type !== "spectrum") return;
    var list = sanitize(msg.data);
    if (list === null) return;         // malformed → ignored, never thrown
    deliver(list);
  }

  /* Register onMsg on PF.ws. Returns false (and leaves `hooked` false) when no
     socket module exists yet, so a later start()/subscribe() retries — a
     missing PF.ws must never latch the module into a dead state. */
  function hook() {
    if (hooked) return true;
    var w = source();
    if (!w) return false;
    try {
      w.subscribe(onMsg);
      hooked = true;
    } catch (e) {
      hooked = false;
      return false;
    }
    /* Best effort: ensure the socket exists if we ran before strips.js. ws.start()
       is guarded (no-op when already running), so this only covers the case where
       the spectrum starts first or after a full teardown. */
    if (typeof w.start === "function") { try { w.start(); } catch (e) { /* ignore */ } }
    return true;
  }

  function start() {
    if (started && hooked) return false;
    if (!hook()) return false;         // absent PF.ws → stay silent, retry later
    started = true;
    return true;
  }

  function subscribe(fn) {
    if (typeof fn !== "function") return false;
    if (subs.indexOf(fn) < 0) subs.push(fn);
    hook();                            // a subscriber alone is enough to want a feed
    if (last.length) { try { fn(last); } catch (e) { /* replay is best effort */ } }
    return true;
  }

  function unsubscribe(fn) {
    var i = subs.indexOf(fn);
    if (i >= 0) { subs.splice(i, 1); return true; }
    return false;
  }

  function latest() { return last.slice(); }

  window.PF = window.PF || {};
  window.PF.mic = window.PF.mic || {};
  window.PF.mic.spectrum = {
    start: start,
    subscribe: subscribe,
    unsubscribe: unsubscribe,
    latest: latest
  };
})();
