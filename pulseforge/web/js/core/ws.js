/* PulseForge core/ws.js — realtime VU transport (PUSH-ONLY).
   Connects /ws (same origin). On a message, parses JSON; when msg.type === 'vu'
   calls onVu(msg.data). Payload:
     {master, channels:{game,chat,media,aux}{main,stream}, mic}
   Reconnect with exponential backoff 250 ms -> 8000 ms cap. While DOWN the
   titlebar connection dot is red; cleared on reconnect.
   NEVER polls /api for levels. */
(function(){
  "use strict";
  var PF = window.PF = window.PF || {};

  var MIN_MS = 250, MAX_MS = 8000;
  var sock = null, onVuCb = null, backoff = MIN_MS, timer = null, running = false;
  /* General subscribers: every parsed message is delivered to each (including
     `vu`), so a feature can react to non-VU pushes — e.g. the backend's
     {type:"mic"} nudge that keeps the wing and the Mic Settings pop-out in
     sync across two OS windows. */
  var subs = [];

  /* Find the titlebar connection dot: header#tb .tbtn2 .d/.dot, or any element
     whose id contains "dot". */
  function dotEl(){
    var d = document.getElementById("tb") || document.querySelector("header#tb");
    if (d){
      var e = d.querySelector(".tbtn2 .dot, .tbtn2 .d, .dot");
      if (e) return e;
    }
    var all = document.querySelectorAll("[id]");
    for (var i = 0; i < all.length; i++){
      if (all[i].id && all[i].id.toLowerCase().indexOf("dot") !== -1) return all[i];
    }
    return null;
  }

  var wasDown = false;   /* PF-ux-5: remember a real drop so we toast ONE recovery */

  /* PF-ux-5: a toast is text; the dot alone conveys status by colour only. */
  function notify(kind, msg){
    var t = window.PF && window.PF.toasts;
    if (t && typeof t[kind] === "function"){ try { t[kind](msg); } catch (e) {} }
  }

  function setDown(down, reconnecting){
    var e = dotEl();
    if (!e) return;
    /* PF-ux-5: the dot is role=status; keep its accessible name + tooltip in
       step with its colour so the state is not conveyed by colour alone. A
       deliberate stop() is "Disconnected", not "reconnecting" (nit #4). */
    var label = down ? (reconnecting ? "Disconnected \u2014 reconnecting" : "Disconnected")
                     : "Connected";
    if (down){
      e.classList.add("down", "off");
      e.style.background = "var(--red)";
      e.style.boxShadow = "0 0 9px var(--red)";
    } else {
      e.classList.remove("down", "off");
      e.style.background = "";
      e.style.boxShadow = "";
    }
    try { e.setAttribute("title", label); e.setAttribute("aria-label", label); } catch (x) {}
  }

  function schedule(){
    if (timer) { clearTimeout(timer); timer = null; }
    if (!running) return;
    timer = setTimeout(function(){ timer = null; connect(); }, backoff);
    backoff = Math.min(MAX_MS, backoff * 2);
  }

  function connect(){
    if (!running) return;
    var proto = (window.location && window.location.protocol === "https:") ? "wss:" : "ws:";
    var token = (PF.api && typeof PF.api.token === "function") ? PF.api.token() : "";
    var url = proto + "//" + window.location.host + "/ws"
      + (token ? "?token=" + encodeURIComponent(token) : "");
    try { sock = new WebSocket(url); }
    catch (e) { sock = null; schedule(); return; }

    sock.onopen = function(){
      backoff = MIN_MS;
      var recovered = wasDown;   /* PF-ux-5: only announce recovery after a real drop */
      wasDown = false;
      setDown(false);
      if (recovered) notify("ok", "Reconnected");
    };
    sock.onmessage = function(ev){
      var msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      if (msg && msg.type === "vu" && onVuCb){
        try { onVuCb(msg.data); } catch (e) { /* rendering error, keep stream */ }
      }
      for (var i = 0; i < subs.length; i++){
        try { subs[i](msg); } catch (e) { /* one bad subscriber must not kill the stream */ }
      }
    };
    sock.onclose = function(){
      sock = null;
      setDown(true, running);   /* nit #4: a stop() is not "reconnecting" */
      /* PF-ux-5: one text signal per drop (not per reconnect attempt); a
         deliberate stop() sets running=false and must stay silent. */
      if (running && !wasDown) notify("err", "Connection lost \u2014 reconnecting\u2026");
      wasDown = true;
      schedule();
    };
    sock.onerror = function(){ try { sock && sock.close(); } catch (e){} };
  }

  PF.ws = {
    start: function(cb){
      onVuCb = (typeof cb === "function") ? cb : onVuCb;
      if (running) return;
      running = true;
      wasDown = false;
      backoff = MIN_MS;
      connect();
    },
    stop: function(){
      running = false;
      if (timer){ clearTimeout(timer); timer = null; }
      if (sock){ try { sock.close(); } catch(e){} sock = null; }
    },
    /* subscribe(fn) — fn receives every parsed message object. Registering does
       not open the socket (strips.js owns start()); messages simply start
       arriving once a connection exists. */
    subscribe: function(fn){
      if (typeof fn !== "function") return false;
      if (subs.indexOf(fn) < 0) subs.push(fn);
      return true;
    },
    unsubscribe: function(fn){
      var i = subs.indexOf(fn);
      if (i >= 0){ subs.splice(i, 1); return true; }
      return false;
    }
  };
})();
