/* PulseForge core/models.js — the ONLY place that knows backend wire shapes.
   Maps backend JSON -> plain view-models. Views never see wire shapes.
   Every mapper is tolerant of null / partial payloads and returns a safe shape. */
(function(){
  "use strict";
  var PF = window.PF = window.PF || {};

  function num(v, d){ var n = (typeof v === "number") ? v : parseFloat(v); return isFinite(n) ? n : d; }
  function bool(v, d){
    if (typeof v === "boolean") return v;
    if (typeof v === "string") return v.toLowerCase() === "true";
    return d;
  }
  function clamp01(v){ return v < 0 ? 0 : (v > 1 ? 1 : v); }
  function arr(v){ return Array.isArray(v) ? v : []; }

  var CH_IDS = ["game", "chat", "media", "aux"];
  function channelName(id){ return String(id || "").toUpperCase(); }

  /* `/api/mixer/channels` ({channels:["game",...]}, optionally carrying per-channel
     state or a `states` map) -> [{id,name,volume,streamVolume,mute,streamEnabled}].
     A string entry yields defaults; an object entry is read directly. */
  function channels(json){
    var raw = arr(json && json.channels);
    var states = (json && json.states && typeof json.states === "object") ? json.states : null;
    var out = [];
    for (var i = 0; i < raw.length; i++){
      var e = raw[i];
      var id = (typeof e === "string") ? e : (e && (e.id || e.channel));
      if (!id) continue;
      var st = states && states[id] ? states[id] : {};
      var src = (e && typeof e === "object") ? e : {};
      out.push({
        id: id,
        name: src.name || channelName(id),
        master: bool(src.master, false),
        mic: bool(src.mic, false),
        volume: num(src.volume, num(st.volume, 1)),
        streamVolume: num(src.stream_volume, num(st.stream_volume, 1)),
        mute: bool(src.mute, bool(st.mute, false)),
        streamEnabled: bool(src.stream_enabled, bool(st.stream_enabled, false))
      });
    }
    return out;
  }

  /* `/api/mic/state` ({volume,mute,stream_enabled,monitor}) or
     `/api/mic/eq/bands` ({bands:[{freq,gain,q}]}) or a merged object
     -> {volume,mute,streamEnabled,monitor,bands:[{freq,gain,q}]}. */
  function mic(json){
    var j = json || {};
    var bands = arr(j.bands).map(function(b){
      return { freq: num(b && b.freq, 0), gain: num(b && b.gain, 0), q: num(b && b.q, 1) };
    });
    return {
      volume: num(j.volume, 1),
      mute: bool(j.mute, false),
      streamEnabled: bool(j.stream_enabled, false),
      monitor: bool(j.monitor, false),
      bands: bands
    };
  }

  /* `/api/soundboard/slots` ({slots:[{file_path,name,volume}]}) -> a 9-slot page
     of view-models [{name,path,volume,set}]. */
  function slots(json){
    var raw = arr(json && json.slots);
    var out = [];
    for (var i = 0; i < raw.length; i++){
      var s = raw[i] || {};
      var name = s.name || "";
      out.push({
        name: name,
        path: s.file_path || "",
        volume: num(s.volume, 1),
        set: !!name
      });
    }
    return out;
  }

  /* `/api/soundboard/playing` ({playing:bool}) or a richer
     {slotId,progress} -> {playing,slotId,progress}. */
  function playing(json){
    var j = json || {};
    var slotId = (j.slotId != null) ? j.slotId : (j.slot_id != null ? j.slot_id : null);
    return {
      playing: bool(j.playing, false),
      slotId: slotId,
      progress: (j.progress == null) ? null : num(j.progress, 0)
    };
  }

  /* `/api/apps` ({apps:[{name,group,id,key,icon}]}) -> a CONSOLIDATED
     [{id,ids,name,key,group,icon}] — one entry per app KEY, in first-seen order.

     One app can hold several sink-inputs at once (a browser with 3 tabs is 3
     `zen-bin` entries), which used to paint 3 identical cards. The routing pane
     wants one card per app; routing itself is keyed on the BINARY name, so
     collapsing by `key` is exactly the right granularity. `ids` keeps every
     stream id (the first is also exposed as `id` for compatibility); the
     backend's `moveAppToGroup` moves EVERY stream whose key matches, so a
     caller only needs one. */
  function apps(json){
    var raw = arr(json && json.apps);
    var out = [];
    var byKey = {};
    for (var i = 0; i < raw.length; i++){
      var j = raw[i] || {};
      var key = j.key || j.name || "";
      var id = (j.id == null) ? null : j.id;
      var hit = byKey[key];
      if (hit){
        if (id != null && hit.ids.indexOf(id) < 0) hit.ids.push(id);
        continue;
      }
      var vm = {
        id: id,
        ids: (id == null) ? [] : [id],
        name: j.name || key,
        key: key,
        group: j.group || "",
        icon: j.icon || ""
      };
      byKey[key] = vm;
      out.push(vm);
    }
    return out;
  }

  /* Group a view-model app list by channel -> {game:[names], chat:[...], ...}.
     One app can hold several sink-inputs (a browser with 3 tabs), so names are
     DE-DUPLICATED in first-seen order — the channel strip should read "Zen",
     not "Zen, Zen, Zen" (the QML joins raw and shows the repeat; this is the
     deliberate improvement). */
  function appsByGroup(json){
    var out = {};
    var seen = {};
    var list = Array.isArray(json) ? json : apps(json);
    for (var i = 0; i < list.length; i++){
      var g = String(list[i] && list[i].group || "").toLowerCase();
      var nm = (list[i] && list[i].name) || "";
      if (!g || !nm) continue;
      var dedupKey = g + "\u0000" + nm;
      if (seen[dedupKey]) continue;
      seen[dedupKey] = 1;
      (out[g] = out[g] || []).push(nm);
    }
    return out;
  }

  /* WS vu payload
     {master, channels:{game:{main,stream},...}, mic} -> normalized 0..1 levels. */
  function vu(json){
    var j = json || {};
    var out = { master: clamp01(num(j.master, 0)), mic: clamp01(num(j.mic, 0)), channels: {} };
    var ch = j.channels || {};
    for (var i = 0; i < CH_IDS.length; i++){
      var id = CH_IDS[i];
      var c = ch[id] || {};
      out.channels[id] = {
        main: clamp01(num(c.main, 0)),
        stream: clamp01(num(c.stream, 0))
      };
    }
    return out;
  }

  /* `/api/soundboard/clip/info` -> {available,duration,trimStart,trimEnd,
     trimmedDuration,gain,clipping,channel}. The consolidated home for the wire
     seam that lived as `capture.js:clipVM` (P6 consolidation); the shape is
     identical so call sites are unchanged. */
  function clip(json){
    var d = json || {};
    return {
      /* id: keys the waveform cache (see mix()). */
      id: String(d.id || ""),
      name: String(d.name || ""),
      available: !!d.available,
      duration: num(d.duration, 0),
      trimStart: num(d.trim_start, 0),
      trimEnd: num(d.trim_end, num(d.duration, 0)),
      trimmedDuration: num(d.trimmed_duration, num(d.duration, 0)),
      gain: num(d.gain, 1),
      clipping: !!d.clipping,
      channel: d.channel || ""
    };
  }

  /* `/api/soundboard/mix/info` -> {available,duration,channelCount,channels,
     trimStart,trimEnd,gain}. The consolidated home for the wire seam that lived
     as `capture.js:mixVM` (P6 consolidation); the shape is identical. */
  function mix(json){
    var d = json || {};
    return {
      /* id/name: the editor's `waveKey()` (the waveform-cache key) AND the
         painted name depend on them. Dropping the id made EVERY 15 s / 5-channel
         capture share the key ""|"15.000"|"5", so loadWaveform() reused the
         STALE cached peaks — the reported "capture opens the wrong clip" (the
         name changed, the waveform/mix did not). */
      id: String(d.session_id || d.id || ""),
      name: String(d.name || ""),
      available: !!d.available,
      duration: num(d.duration, 0),
      channelCount: num(d.channel_count, 0),
      channels: Array.isArray(d.channels) ? d.channels.slice() : [],
      trimStart: num(d.trim_start, 0),
      trimEnd: num(d.trim_end, num(d.duration, 0)),
      gain: num(d.gain, 1),
      /* carry the mix clipping flag + output peak so the editor's LED can light
         from the SERVER's summed-output truth (get_multi_clip_info provides
         them; this mapper used to drop them, so the LED never lit for a mix). */
      clipping: !!d.clipping,
      outputPeak: num(d.output_peak, 0),
      /* R2 follow-up: per-channel mix state so the rack hydrates from the
         loaded clip (levels/excluded/soloed) instead of the resting markup. */
      levels: (d.levels && typeof d.levels === "object") ? d.levels : {},
      excluded: (d.excluded && typeof d.excluded === "object") ? d.excluded : {},
      soloed: (d.soloed && typeof d.soloed === "object") ? d.soloed : {}
    };
  }

  /* `/api/devices/{output,input,stream,aux-input}` ({devices:[{name,id,internal,
     is_default}]}) -> [{name,id,internal,isDefault}]. `internal` is the wire
     key a write must carry; `name` is the display label. */
  function devices(json){
    return arr(json && json.devices).map(function(d){
      var j = d || {};
      return {
        name: j.name || "",
        id: (j.id == null) ? -1 : num(j.id, -1),
        internal: j.internal || "",
        isDefault: bool(j.is_default, false)
      };
    });
  }

  PF.models = {
    channels: channels,
    mic: mic,
    slots: slots,
    playing: playing,
    apps: apps,
    appsByGroup: appsByGroup,
    vu: vu,
    clip: clip,
    mix: mix,
    devices: devices
  };
})();
