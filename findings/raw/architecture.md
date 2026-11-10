# Architecture / analysis — PulseForge

Scout: read-only structural pass over `pulseforge/backend/*`, `pulseforge/main.py`,
`pulseforge/ui_host.py`, `pulseforge/web/js/**`, `pulseforge/qml/**`, plus the
packaging files (`Makefile`, `pyproject.toml`). Concern: architecture / analysis
(module map, the three bridge surfaces, dead/orphaned artifacts, coupling,
layering).

---

### PF-architecture-1 — Installed entry point + wrapper still launch the retired QML UI, not the default host
- **severity**: critical
- **concern**: analysis
- **location**: pyproject.toml:31 (`pulseforge = "pulseforge.main:main"`), Makefile:54 (`exec python3 -u -m pulseforge.main "$$@"`)
- **evidence**: The P7 cutover makes the QtWebEngine host the default: `pulseforge.sh:89` execs `python3 -m pulseforge.launch`, and `launch.py:86` returns `"host"` by default. But the two *install* paths bypass that selector: `pyproject.toml:31` maps the console script to `pulseforge.main:main` (the QML path) and Makefile:54 writes a `/usr/bin/pulseforge` wrapper that runs `-m pulseforge.main` directly. `launch.py:8-11` states the QML path is "retired from the launch path".
- **why**: A `pip install .` or `make install` produces an executable that starts the retired QML UI instead of the web-host UI; the user-visible app differs by install method, and every QML-vs-web drift bug is exposed only on installed copies. The repo's own launcher (`pulseforge.sh`, not installed) is the only path that reaches the host.
- **fix**: Point both install surfaces at the selector: `pyproject.toml` → `pulseforge = "pulseforge.launch:main"` and `pulseforge-gui` likewise; Makefile:54 → `exec python3 -u -m pulseforge.launch "$$@"`.
- **gate_risk**: none (neither file is exercised by `make gate`)
- **needs_runtime**: no
- **status**: open

### PF-architecture-2 — `make install` omits `ui_host.py` and copies `web/` non-recursively, so a system install cannot render the UI
- **severity**: critical
- **concern**: analysis
- **location**: Makefile:38-53
- **evidence**: The default host entry point is `pulseforge/ui_host.py` (`launch.py:149` `from pulseforge.ui_host import main as host_main`), but the install target copies `main.py`, `Icon.png`, `backend/*.py`, QML and `launch.py` (Makefile:39-49) and **never copies `ui_host.py`**. Line 48 is `install -m644 $(PKG_DIR)/web/* $(DESTDIR)$(PYTHON_SITE)/pulseforge/web/` — a bare glob with no `-d`, so `web/css/`, `web/js/` and `web/img/` (directories) are omitted/error (`install: omitting directory '…/web/css'`); only `index.html` reaches the target. `web_server.py:233` then serves `pulseforge/web` (`self._web_dir = Path(__file__).parent.parent / "web"`), which would 404 every `css/*` and `js/*` referenced by `index.html`.
- **why**: Even after finding PF-architecture-1, a system install would crash on `import pulseforge.ui_host` (missing module) or, if pointed at launch, serve an `index.html` with no CSS/JS. This is the concrete mechanism behind the TODO's "stale system install" note (TODO.md:68-72).
- **fix**: Add `install -m644 $(PKG_DIR)/ui_host.py $(DESTDIR)$(PYTHON_SITE)/pulseforge/`; replace line 48 with `cp -r $(PKG_DIR)/web/. $(DESTDIR)$(PYTHON_SITE)/pulseforge/web/` (or `install -d` each subdir + per-glob install).
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-architecture-3 — `package-data` targets `pulseforge.web`, which is no longer a package, and its globs never match the JS/CSS
- **severity**: high
- **concern**: analysis
- **location**: pyproject.toml:42-43
- **evidence**: `"pulseforge.web" = ["*.html", "*.js", "*.css", "*.vrmanifest"]`. `pulseforge/web/__init__.py` was deleted in commit `dca7393` ("chore… delete app.js/style.css/manifest"), so `pulseforge.web` is no longer an importable package and `[tool.setuptools.packages.find] include=["pulseforge*"]` will not pick up a package-less data dir. Moreover every real script lives in a *subdirectory* (`pulseforge/web/js/**`, `pulseforge/web/css/**`) — the top-level globs match none of them. `.vrmanifest` corresponds to `pulseforge/web/manifest.vrmanifest`, also deleted in `dca7393`.
- **why**: Any wheel/sdist or `pip install .` ships `index.html` with no JS/CSS (the same breakage as PF-architecture-2, but via the modern packaging path), and `package-data` silently no-ops, so it is not caught until a user installs.
- **fix**: Add `pulseforge/web/__init__.py` back (or use `package-dir`/`data-files`), and set recursive globs: `"pulseforge.web" = ["index.html", "css/*.css", "js/**/*.js", "img/*"]`; drop the dead `.vrmanifest`.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-architecture-4 — Two complete UI stacks (QML and web) drive the one bridge, and the retired one is still built/installed
- **severity**: high
- **concern**: analysis
- **location**: pulseforge/qml/Main.qml, pulseforge/qml/SoundboardWindow.qml:1, pulseforge/qml/MicSettingsWindow.qml:1 vs pulseforge/web/js/panels/soundboard.js:1, pulseforge/web/js/editors/mic-settings.js:1
- **evidence**: The bridge (`PulseForgeBridge`, `main.py:43`) exposes 115 `@Slot`s to QML; the same state is re-implemented as a full web stack: `SoundboardWindow.qml` (2154 lines) vs `web/js/panels/soundboard.js` (1780) + `soundboard-popout.js` (1112); `MicSettingsWindow.qml` (758) vs `web/js/editors/mic-settings.js` (955) + `panels/mic.js` (629). `launch.py:8-11` declares QML "retired from the launch path, not deleted", yet Makefile:40-47 still installs it and the QML entry point is still the default entry point (PF-architecture-1).
- **why**: Every DSP/state change must be made twice or the two UIs diverge; the QML tree is ~5k LOC of parallel presentation kept alive by packaging, inflating the surface where a "fixed in web, stale in QML" bug can hide.
- **fix**: Pick a direction and make it explicit: either delete/stop-installing the QML tree and mark the bridge QML-only slots dead, or keep it but add a single shared state module the web and QML both read. At minimum, remove the QML tree from the install target so installed apps have one UI.
- **gate_risk**: medium (`qmllint` iterates `pulseforge/qml/**`; removing files must update `Makefile:qml-lint`)
- **needs_runtime**: no
- **status**: open

### PF-architecture-5 — Backend reaches into UI-bridge and soundboard privates (layering inversion)
- **severity**: high
- **concern**: analysis
- **location**: pulseforge/backend/web_server.py:466-491, 698, 914-915, 1529
- **evidence**: `web_server.py` (backend) reads the UI bridge's internals directly: `self._bridge._group_sink_ids` (466,475), `self._bridge._vu_poller._monitors` (468,477), `self._bridge._config` (481,1428,1439,1469,1481), `self._bridge._mic_chain` (412,491). It also mutates model internals: `sb._multi_clip = clip` / `sb._current_clip = None` (914-915). The design comment at 1642-1644 admits it: "These use the SoundboardBackend directly (main.py's bridge has no QML-slot equivalents for them yet); private access matches the same pattern already used above for `_bridge._vu_poller / _bridge._config`."
- **why**: The backend (a module that is supposed to be import-safe and headless — see `backend/__init__.py`) is coupled to the Qt bridge's attribute layout. Any rename/refactor of `_vu_poller`, `_group_sink_ids` or `_config` silently breaks the web API (AttributeError swallowed by the `except Exception: pass` at 492), and `_collect_vu` will report all-zero VU with no error. Setting `sb._multi_clip` from two threads is also a data race on the editor's current subject.
- **fix**: Introduce explicit read methods on the bridge/backend (`bridge.get_vu_snapshot()`, `sb.set_editor_subject(clip)`) and have `web_server` call those instead of touching `_`-prefixed fields; stop swallowing the exception in `_collect_vu`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-architecture-6 — The static bridge guard misses the largest drift surface: `web_server.py → main.py` slots
- **severity**: high
- **concern**: analysis
- **location**: tools/api_smoke.py:168-196
- **evidence**: `run_static_guard` scans only `main.py`'s `self._soundboard.<name>(` calls against `soundboard.py` defs (`CALL_RE`, README lines 29-33). `web_server.py` calls bridge slots **by name** — 87 `bridge.<method>()` call sites (e.g. `bridge.getSoundboardSlots(page)` at web_server.py:1121, `bridge.playSound(...)` 1126, `bridge.setDeepvqeStrength(...)` 2273). Renaming/removing any of those slots in `main.py` would break the route, and nothing static catches it; the live `make smoke` sweep that would is *not* part of `make gate` (`make gate` runs only `smoke-static`, Makefile:11-13,124-126).
- **why**: The guard exists precisely because "a build regression silently DELETED a method" (api_smoke.py:5-12); the identical class of bug on the 87 web→bridge calls is unguarded in CI.
- **fix**: Extend `run_static_guard` to also parse `bridge\.([A-Za-z_]\w*)\(` from `web_server.py` and assert each name is a `def` in `main.py` (accounting for the deliberate `getattr` fallbacks at 1267/1624).
- **gate_risk**: low (adds a check; must not false-positive on `getattr` paths)
- **needs_runtime**: no
- **status**: open

### PF-architecture-7 — `config.json` has three concurrent, unlocked, non-atomic writers
- **severity**: medium
- **concern**: analysis
- **location**: pulseforge/backend/config.py:103-106; writers at pulseforge/backend/web_server.py:1453,1505 and pulseforge/ui_host.py:1403 and pulseforge/main.py:1067 (many)
- **evidence**: `save_config` is `with open(CONFIG_FILE, "w") as f: json.dump(config, f, indent=2)` — no lock, no temp-file+rename. It is called from three different execution contexts: web HTTP handler threads (`web_server.py:1453` window settings, `1505` ui-state), the Qt bridge's timers/slots (`main.py` ~40 calls), and the host Qt thread (`ui_host.py:1403` `_maybe_save_geometry`). These run read-modify-write on overlapping dicts (`window`, `ui`, `devices`, `groups`).
- **why**: A `json.dump` interrupted by a concurrent `open(...,"w")` yields a truncated/empty config.json, which `load_config` silently swallows (config.py:94) and resets to auto-detected defaults — losing device routing and mic/EQ/window settings. Interleaved writes also lose updates (read-modify-write race).
- **fix**: Make `save_config`/`save_routing` atomic (write to `CONFIG_FILE.with_suffix(".tmp")` then `os.replace`) and guard with a module-level `threading.Lock`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-architecture-8 — Host control-port is configurable but two callers hardcode 8790, and the config key it reads is never written
- **severity**: medium
- **concern**: analysis
- **location**: pulseforge/backend/web_server.py:727-734, 1528-1531; pulseforge/ui_host.py:1414
- **evidence**: `ui_host` exposes `--control-port` (ui_host.py:1414, default `DEFAULT_CONTROL_PORT = 8790`). `_apply_window_settings` hardcodes `base = "http://127.0.0.1:8790"` (web_server.py:727) and posts live window changes there regardless of the running host's actual port, with the failure swallowed (`except Exception: pass`, 735-736). The open-file route tries harder — `ctrl = getattr(bridge, "_host_control_port", None)` (1529) — but `grep -rn "_host_control_port" pulseforge` shows the attribute is **never assigned anywhere**, so it always falls through to `(cfg2.get("host", {}) or {}).get("control_port") or 8790` (1531), and `config.DEFAULT_CONFIG` has no `"host"` key (config.py:11-73), so that too is always 8790.
- **why**: Launching the host with a non-default `--control-port` (needed to run two instances, which `launch.py:161-172` explicitly supports via a port-keyed lock) silently breaks live window-setting application and the native file dialog proxy — they talk to a stale port and no-op.
- **fix**: Stamp the real port on the bridge at startup (`bridge._host_control_port = args.control_port` in `ui_host.run`) and have both web_server callers read it; or add `host.control_port` to `DEFAULT_CONFIG` and set it in the host.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-architecture-9 — Pop-out tab routing is implemented twice (inline `index.html` script and `panels/soundboard.js`)
- **severity**: medium
- **concern**: analysis
- **location**: pulseforge/web/index.html (inline `FOUNDATION SHELL` script, `paint`/`surface`/`go`) vs pulseforge/web/js/panels/soundboard.js:473-508
- **evidence**: The inline script at the tail of `index.html` owns `.pftab` clicks, sets `html[data-pfview]`, the `#sb`/`#clip` hash and calls `PF.soundboardPopout.mount` / `PF.editors.clip.open` (index.html, near `<script>` after boot). `panels/soundboard.js:473-508` reimplements the same `paintTabs`/`surfaceOf`/`setView` (paint same classes, set same hash, call same `mount`/`show`), explicitly "reusing that contract". Two copies of the tab state machine now exist.
- **why**: The two copies already differ (inline calls `clip.open()` for a real click; `soundboard.js:493` calls `clip.show()`), so the visible tab and the mounted surface can disagree depending on which path fired. A future tab/route change must be made in both or the pop-out desyncs.
- **fix**: Keep one owner — have `soundboard.js` delegate to the inline strip (or move the inline script into `panels/soundboard.js` and load it there), so `paint`/`surface` exist once.
- **gate_risk**: low (eslint only)
- **needs_runtime**: no
- **status**: open

### PF-architecture-10 — Mic slider→physical conversion tables are duplicated across the web panel, QML, and backend defaults
- **severity**: medium
- **concern**: analysis
- **location**: pulseforge/web/js/panels/mic.js:89-100 vs pulseforge/qml/MicSettingsWindow.qml / components/ProcessingCard.qml, and pulseforge/backend/native_chain.py defaults
- **evidence**: `mic.js` carries an explicit mapping table, e.g. `"/api/mic/gate/threshold": function (r) { return 30 * -1 - r * 0.5; }, /* 40 -> -50 dB */` (mic.js:90), `"/api/mic/gate/range": function (r) { return -(15 + r / 3); }` (91), `"/api/mic/hpf/freq": ... 30 + r * 2 // 30 -> 90 Hz` (95). The QML mic panel drives the same slots via `ProcessingCard` slider values (`MicSettingsWindow.qml:53` `gateCard.sliderValue = s.gate.threshold`), and `native_chain.py:119-134` hardcodes independent defaults (`BiquadHighPass(freq=90.0)`, `LimiterProcessor(ceiling_db=-1.0)`). The slider→dB formulas exist per-surface.
- **why**: The wire is already raw physical values (`/api/mic/...` posts dB/Hz), so each surface independently owns the inverse transform; the web "40 → −50 dB" and the QML slider can map differently, and a backend default change does not update either table.
- **fix**: Move the slider↔physical mapping into one shared JS module for the web and expose the same table to QML, or have the backend accept the slider percent and do the conversion once.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-architecture-11 — Soundboard slots/cache are re-fetched and re-hydrated by two web modules
- **severity**: medium
- **concern**: analysis
- **location**: pulseforge/web/js/panels/soundboard.js:846 (`loadSlots`) vs pulseforge/web/js/panels/soundboard-popout.js:1051 (`mount`)
- **evidence**: `soundboard.js` and `soundboard-popout.js` each talk to the same 26/20 `/api/soundboard/*` endpoints (`grep -c "api/soundboard"` → 26 and 20). `soundboard-popout.js:812` notes it "hydrates the wing's slot cache"; `soundboard.js:846 loadSlots` does the same fetch for the wing. The comments at soundboard.js:526 and 339 describe the "hidden-grid seam" where one instance's `state.slots` is not hydrated.
- **why**: Two modules independently fetch and cache the same board state; the code already documents stale-cache seams between them, and the `{"type":"slots"}` nudge (web_server.py:343) has to fan out to both caches to stay consistent.
- **fix**: Give the slot cache one owner (a shared `PF.core.models`/store slice) with a single `loadSlots`, and have both surfaces subscribe to it.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-architecture-12 — 26 of 115 bridge slots are unreachable from the live (web) UI and duplicate backend logic already in `web_server`
- **severity**: medium
- **concern**: analysis
- **location**: pulseforge/main.py:911-2193 (slots) vs pulseforge/backend/web_server.py:1108-2417
- **evidence**: Comparing the 115 `@Slot` defs in `main.py` against every `bridge.<name>(...)` call in `web_server.py` leaves 26 never referenced by the running UI, including `setSoundboardOutput`, `setSoundFolder`, `normalizeClip`, `setClipGain`, `getChannelWaveform`, `assignSound`, `openSoundFileDialog`, `resyncAudioGraph` (e.g. `main.py:1918 setSoundboardOutput`). Several have a *parallel* implementation in the web layer instead: `web_server.py:1348` writes the output target via `sb.set_output_target(...)`, and `web_server.py:1851` normalizes via the backend — not the bridge slot.
- **why**: The QML-facing slots survive only because the QML tree is still installed (PF-architecture-4). They are dead weight on the host path, and because both a bridge slot and a direct backend call exist for the same operation, a fix applied to one path silently misses the other.
- **fix**: Once PF-architecture-4 sets a direction, either delete the orphaned QML-only slots or route the web handlers through them so there is one implementation per operation.
- **gate_risk**: medium (deleting slots main.py/web_server still reference would fail; do the two together)
- **needs_runtime**: no
- **status**: open

### PF-architecture-13 — AI denoise ships in the UI but `onnxruntime` is not a declared dependency
- **severity**: medium
- **concern**: analysis
- **location**: pyproject.toml:24-28 vs pulseforge/backend/deepvqe.py:82-84
- **evidence**: `deepvqe.py:_load()` does `import onnxruntime as ort  # noqa: local import — optional dependency` and on failure sets `self._error = f"onnxruntime unavailable: {e}"` (83-84). `pyproject.toml` `dependencies` lists only `PySide6`, `numpy`, `Pillow` (24-28). The model file is shipped (`pulseforge/models/deepvqe.onnx`, tracked), and the web/QML UIs expose "AI Denoise" toggles (`/api/mic/deepvqe/*`, web_server.py:2263-2275).
- **why**: On a clean install the headline feature silently does nothing (graceful `_error`), with no packaging signal; the dependency mismatch is invisible until a user reports "denoise doesn't work".
- **fix**: Add `onnxruntime` (or `onnxruntime-gpu`) to an optional extra and to the runtime `dependencies`, and surface `_error` in the `/api/mic/deepvqe/status` payload the UI already reads.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-architecture-14 — Stale references to deleted files/trees (`pf-redesign/`, `web/app.js`, `manifest.vrmanifest`, empty `web/`)
- **severity**: low
- **concern**: analysis
- **location**: pulseforge/ui_host.py:9,184; pulseforge/launch.py:11; pulseforge/web_server.py:1512; pulseforge.sh:88; CHANGES.md:77,194,308; pulseforge/web_server.py:263
- **evidence**: `pf-redesign/spike/{run.py,spike3.py,spike_multi.py}` is cited as the design source (ui_host.py:9,184; launch.py:11; pulseforge.sh:88) but `pf-redesign/` does not exist in the tree. `CHANGES.md` documents `node --check pulseforge/web/app.js` though `app.js` was deleted in `dca7393`. `web_server.py:263` still maps `".vrmanifest": "application/json"` for a file (`web/manifest.vrmanifest`) deleted in the same commit. A repo-root `web/` directory exists but is empty (untracked; `git ls-files web` is empty).
- **why**: These mislead future readers/agents into chasing non-existent paths, and the empty `web/` dir is a trap for a glob (`web/*`) that expects content.
- **fix**: Update the comments to name real files (or drop the `pf-redesign` citations), delete the `app.js` lines in CHANGES.md, drop the `.vrmanifest` MIME entry, and remove the empty `web/` directory.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-architecture-15 — Supported audio extensions are defined in three places with no shared source
- **severity**: low
- **concern**: analysis
- **location**: pulseforge/backend/soundboard.py:50 (`AUDIO_EXTS`) and :2623 (`SUPPORTED_FILE_EXTS`); pulseforge/backend/web_server.py:833; pulseforge/ui_host.py:64 (`_DEFAULT_FILE_EXTS`)
- **evidence**: `soundboard.py` has both `AUDIO_EXTS = {".wav", ".mp3", ".ogg", ".flac", ".opus"}` (50) and `SUPPORTED_FILE_EXTS = (".mp3", ".wav", ".ogg", ".flac", ".opus")` (2623) — same set, two forms. `web_server.py:833` inlines the tuple again (`p.suffix.lower() not in (".wav", ".mp3", ".ogg", ".flac", ".opus")`). `ui_host.py:64` defines `_DEFAULT_FILE_EXTS` with a comment "kept in sync with SoundboardBackend.SUPPORTED_FILE_EXTS". Only `_open_clip_session`/the file-dialog path use the canonical one.
- **why**: Adding an extension (e.g. `.m4a`) requires editing four literals; the inlined `web_server.py:833` guard will reject a file the folder scanner (`AUDIO_EXTS`) accepts, so a sound can be listed but not opened in the editor.
- **fix**: Make `SoundboardBackend.SUPPORTED_FILE_EXTS` the single source and reference it at web_server.py:833 and ui_host.py:64 (the latter already attempts this via `supported_file_exts()`); collapse `AUDIO_EXTS` into it.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open
