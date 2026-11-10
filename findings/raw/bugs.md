# Bug-hunting findings (contract seams: HTTP routes <-> bridge slots <-> backend, and web JS <-> routes)

Scout: read-only. Scope: `pulseforge/backend/web_server.py`, `pulseforge/main.py`, `pulseforge/backend/*.py`,
`pulseforge/web/js/**`, `pulseforge/ui_host.py`, `tools/api_smoke.py`. Ranked by severity, capped at 15.

### PF-bug-1 — Soundboard output toggle silently no-ops because `state.output` is never hydrated
- **severity**: high
- **concern**: bug
- **location**: pulseforge/web/js/panels/soundboard.js:133,968-971 (with pulseforge/web/js/shell/settings.js:501-508,526-529)
- **evidence**: `state = { ... output: "stream", ... }` (soundboard.js:133). `setOutput()` starts with `if (tag === state.output) return null;  /* XOR: already active ⇒ no-op */` (soundboard.js:971). `state.output` is only ever assigned inside `setOutput` itself (from its own POST echo). `hydrate()` is documented as "this module no longer reads /api/soundboard/output" and only calls `loadTabs(); loadSlots(...)` (soundboard.js:1554-1561). Settings owns the pills and delegates: `if (s && typeof s.setOutput === "function") { try { s.setOutput(want); state.out = want; return; } }` (settings.js:526-529); it reads the real target via `loadOutput()` → `applyOutState` → `paintOutput(tag)` (settings.js:492-508) but that only updates `settings.state.out`, never `soundboard.state.output`.
- **why**: After a restart where `soundboard.json` has `output_target="pulseforge_aux"`, `soundboard.state.output` is still the hard-coded default `"stream"`. The first user click on the Stream pill calls `setOutput("stream")`, hits the early return, and no POST is made; Settings paints "stream" optimistically, then reverts to "aux" on the next pane open. The user cannot switch back to Stream without a full reload of the module, and the failure is silent (no toast, no 4xx).
- **fix**: Hydrate the output target on `hydrate()` (read `GET /api/soundboard/output` and set `state.output = tagOf(sinkOf(d.target))`), or drop the speculative `tag === state.output` early-return and rely on the server's read-back/XOR. Also have Settings update `PF.panels.soundboard` rather than keeping a second `state.out`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-bug-2 — `setDeepvqeStrength` / `setAmbientNrLevel` persist the UNCLAMPED value while applying clamped
- **severity**: medium
- **concern**: bug
- **location**: pulseforge/main.py:1300-1304 and pulseforge/main.py:1346-1350
- **evidence**: `setDeepvqeStrength`: `self._mic_chain.set_deepvqe(strength=max(0.0, min(1.0, strength)))` then `...["strength"] = strength` (raw, unclamped). `setAmbientNrLevel`: `self._mic_chain.set_ambient_nr(level=max(0.0, min(1.0, level)))` then `...["level"] = level` (raw). Compare `setMicVolume` (main.py:1195-1200) which clamps once and stores the clamped value.
- **why**: A malformed/out-of-range write (e.g. `POST /api/mic/deepvqe/strength?strength=5`) applies 1.0 to the DSP but stores 5.0. `GET /api/mic/settings` then returns `int(5.0*100)=500` (main.py:1474) and `int(level*100)` for ambient NR (main.py:1482), so the UI rehydrates an impossible 500% value and `set_deepvqe` re-clamps on the next write. The write and the read-back disagree.
- **fix**: Persist the clamped variable, e.g. `strength = max(0.0, min(1.0, strength))` once, then use it for both the chain call and the config key (same for `level`).
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-bug-3 — `POST /api/soundboard/clip/trim` returns `{"status":"ok"}` with no write when the backend is absent
- **severity**: medium
- **concern**: bug
- **location**: pulseforge/backend/web_server.py:1236-1261
- **evidence**: `sb = self._soundboard_backend(bridge)` then `if sb is not None and kind == "clip": ...` / `elif sb is not None and kind == "mix": ...`; there is no `if sb is None: raise`. If `sb is None` and `kind == "clip"`/`"mix"`, no branch runs, `applied` stays `None`, and the route falls through to `result = {"status": "ok"}; return result`. Contrast `POST /api/soundboard/mix/trim` which guards: `if sb is None: raise Exception("Soundboard backend unavailable")` (web_server.py:1660-1663).
- **why**: A faked success: the editor believes the trim was applied, the read-back shows the old value, and no error is surfaced. This is the same "silent fallback" class the file's own P3 comments forbid.
- **fix**: Add `if sb is None: raise Exception("Soundboard backend unavailable")` at the top of the route (before any branch).
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-bug-4 — `POST /api/soundboard/clip/trim` writes the single-clip trim unconditionally, before subject dispatch
- **severity**: medium
- **concern**: bug
- **location**: pulseforge/backend/web_server.py:1224-1238
- **evidence**: The route reads `start`/`end`, then immediately `bridge.setClipTrim(start, end)` (web_server.py:1227) *before* `kind` is even parsed (line 1237) and before the `kind == "clip"` / `"mix"` branches. The block's own contract comment states subject dispatch is "ONLY on `kind`" (web_server.py:1034-1039, and `_apply_edit_doc` "never a silent cross-subject write", 1057-1059).
- **why**: A `kind=mix` request also mutates the currently loaded single clip's trim whenever a single clip exists, i.e. a mix-scoped gesture can silently change single-clip state. Cross-subject writes are precisely what the P3 rules forbid.
- **fix**: Move `bridge.setClipTrim(...)` into the `kind == "clip"` (or the no-kind legacy) branch only; never call it when `kind` is an explicit subject other than `clip`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-bug-5 — "Don't ask again" for tab delete has two conflicting homes: config vs localStorage
- **severity**: medium
- **concern**: bug
- **location**: pulseforge/web/js/panels/soundboard.js:121-125,1074-1088 vs pulseforge/backend/soundboard.py:1080,1313-1318 and pulseforge/main.py:1869-1877
- **evidence**: The backend persists the flag (`self.delete_confirm_disabled = bool(data.get("delete_confirm_disabled", False))`, soundboard.py:1080; `set_delete_confirm_disabled` writes config, 1316-1318) and main.py exposes QML slots `getSoundboardDeleteConfirmDisabled`/`setSoundboardDeleteConfirmDisabled` (main.py:1869-1877). The web panel instead uses its own store: `var ASK_KEY = "pf-ui-sb-confirm";` with `localStorage.setItem(ASK_KEY, ...)` (soundboard.js:124-125, 1084-1088), and its own comment admits "the backend keeps `delete_confirm_disabled` in soundboard.json but exposes no route for it" (soundboard.js:121-124).
- **why**: Two independent sources of truth for one preference. There is no HTTP route for the backend flag, so QML and the web panel can disagree; a user who ticks "Don't ask again" in QML still gets the prompt in the web UI and vice versa.
- **fix**: Add `GET/POST /api/settings/soundboard-delete-confirm` (or reuse `/api/settings/...`) that reads/writes `get_delete_confirm_disabled`, and have soundboard.js read/write that instead of `localStorage[ASK_KEY]`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-bug-6 — Output / main-mix state is duplicated in two web modules and the server never nudges on change
- **severity**: medium
- **concern**: bug
- **location**: pulseforge/backend/web_server.py:1348-1368 (routes) with pulseforge/web/js/panels/soundboard.js:133-134,968-1013 and pulseforge/web/js/shell/settings.js:64-82,459-489
- **evidence**: `POST /api/soundboard/output` and `POST /api/soundboard/main-mix` return the new value but call no `broadcast_type(...)`/`_nudge_*` (web_server.py:1348-1368); the only writes that broadcast are `/api/mic/` (`server.broadcast_type("mic")`, web_server.py:609-610) plus the soundboard slots/tabs/editor nudges. Meanwhile two renderers each keep their own copy: `soundboard.state.output` / `soundboard.state.mix` (soundboard.js:133-134) and `settings.state.out` / `settings.state.mix` (settings.js:73-75).
- **why**: With the main window and the pop-out open at once, changing the output bus or main mix in one window leaves the other's painted state stale until it is reopened (Settings only rehydrates on pane open via `scheduleLoad`, settings.js:634-645). This is the same cross-surface drift the `slots`/`tabs`/`mic` nudges exist to prevent.
- **fix**: Call `server.broadcast_type("soundboard-out")`/`("mix")` (or reuse `"slots"`) after successful output/main-mix writes, and subscribe both modules to re-read `GET /api/soundboard/output`.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-bug-7 — `api_smoke.py` leaves the entire write surface and most of the bridge surface unguarded
- **severity**: medium
- **concern**: bug
- **location**: tools/api_smoke.py:76-77,114-121,168-196
- **evidence**: The live route list is derived only from GET-shaped guards: `ROUTE_RE = re.compile(r'path\s*==\s*"(/api/[^"]+)"\s*and\s+method\s*==\s*"GET"')` (api_smoke.py:76). The static guard only scans soundboard slots: `CALL_RE = re.compile(r"self\._soundboard\.([A-Za-z_]\w*)\s*\(")` against `soundboard.py` (api_smoke.py:77,168-196). It does not inspect `web_server.py`'s `bridge.<method>()` calls (87 distinct calls) against `main.py`, nor `getattr(sb, "...")` feature-detection names, nor mic/mixer/devices/config routes.
- **why**: Every POST/PUT route (e.g. `/api/edit/state`, `/api/clip/export`, `/api/mixer/route`, all `/api/mic/*` writes, `/api/settings/*`) is outside both checks; so are payload/param-name mismatches, response-shape drift, and round-trip write-then-read correctness. The original `is_recording_enabled` class of bug is covered only for `self._soundboard.*` slots, not for `bridge.*` slots (e.g. a renamed `getEqPresets` would 500 with no guard) nor for the many `getattr(sb, ...)` lookups.
- **fix**: Extend `api_smoke.py`: (a) parse POST routes too and, for each, assert the declared params match the handler's `params.get` keys; (b) scan `web_server.py` `bridge\.(\w+)\(` and `getattr\(sb,\s*"(\w+)"` and assert each exists in main.py/soundboard.py; (c) add a small in-process handler round-trip test that writes a value then reads it back.
- **gate_risk**: medium (extending the guard can surface currently-passing latent issues)
- **needs_runtime**: no
- **status**: open

### PF-bug-8 — `/api/soundboard/master-volume` treats the value `1` (1%) as fraction `1.0` (100%)
- **severity**: low
- **concern**: bug
- **location**: pulseforge/backend/web_server.py:1633-1639
- **evidence**: `raw = params.get("volume", params.get("value", "100")); value = float(raw); volume = value / 100.0 if value > 1.0 else value`. The UI sends integer percentages (`setMasterVolume`: `n = Math.max(0, Math.min(100, Math.round(n)))`, then `postR(..., { value: n })`, soundboard.js:1024-1029).
- **why**: A user dragging the master volume to its lowest non-zero position (1) gets 100% volume instead of 1%. The percent/fraction heuristic is ambiguous exactly at the boundary.
- **fix**: Pick one wire unit. Since the UI already sends 0–100, always divide by 100 (and clamp), or send an explicit fraction from the client and remove the `> 1.0` guess.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-bug-9 — Scalar routes have no input validation; bad params become 500s leaking `str(e)`
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/web_server.py:1123-1125 (and 2188, 2208, 2242, 1636, ...)
- **evidence**: `page = int(params.get("page", 0)); index = int(params.get("index", 0))` (soundboard play, web_server.py:1123-1125) and `volume = float(params.get("volume", params.get("value", 1.0)))` (web_server.py:2188) are unguarded. `_handle_api` converts any exception to `self._send_json(500, {"error": str(e)})` (web_server.py:622-623).
- **why**: `POST /api/soundboard/play?page=x` (or a missing/garbage numeric) returns HTTP 500 with the raw Python exception text instead of a 400; the client's `write` treats it as a generic failure. Many such routes exist.
- **fix**: Validate/coerce query numbers in one helper (`_int(params, key, default)`, `_float(...)`) that raises a dedicated 400 (`_BadRequest`) mapped in `_handle_api`, and never echo raw exception strings.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-bug-10 — Window live-apply hardcodes the host control port 8790 while `/api/host/open-file` honours the configured port
- **severity**: low
- **concern**: bug
- **location**: pulseforge/backend/web_server.py:721-736 vs pulseforge/backend/web_server.py:1525-1534
- **evidence**: `_apply_window_settings` uses `base = "http://127.0.0.1:8790"` and then `urllib.request.urlopen("%s/window?%s" % (base, q), timeout=1.0).read()` wrapped in `except Exception: pass` (web_server.py:727-736). The open-file route instead resolves the port: `ctrl = getattr(bridge, "_host_control_port", None); cp = ctrl or (cfg2.get("host", {}) or {}).get("control_port") or 8790` (web_server.py:1529-1531) and `ui_host.py` itself supports `--control-port N` (ui_host.py:840-842).
- **why**: Two conflicting sources of truth for the same address. When the host runs on a non-default control port, window toggles (ontop/remember) are persisted but never applied live, and the failure is swallowed by the bare `except`.
- **fix**: Give `_apply_window_settings` the same port resolution as the open-file route (read `_host_control_port`/config), or route the apply through a shared `_host_control_url()` helper.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-bug-11 — Web subscribes to WS push types the server never broadcasts ("apps", "preset")
- **severity**: low
- **concern**: bug
- **location**: pulseforge/web/js/shell/strips.js:142 and pulseforge/web/js/panels/mic.js:540-541 vs pulseforge/backend/web_server.py:331-341,402,416,448
- **evidence**: `if (msg && msg.type === "apps") { try { refreshApps(); } catch (e) {} }` (strips.js:142); `if (msg.type === "preset") { try { loadPresetsW(); } catch (e) {} }` (mic.js:541). The server's only `broadcast_type` callers are `"slots"`, `"tabs"`, `"editor"` (web_server.py:352,364,379) and `"mic"` (web_server.py:610); the VU loop emits `"vu"`, `"spectrum"`, `"soundboard"` (web_server.py:402,416,448). No code path emits `"apps"` or `"preset"`.
- **why**: Dead subscriptions: the cross-surface refresh for app routing labels and EQ presets never fires. Those surfaces only update via the explicit same-window calls (routing.js calls `st.refreshApps()`; preset load calls `loadPresetsW()`), so a change made in another window stays stale.
- **fix**: Either emit `broadcast_type("apps")` from the app-router refresh path and `broadcast_type("preset")` after `eq/preset/save|load`, or remove the dead subscription handlers so they do not imply a working sync.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-bug-12 — `/api/clip/gain` route exists but no client on the web path calls it (dead/duplicate gain path)
- **severity**: low
- **concern**: bug
- **location**: pulseforge/backend/web_server.py:1873-1908
- **evidence**: The route `if path == "/api/clip/gain" and method == "POST":` is implemented (P1 comment at web_server.py:1873-1879), but a repo-wide search of `pulseforge/web/js/**` for `/api/clip/gain` returns nothing; the editor writes gain through `POST /api/edit/state` (`doc.gain`), whose `_apply_edit_doc` calls `sb.set_clip_gain`/`set_multi_clip_gain` (web_server.py:1053-1074).
- **why**: A second, untested route to set the same value; any future divergence (clamping, read-back shape) will not be exercised, and the gate's GET-only smoke never touches it.
- **fix**: Either route the editor's gain commit through it and cover it in the smoke guard, or delete the route to keep a single gain path.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-bug-13 — `/api/host/open-file` documents a 504 timeout but returns 200 with `error:"timeout"`
- **severity**: low
- **concern**: bug
- **location**: pulseforge/backend/web_server.py:1516-1517 vs 1535-1551
- **evidence**: The frozen-shape comment says `timeout -> {"ok":false,"available":true,"error":"timeout"}  504` (web_server.py:1516), but the handler proxies the host's response and returns it verbatim: on timeout it falls into `except Exception:` or the host's 200 body, returning `{"ok": False, "available": True, "error": "timeout"}` with HTTP 200 (web_server.py:1535-1551). `ui_host.py` times out first (DIALOG_TIMEOUT = 120.0, ui_host.py:62) while web_server waits 124.0 (web_server.py:1537).
- **why**: A client keying off the HTTP status (e.g. a retry on 504) sees a success status for a failed dialog. The documented and actual contracts disagree.
- **fix**: Detect the `error == "timeout"` payload and send it with `self._send_json(504, ...)`, or update the comment to match the actual 200 behaviour.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-bug-14 — Command-palette "Audition" never stops recording and "Publish clip" ignores conflicts/mix state
- **severity**: low
- **concern**: bug
- **location**: pulseforge/web/js/shell/palette.js:125-136
- **evidence**: `function audition() { post("/api/soundboard/channel/start", { channel: "game" }); toast("Auditioning: Game", "info"); }` — no `/api/soundboard/channel/stop`, no error handling (palette.js:125-128). `function publish() { ... post("/api/soundboard/clip/publish", { name, overwrite: "false" }); ... if (r && r.ok) toast("Published ...") }` ignores the response's `conflict` field and always uses the single-clip publish even when a mix is the loaded subject (palette.js:129-136).
- **why**: "Audition" leaves a channel recorder running with no UI to stop it (the capture pane's All-off is the only stop). "Publish clip" reports success on HTTP 200 even when the backend returned `{path:null, conflict:{...}}` (the server's own conflict shape, web_server.py:1316-1323).
- **fix**: Stop the audition (call `/api/soundboard/channel/stop`) or document it as a toggle; in `publish()` inspect `d.path`/`d.conflict` and choose `mix/publish` vs `clip/publish` by the loaded subject.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-bug-15 — Tab count is capped only in the UI; `POST /api/soundboard/tab/add` has no server-side maximum
- **severity**: low
- **concern**: bug
- **location**: pulseforge/backend/web_server.py:1570-1574 and pulseforge/backend/soundboard.py:1196-1205
- **evidence**: `add_tab` appends unconditionally: "No backend cap — the UI enforces its own 16-tab display limit." (soundboard.py:1199-1205). The route `POST /api/soundboard/tab/add` simply calls `bridge.addSoundboardTab()` and returns (web_server.py:1570-1574). The only 16-cap is client-side: `if (pageCount() >= MAX_PAGES) { err("Page limit reached (16)"); ... }` with `MAX_PAGES = 16` (soundboard.js:1041,111; popout identical at soundboard-popout.js:534).
- **why**: Any non-UI caller (or a replayed request) can grow the board past the 16-page contract the UI, the onboarding layout, and the counts rail assume; the guard is not enforced where the state actually lives.
- **fix**: Enforce `MAX_TABS = 16` in `SoundboardBackend.add_tab` (return the current last index or raise a named refusal) and have the route report it, keeping the UI check as an early hint.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open
