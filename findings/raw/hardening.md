# Hardening — bug/robustness scout findings

Read-only scout pass over the Python backend (subprocess handling, resource
lifecycle, thread-safety, and the HTTP surface). Ranked by severity, capped at 15.

### PF-hardening-1 — Web control API binds all interfaces, CORS `*`, no auth
- **severity**: critical
- **concern**: hardening
- **location**: pulseforge/backend/web_server.py:224
- **evidence**: `def __init__(self, bridge, port: int = 8765, host: str = "0.0.0.0"):` and the bind at web_server.py:274-276 `ThreadingHTTPServer((self._host, self._port), handler)`. Callers never override the host: `main.py:2355 web_server = WebServer(bridge, port=web_port)` and `launch.py:183 web_server = WebServer(bridge, port=web_port)`. Every response also carries `self.send_header("Access-Control-Allow-Origin", "*")` (web_server.py:630, 660). There is no token/auth check anywhere in `_route_api` (web_server.py:1108-2418).
- **why**: The panel is meant to be a localhost tool (the host loads `http://127.0.0.1:8765/`, ui_host.py:58), but the server listens on every NIC. Any host on the LAN can drive the mixer (change/mute audio), enumerate the filesystem (`/api/fs/dirs`), load arbitrary audio files (`/api/clip/load`), change the sound folder, and (see PF-hardening-2) overwrite files — with no credentials. The wildcard CORS header additionally lets any web page in any browser on the machine script the API.
- **fix**: Default `host` to `"127.0.0.1"` (keep an explicit opt-in for a LAN mode), and drop or narrow the `Access-Control-Allow-Origin: *` header on the API routes.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-hardening-2 — Arbitrary file overwrite via clip load path + export mode=overwrite
- **severity**: high
- **concern**: hardening
- **location**: pulseforge/backend/soundboard.py:2707
- **evidence**: `POST /api/clip/load?path=<abs>` sets the editor clip straight from an attacker-supplied path: web_server.py:1811-1820 `raw_path = params.get("path")` … `abspath = os.path.expanduser(raw_path)` … `loader(abspath)` (only an audio extension is required). `load_sound_file` then records it as `clip.source_path = str(path)` (soundboard.py:2666). `POST /api/clip/export?mode=overwrite` with no mix loaded calls `overwrite_source_file()` (web_server.py:2003-2011), which writes back over that path: soundboard.py:2707-2710 `source_path = getattr(clip, "source_path", "") … src = Path(source_path)` and soundboard.py:2737 `os.replace(tmp_out, str(src))`.
- **why**: An unsolicited request can replace the contents of any existing file the process can write whose extension is in `SUPPORTED_FILE_EXTS` (`.mp3/.wav/.ogg/.flac/.opus`) anywhere on disk — not just under the sound folder. With PF-hardening-1 the trigger needs no local access.
- **fix**: Confine load/export-overwrite to files inside the configured sound folder (resolve and verify `Path(src).parent` is under `get_sound_folder()`), or require an explicit confirmation token for the overwrite path.
- **gate_risk**: medium
- **needs_runtime**: no
- **status**: open

### PF-hardening-3 — config.save_config is non-atomic and called from HTTP threads
- **severity**: high
- **concern**: hardening
- **location**: pulseforge/backend/config.py:103
- **evidence**: `def save_config(config): ensure_dirs(); with open(CONFIG_FILE, "w") as f: json.dump(config, f, indent=2)` — an in-place truncating write with no temp file and no lock. It is invoked synchronously from request handlers (e.g. web_server.py:1453 `config.save_config(cfg)`, 1505) which run on `ThreadingHTTPServer` worker threads, concurrently with UI-thread saves. On the read side, `load_config` swallows a parse failure and silently returns defaults: config.py:94-99 `except (json.JSONDecodeError, IOError): pass` then rebuilds `DEFAULT_CONFIG` and saves it.
- **why**: Two overlapping writers can interleave into a truncated/invalid `config.json`; the next `load_config` then reads no error but *silently discards every user setting* (devices, mic, window, UI) and rewrites defaults. A crash mid-write produces the same loss.
- **fix**: Write to a temp file in `CONFIG_DIR` and `os.replace()` it over `CONFIG_FILE`, and guard `save_config`/`load_config` with a module-level `threading.Lock`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-hardening-4 — SoundboardBackend has no lock; shared state raced across HTTP, VU and Qt threads
- **severity**: high
- **concern**: hardening
- **location**: pulseforge/backend/soundboard.py:1018
- **evidence**: `SoundboardBackend.__init__` creates `self._preview_procs: list = []`, `self._recorders: dict[str, ChannelRecorder] = {}`, `self._current_clip`, `self._multi_clip`, `self.pages` (soundboard.py:1018-1030) with no lock (the only `threading.Lock()` at 282 belongs to `ClipSessionStore`). These are mutated by `ThreadingHTTPServer` handlers (web_server.py routes) and read/mutated by the ~30fps VU thread via `playing_state()` → `_reap()` (web_server.py:425, soundboard.py:1358-1378), while `_save_config()` iterates `self.pages` (soundboard.py:1150) as `add_tab()` appends to it (soundboard.py:1202). `play_sound` appends to `slot._procs` (soundboard.py:1396) exactly while `_reap` reassigns `slot._procs = [p for p in slot._procs …]` (soundboard.py:1367).
- **why**: Lost appends can orphan a `pw-play` handle so Stop-all/UI never silences that slot; `for page in self.pages` during a concurrent append can raise "list changed size during iteration" and 500 the save; `_current_clip`/`_multi_clip` swaps race with readers.
- **fix**: Add a single `threading.RLock` to `SoundboardBackend` and take it around mutations of `pages`, `_current_clip`, `_multi_clip`, `_recorders`, `_preview_procs`, `_clip_procs` and inside `_save_config`/`_reap`.
- **gate_risk**: medium
- **needs_runtime**: no
- **status**: open

### PF-hardening-5 — `_edit_revs` grows unbounded on client-controlled subject ids
- **severity**: medium
- **concern**: hardening
- **location**: pulseforge/backend/web_server.py:1009
- **evidence**: `key = "%s:%s" % (kind, sid)` is stored permanently on every accepted write: web_server.py:1009-1022 `key = "%s:%s" % (kind, sid) … self._edit_revs[key] = new_rev`. `sid = str((subject or {}).get("id", "") or "")` comes straight from the request body (web_server.py:1000), and only `kind` is validated (`mix`/`clip`). There is no eviction for `_edit_revs` (unlike `_edit_ops`, capped at 256 via `_edit_ops_max`, web_server.py:1028).
- **why**: A client can loop `POST /api/edit/state` with a fresh `subject.id` each time (e.g. while a clip is loaded so `_apply_edit_doc` writes), adding a permanent dict entry per request — unbounded memory growth in a long-running daemon.
- **fix**: Cap `_edit_revs` like `_edit_ops` (LRU/OrderedDict bounded to a few hundred keys), or key revision state by stored session id only.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-hardening-6 — `add_tab` has no backend cap; HTTP can append tabs forever
- **severity**: medium
- **concern**: hardening
- **location**: pulseforge/backend/soundboard.py:1196
- **evidence**: soundboard.py:1196-1205 `def add_tab(self) -> int: """… No backend cap — the UI enforces its own 16-tab display limit.""" … self.pages.append([SoundSlot() for _ in range(self.SLOTS_PER_TAB)]); self.tab_names.append(...)`. `POST /api/soundboard/tab/add` calls it with no bound: web_server.py:1570-1574 `index = bridge.addSoundboardTab()`.
- **why**: Each call permanently adds a page (9 `SoundSlot`s) and a name, and `_save_config` rewrites the whole growing JSON. A loop over the HTTP route inflates memory and the on-disk soundboard config without limit.
- **fix**: Enforce a real backend `MAX_TABS` (e.g. 16) in `add_tab`, returning a refusal when the cap is reached.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-hardening-7 — NativeMicChain.start partial init leaves orphaned pw-cat processes
- **severity**: medium
- **concern**: hardening
- **location**: pulseforge/backend/native_chain.py:245
- **evidence**: `start()` returns early on failure without tearing down the processes already spawned: native_chain.py:242-245 `if self._capture_proc.poll() is not None: … print("capture retry failed") ; return` leaves the playback `pw-cat --playback` (spawned at 207) alive, and native_chain.py:248-250 `if self._playback_proc.poll() is not None: … return` leaves the live capture `pw-cat --record` alive. `self._running` is still False and `self._thread` is never started, so no future `stop()` is scheduled by the caller. The header write at native_chain.py:215 `self._playback_proc.stdin.write(header)` is also unguarded — a dead playback child raises `BrokenPipeError` out of `start()`, again orphaning the capture process.
- **why**: A transient PipeWire/device failure leaves a stray pw-cat holding a `pulseforge.mic.processed` node (or the mic capture) that no manager tracks; the next start/cleanup fights it, and the mic node may appear "half alive".
- **fix**: Wrap the whole bring-up in try/except; on any early return kill both `self._capture_proc` and `self._playback_proc` (and close their pipes). Guard `_write_wav_header` against `BrokenPipeError`.
- **gate_risk**: low
- **needs_runtime**: yes
- **status**: open

### PF-hardening-8 — ffmpeg decode in load_sound_file has no timeout and no size cap
- **severity**: medium
- **concern**: hardening
- **location**: pulseforge/backend/soundboard.py:2644
- **evidence**: `result = subprocess.run(cmd, capture_output=True)` runs ffmpeg with no `timeout=` and buffers the entire decoded stream in `result.stdout`. The docstring is explicit: soundboard.py:2628-2629 "no length cap, so multi-minute files load whole", then `samples = np.frombuffer(result.stdout, dtype=np.float32)` (soundboard.py:2649) pins it in memory. This is reachable from `POST /api/clip/load?path=` (web_server.py:1818-1819). Other ffmpeg calls in the same file do set a timeout (e.g. soundboard.py:2847 `subprocess.run(cmd, capture_output=True, text=True, timeout=10)`).
- **why**: A crafted or merely very long input makes the handling worker thread block indefinitely (ffmpeg never returns → the request thread hangs, and repeated requests exhaust `ThreadingHTTPServer`), and a large file can exhaust memory since the whole decode is held at once.
- **fix**: Pass `timeout=` to the ffmpeg `subprocess.run` and cap the decoded output (reject clips beyond a max duration/size), mirroring the other ffmpeg call sites.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-hardening-9 — cleanup_orphans can kill untracked-but-legitimate processes
- **severity**: medium
- **concern**: hardening
- **location**: pulseforge/backend/process_manager.py:205
- **evidence**: `cleanup_orphans()` pgrep's broad patterns and SIGKILLs anything whose PID is not in `tracked_pids` (process_manager.py:205-237, `tracked_pids = {mp.pid for mp in self._processes.values() …}`). But several subsystems spawn `pw-cat`/`pw-play` directly and never register with `ProcessManager`: VU `MonitorProcess` uses raw `subprocess.Popen` (vu_meter.py:76-90) despite its docstring claiming "Processes are tracked by the ProcessManager under category vu:<sink>" (vu_meter.py:6); `ChannelRecorder` likewise (soundboard.py:825-839); soundboard playback/preview use raw `subprocess.Popen` (soundboard.py:1391, 2580, 3080); `NativeMicChain` manages its own handles (native_chain.py:186, 207). `cleanup_orphans()` is called during startup graph setup (main.py:226) and `stop()` calls it at main.py:203 *before* `_cleanup_soundboard()` (main.py:206).
- **why**: Any of those legitimately running processes are "untracked" to the manager, so the pattern match kills them. A second instance starting (`_setup_audio_graph` → cleanup_orphans) will SIGTERM/SIGKILL the first instance's VU monitors, channel recorders and soundboard playback; the class contract (tracked-vs-orphan) is simply wrong.
- **fix**: Register the VU monitors, channel recorders and playback/preview children with `ProcessManager` (or scope `cleanup_orphans` to only match this instance's own PID tree), so "untracked" genuinely means orphaned.
- **gate_risk**: medium
- **needs_runtime**: yes
- **status**: open

### PF-hardening-10 — VU poll loop swallows every callback/read failure
- **severity**: medium
- **concern**: hardening
- **location**: pulseforge/backend/vu_meter.py:238
- **evidence**: `_poll_loop` wraps each callback in a bare swallow: vu_meter.py:237-241 `for cb in self._callbacks[node_id]: try: cb(peak) except Exception: pass`. The audio read loop does the same: vu_meter.py:153-154 `except Exception: break` (silently abandons the monitor), and `_redirect_to_monitor` returns False on any exception (vu_meter.py:133-134). These are the `S110`/`BLE001` hits the broad lint reports.
- **why**: A callback that raises (or a monitor whose read path throws) fails silently — the meter/spectrum simply freezes with no log, making "the mic VU is dead" undiagnosable and hiding real regressions. The pattern also appears across the codebase (`make lint-broad` reports 66 `S110` + 172 `BLE001`).
- **fix**: Log the exception (once per node/backoff) instead of `pass` in the callback loop, and log the reason before `break` in `_read_audio`; keep returning failure but surface it.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-hardening-11 — WebSocket frame reader has no maximum payload size
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/web_server.py:160
- **evidence**: `_recv_frame` trusts the declared length: web_server.py:160-179 `elif payload_len == 127: ext = self._recv_exact(8); payload_len = struct.unpack(">Q", ext)[0]` then `payload = self._recv_exact(payload_len)` with no upper bound. `_recv_exact` accumulates the whole frame in a `bytearray` (web_server.py:203-214).
- **why**: A connected client (the socket is reachable per PF-hardening-1) can declare and stream an arbitrarily large frame; the server buffers it entirely in memory before decoding, an inexpensive memory-exhaustion vector on a long-lived daemon.
- **fix**: Reject frames whose `payload_len` exceeds a small cap (e.g. 64 KiB) by closing the connection, since clients are push-only and never legitimately send large messages.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-hardening-12 — `get_peak_vu()` mutates shared peak on every read
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/native_chain.py:855
- **evidence**: `def get_peak_vu(self) -> float: … with self._peak_lock: peak = self._peak; self._peak = peak * 0.95; return _linear_to_vu(peak)`. It is polled by two independent ~30fps readers: `main.py:506 vu = self._mic_chain.get_peak_vu()` and `web_server.py:491 data["mic"] = float(self._bridge._mic_chain.get_peak_vu())`.
- **why**: A getter that decays the value it reads applies the 0.95 ballistics once per reader per frame, so with both surfaces live the displayed mic level decays roughly twice as fast, and the two surfaces disagree. It also writes `_peak`, which the DSP loop concurrently overwrites (native_chain.py:614-615) under the same lock, so ballistic decay is nondeterministic.
- **fix**: Compute decay in the processing loop (or a dedicated timer) and make `get_peak_vu()` a pure read of the last computed display value.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-hardening-13 — `_deep_merge` shares nested default dicts with DEFAULT_CONFIG
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/config.py:149
- **evidence**: `def _deep_merge(base, override): result = base.copy()` is a shallow copy; a nested key that is absent from `override` keeps the *same* dict object as `DEFAULT_CONFIG` (config.py:149-156). `load_config` then hands that result out (config.py:93), and handlers mutate it in place — e.g. web_server.py:1442 `w = cfg.setdefault("window", {})` and web_server.py:1484 `u = cfg.setdefault("ui", {})`.
- **why**: When a user's `config.json` is missing a section, writes through the merged config mutate the module-level `DEFAULT_CONFIG`. Every later `load_config` in the same process inherits the leaked mutation, and "reset to defaults" no longer returns shipped defaults.
- **fix**: Deep-copy in `_deep_merge` (e.g. `copy.deepcopy(base)`) so returned configs never alias `DEFAULT_CONFIG`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-hardening-14 — Invalid `# noqa` directive in deepvqe.py
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/deepvqe.py:82
- **evidence**: `import onnxruntime as ort  # noqa: local import — optional dependency`. Ruff flags it: `warning: Invalid '# noqa' directive on pulseforge/backend/deepvqe.py:82: expected a comma-separated list of codes (e.g. '# noqa: F401, F841').` The trailing prose is parsed as the code list.
- **why**: The directive is dead — it suppresses nothing, so a real violation on that line would still surface, and it keeps emitting a lint warning that masks other noise. It is also a `RUF100` (unused-noqa) candidate.
- **fix**: Use a valid form, e.g. `# noqa: PLC0415` (or drop the `# noqa` entirely and let the intentional local import stand), moving the rationale to a separate comment line.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-hardening-15 — Unvalidated numeric query params raise ValueError → HTTP 500
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/web_server.py:1120
- **evidence**: Routes parse integers straight from the query string with no guard, e.g. web_server.py:1120 `page = int(params.get("page", 0))`, 1125 `index = int(params.get("index", 0))`, 2142 `node_id = int(params.get("node_id", params.get("id", -1)))`, 2179 `sink_input_id = int(params.get("sinkInputId", …))`. A non-numeric value (e.g. `?page=abc`) raises `ValueError`, caught only by the generic handler `_handle_api` → `except Exception as e: self._send_json(500, {"error": str(e)})` (web_server.py:622-623). By contrast the string/float paths are guarded (`_coerce_scale`, `_truthy`, try/except around floats).
- **why**: Malformed input yields internal-error 500s (with the raw exception string echoed to the client) instead of a clean 400, and the inconsistency makes the API fragile to fuzz/typos.
- **fix**: Add a small `_int_param(params, key, default)` helper that returns 400 (or the default) on `TypeError/ValueError`, and use it for every `int(params.get(...))` call site.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open
