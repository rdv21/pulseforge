/* PulseForge core/api.js — the ONLY HTTP client.
   Same-origin relative /api/ paths (no base config, no CORS).
   POST params go in the QUERY STRING, never the body (backend reads parsed query).
   5 s timeout per call; GET retried once on failure; POST never retried.
   The param-NAME hazard is encoded here (PF.api.WIRE) so no call site ever
   passes a wire key. Errors surface via toasts; never a silent catch. */
(function(){
  "use strict";
  var PF = window.PF = window.PF || {};

  var TIMEOUT = 5000;

  /* ── LAN auth token (PF-hardening-1 / DECISIONS D-1) ──────────────────────
     The default loopback panel has NO token and behaves exactly as before.
     When the server is exposed on the LAN it requires a bearer token on every
     route; the host passes it as `?token=` on the initial page URL and we keep
     it in sessionStorage so reloads and pop-outs reuse it. No token -> no
     header (default UX unchanged). */
  var TOKEN = (function(){
    var t = "";
    try {
      var m = /[?&]token=([^&#]+)/.exec(window.location.search || "");
      if (m) t = decodeURIComponent(m[1]);
    } catch (e) { t = ""; }
    try {
      if (t) sessionStorage.setItem("pf-token", t);
      else t = sessionStorage.getItem("pf-token") || "";
    } catch (e) { /* storage unavailable: the in-URL token still works */ }
    return t || "";
  })();

  function authHeaders(){
    return TOKEN ? { "Authorization": "Bearer " + TOKEN } : null;
  }

  /* ── Param-NAME hazard map ────────────────────────────────────────────────
     path -> {semanticKey: wireKey}. A call site passes the SEMANTIC key; this
     layer rewrites it to the real wire key before building the query string.
     Covers every entry in P5-BACKEND-PLAN.md section C (18 hazard routes:
     11 `params.get("value")` routes + 7 semantic-key divergences). */
  var WIRE = {
    /* C.1 — real param is `value` */
    "/api/mic/gate/threshold":       { value: "value" },
    "/api/mic/gate/range":           { value: "value" },
    "/api/mic/gate/attack":          { value: "value" },
    "/api/mic/gate/hold":            { value: "value" },
    "/api/mic/gate/release":         { value: "value" },
    "/api/mic/gate/offset":          { value: "value" },
    "/api/mic/hpf/freq":             { value: "value" },
    "/api/mic/limiter/ceiling":      { value: "value" },
    "/api/mic/comp/threshold":       { value: "value" },
    "/api/mic/comp/ratio":           { value: "value" },
    "/api/mic/comp/makeup":          { value: "value" },
    /* C.2 — semantic-key divergences */
    "/api/mic/gate/auto_threshold":  { auto_threshold: "auto" },
    "/api/mic/eq/band":              { band: "idx" },     // freq/gain/q pass through
    "/api/mixer/mute":               { mute: "muted", on: "muted" },
    "/api/mic/mute":                 { mute: "muted", on: "muted" },
    "/api/soundboard/output":        { output: "target" },
    "/api/mixer/route":              { app_name: "app", sink_input_id: "sinkInputId" },
    "/api/soundboard/master-volume": { value: "volume" },
    /* C.3 — mixer routes read the VALUE key, and use enabled/muted (not on) */
    "/api/mixer/volume":             { value: "volume" },
    "/api/mixer/stream-volume":      { value: "volume" },
    "/api/mixer/stream":            { on: "enabled" },
    /* C.4 — mic scalar routes whose real key is not `value` */
    "/api/mic/deepvqe/strength":    { value: "strength" },
    "/api/mic/deepvqe/tail_preserve": { value: "value" },
    "/api/mic/ambient_nr/level":    { value: "level" },
    /* C.5 — MIC strip: mic is NOT a mixer group; use the dedicated mic routes */
    "/api/mic/volume":             { value: "volume" },
    "/api/mic/stream":             { on: "enabled" },
    /* SONAR-MIC campaign — new mic routes. Each scalar route reads `value`; the
       boolean routes read `enabled`; AEC reference reads `reference`. Declared
       here (single source of truth) so no call site invents a wire key, and a
       wrong key (which applies the handler default) is structurally prevented. */
    "/api/mic/gain":                    { value: "value" },
    "/api/mic/impact_nr/aggressiveness": { value: "value" },
    "/api/mic/vol_stab/level":          { value: "value" },
    "/api/mic/gate/hysteresis":         { value: "value" },
    "/api/mic/impact_nr/enabled":       { on: "enabled" },
    "/api/mic/vol_stab/enabled":        { on: "enabled" },
    "/api/mic/aec/enabled":             { on: "enabled" },
    "/api/mic/aec/reference":           { reference: "reference" },
    /* CLIP-EDITOR-SPEC §3.2 — clip/session routes. Keys are the handler's EXACT
       names (E2); declared here so no call site ever invents a wire key. */
    "/api/clip/sessions":          { limit: "limit" },
    "/api/clip/load":              { id: "id" },
    "/api/clip/forget":            { id: "id" },
    "/api/clip/rename":            { id: "id", name: "name" },   // §9 session rename
    "/api/clip/export":            { mode: "mode", name: "name", page: "page", index: "index", id: "id" },
    "/api/clip/trim":              { start: "start", end: "end", channel: "channel" },
    "/api/clip/normalize":         {},
    "/api/soundboard/channels/stop-all": {},
    /* CLIP-EDITOR-REPAIR R2 — per-channel mix (level/exclude/solo). E2 owns the
       route; A consumes it. Params are present-keys-only; keys are the handler's
       exact names. */
    "/api/soundboard/mix/channel": { channel: "channel", level: "level", excluded: "excluded", soloed: "soloed" },
    /* CLIP-EDITOR REDESIGN — the full-state editor document (EDITOR-CONTRACTS.md §1).
       The client posts the WHOLE doc as ONE JSON `doc` param (URL-encoded by the
       encoder). Subject kind+id, rev, op_id, trim, gain, ceiling_db, channels,
       solo_bank ride INSIDE that JSON — never as separate wire keys. */
    "/api/edit/state": { doc: "doc" }
  };

  /* Error surface: PF.shell.toasts.err -> PF.toasts.err -> no-op. */
  function toastErr(msg){
    var p = window.PF || {};
    var t = p.shell && p.shell.toasts;
    if (t && typeof t.err === "function"){ try { t.err(msg); return; } catch(e){ /* fall through */ } }
    var t2 = p.toasts;
    if (t2 && typeof t2.err === "function"){ try { t2.err(msg); return; } catch(e){ /* no-op */ } }
  }

  function wireKey(path, key){
    var m = WIRE[path];
    if (m && Object.prototype.hasOwnProperty.call(m, key)) return m[key];
    return key;
  }

  function queryString(path, params){
    if (!params) return "";
    var parts = [];
    for (var k in params){
      if (!Object.prototype.hasOwnProperty.call(params, k)) continue;
      var v = params[k];
      if (v === undefined || v === null) continue;
      parts.push(encodeURIComponent(wireKey(path, k)) + "=" + encodeURIComponent(v));
    }
    return parts.length ? "?" + parts.join("&") : "";
  }

  /* One attempt. Never throws; always resolves to a result record. */
  function once(method, path, params){
    var url = path + queryString(path, params);
    var supportAbort = (typeof AbortController !== "undefined");
    var ctrl = supportAbort ? new AbortController() : null;
    var timer = null;
    if (ctrl) timer = setTimeout(function(){ try { ctrl.abort(); } catch(e){} }, TIMEOUT);
    var opts = { method: method };
    var headers = authHeaders();
    if (headers) opts.headers = headers;
    if (ctrl) opts.signal = ctrl.signal;   // POST: params in query only — no body

    var end = function(){ if (timer) { clearTimeout(timer); timer = null; } };

    return fetch(url, opts).then(function(resp){
      end();
      var status = (resp && typeof resp.status === "number") ? resp.status : 0;
      var ok = !!(resp && resp.ok);
      var parse = (resp && typeof resp.json === "function")
        ? resp.json().catch(function(){ return null; })
        : Promise.resolve(null);
      return parse.then(function(data){ return { ok: ok, status: status, data: data }; });
    }, function(err){
      end();
      return { ok: false, status: 0, data: null, err: err };
    });
  }

  function call(method, path, params, retries, quiet){
    return once(method, path, params).then(function(r){
      if (r.ok) return { ok: true, status: r.status, data: r.data };
      if (retries > 0) return call(method, path, params, retries - 1, quiet);
      if (!quiet) toastErr(method + " " + path + " failed (" + (r.status || "network") + ")");
      return { ok: false, status: r.status, data: r.data };
    });
  }

  PF.api = {
    /* get(path, params?, opts?) — opts.quiet suppresses the failure toast
       (used by state hydration, which must not alarm the user or disturb the
       resting view when a route is absent). */
    get:  function(path, params, opts){ return call("GET",  path, params, 1, opts && opts.quiet); },
    /* post(path, params?, opts?) — opts.quiet suppresses the failure toast.
       REQUIRED for background mirrors (e.g. store.js's /api/ui-state write):
       a best-effort write must never surface an error toast, and in a static
       render harness (no backend) the route 404s, which would paint a toast
       into every pane capture. */
    post: function(path, params, opts){ return call("POST", path, params, 0, opts && opts.quiet); },
    /* token() / authHeaders() — exposed so core/ws.js can carry the same LAN
       credential. Empty/absent in the default loopback mode. */
    token: function(){ return TOKEN; },
    authHeaders: authHeaders,
    WIRE: WIRE
  };
})();
