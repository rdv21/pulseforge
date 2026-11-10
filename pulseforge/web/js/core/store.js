/* PulseForge core/store.js — persisted UI state.
   localStorage["pf-ui"] = {accent, finish, theme, wing, tab, accentCustom}.
   `wing` is the wing WIDTH only. Open/closed is NEVER persisted
   (wings start closed — SPEC §11.5).

   DURABLE MIRROR (accent-persistence fix). The QtWebEngine profile never
   flushes localStorage to disk on the app's os._exit(0) shutdown path, so a
   value written ONLY to localStorage was lost on restart (the accent reset to
   cyan — verified: leveldb 000003.log is 0 bytes after a SIGTERM exit vs 191
   bytes after a clean quit). Every write is therefore ALSO mirrored to
   /api/ui-state (config.json), and hydrate() pulls that durable copy at boot,
   so the skin survives a hard restart. */
(function(){
  "use strict";
  var PF = window.PF = window.PF || {};

  var KEY = "pf-ui";
  var DEFAULTS = { accent: "cyan", finish: "flat", theme: "dark", wing: 292, tab: null };
  var ALLOWED = { accent: 1, finish: 1, theme: 1, wing: 1, tab: 1, accentCustom: 1 };
  var MIRROR_PATH = "/api/ui-state";

  function read(){
    var out = { accent: DEFAULTS.accent, finish: DEFAULTS.finish, theme: DEFAULTS.theme,
                wing: DEFAULTS.wing, tab: DEFAULTS.tab };
    var raw = null;
    try { raw = localStorage.getItem(KEY); } catch (e) { return out; }
    if (!raw) return out;
    var obj = null;
    try { obj = JSON.parse(raw); } catch (e) { return out; }
    if (!obj || typeof obj !== "object") return out;
    if (typeof obj.accent === "string") out.accent = obj.accent;
    if (typeof obj.accentCustom === "string") out.accentCustom = obj.accentCustom;
    if (typeof obj.finish === "string") out.finish = obj.finish;
    if (typeof obj.theme === "string") out.theme = obj.theme;
    if (typeof obj.wing === "number") out.wing = obj.wing;
    else if (typeof obj.wing === "string" && obj.wing){ var w = parseFloat(obj.wing); if (isFinite(w)) out.wing = w; }
    if (typeof obj.tab === "string" || obj.tab === null) out.tab = obj.tab;
    return out;
  }

  function write(obj){
    try { localStorage.setItem(KEY, JSON.stringify(obj)); } catch (e) { /* quota/private mode */ }
  }

  /* Mirror the CHANGED keys to the durable backend (config.json). Sends only
     the keys actually in `patch` — never the merged defaults — so a control
     that writes one key can't clobber its durable siblings (the same partial-
     write rule the backend handlers follow). `tab:null` is sent as "" so the
     backend can clear it (the api layer drops null params). Best-effort:
     localStorage stays the fast path, the server copy is what survives a hard
     restart. */
  function mirror(patch){
    var api = window.PF && window.PF.api;
    if (!api || typeof api.post !== "function") return;
    if (!patch || typeof patch !== "object") return;
    var p = {};
    for (var k in patch){
      if (!Object.prototype.hasOwnProperty.call(patch, k)) continue;
      if (!ALLOWED[k]) continue;
      p[k] = (k === "tab" && patch[k] == null) ? "" : patch[k];
    }
    for (var any in p){ if (Object.prototype.hasOwnProperty.call(p, any)) {
      try { api.post(MIRROR_PATH, p, { quiet: true }); } catch (e) { /* best-effort */ }
      return;
    } }
  }

  PF.store = {
    get: function(){ return read(); },
    set: function(patch){
      var cur = read();
      var delta = {};
      var changed = false;
      if (patch && typeof patch === "object"){
        for (var k in patch){
          if (!Object.prototype.hasOwnProperty.call(patch, k)) continue;
          if (!ALLOWED[k]) continue;          // never persist open/closed or unknown keys
          cur[k] = patch[k]; delta[k] = patch[k]; changed = true;
        }
      }
      write(cur);
      if (changed) mirror(delta);
      return cur;
    },
    /* Pull the durable copy (config.json) at boot and merge it into
       localStorage. cb receives the merged object (or null on any failure) so
       a caller can re-apply the skin. Quiet: never alarms the user, and a
       static render harness (no backend) is a harmless no-op. */
    hydrate: function(cb){
      var api = window.PF && window.PF.api;
      function done(m){ if (typeof cb === "function") { try { cb(m); } catch (e) {} } }
      if (!api || typeof api.get !== "function") { done(null); return; }
      return api.get(MIRROR_PATH, null, { quiet: true }).then(function(r){
        if (!r || !r.ok || !r.data || typeof r.data !== "object"){ done(null); return null; }
        var cur = read();
        var any = false;
        for (var k in ALLOWED){
          if (!Object.prototype.hasOwnProperty.call(r.data, k)) continue;
          if (r.data[k] === undefined) continue;
          cur[k] = r.data[k]; any = true;
        }
        if (any) write(cur);              // warm the localStorage cache
        done(cur);
        return cur;
      }, function(){ done(null); return null; });
    }
  };
})();
