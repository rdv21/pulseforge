# INBOX — triaged findings

Aggregated from `raw/*.md` after Wave 1 (103 findings). Fixers claim a row
by flipping `status` to `claimed:<agent>`; a finding is only closed when the gate
is green on its branch and a verifier has attacked it.

> Note: the `gate_risk` notes some visual/ux findings give mention "pixel goldens".
> There is no pixel-golden step in `make gate`; those rationales are overstated.

| ID | Sev | Concern | Location | Title | Status |
|---|---|---|---|---|---|
| PF-architecture-1 | critical | analysis | `pyproject.toml:31` | Installed entry point + wrapper still launch the retired QML UI, not the default host | open |
| PF-architecture-2 | critical | analysis | `Makefile:38-53` | `make install` omits `ui_host.py` and copies `web/` non-recursively, so a system install cannot render the UI | open |
| PF-deps-1 | critical | deps | `pyproject.toml:43` | pip wheel ships only `web/index.html`; all CSS/JS/IMG are dropped | open |
| PF-deps-2 | critical | deps | `pyproject.toml:40-44` | pip wheel omits the DeepVQE ONNX model; AI denoise silently off | open |
| PF-hardening-1 | critical | hardening | `pulseforge/backend/web_server.py:224` | Web control API binds all interfaces, CORS `*`, no auth | open |
| PF-architecture-3 | high | analysis | `pyproject.toml:42-43` | `package-data` targets `pulseforge.web`, which is no longer a package, and its globs never match the JS/CSS | open |
| PF-architecture-4 | high | analysis | `pulseforge/qml/Main.qml` | Two complete UI stacks (QML and web) drive the one bridge, and the retired one is still built/installed | open |
| PF-architecture-5 | high | analysis | `pulseforge/backend/web_server.py:466-491` | Backend reaches into UI-bridge and soundboard privates (layering inversion) | open |
| PF-architecture-6 | high | analysis | `tools/api_smoke.py:168-196` | The static bridge guard misses the largest drift surface: `web_server.py → main.py` slots | open |
| PF-bug-1 | high | bug | `pulseforge/web/js/panels/soundboard.js:133` | Soundboard output toggle silently no-ops because `state.output` is never hydrated | open |
| PF-deps-3 | high | bug | `Makefile:48` | `make install` errors out on the web directory (`omitting directory`) | open |
| PF-deps-4 | high | bug | `pyproject.toml:31` | installed entry points run the retired QML UI, not the default host launcher | open |
| PF-deps-6 | high | deps | `pyproject.toml:24-28` | onnxruntime and ffmpeg used at runtime but absent from declared dependencies | open |
| PF-deps-5 | high | hardening | `pulseforge/main.py:2238` | hard-coded absolute dev-machine path in shipped source | open |
| PF-hardening-2 | high | hardening | `pulseforge/backend/soundboard.py:2707` | Arbitrary file overwrite via clip load path + export mode=overwrite | open |
| PF-hardening-3 | high | hardening | `pulseforge/backend/config.py:103` | config.save_config is non-atomic and called from HTTP threads | open |
| PF-hardening-4 | high | hardening | `pulseforge/backend/soundboard.py:1018` | SoundboardBackend has no lock; shared state raced across HTTP, VU and Qt threads | open |
| PF-perf-1 | high | perf | `pulseforge/backend/dsp.py:472` | 20 per-sample Python IIR loops per 10 ms block in the real-time mic thread | open |
| PF-perf-2 | high | perf | `pulseforge/backend/dsp.py:717-752` | Always-on FFT noise reduction allocates ~15 float64 temporaries every 10 ms block | open |
| PF-perf-3 | high | perf | `pulseforge/backend/vu_meter.py:150-151` | VU monitor thread unpacks 1024 Python floats + generator `max()` per chunk | open |
| PF-perf-4 | high | perf | `pulseforge/backend/soundboard.py:882-900` | Live-waveform timer copies the entire 15 s ring buffer under lock, 10×/s | open |
| PF-perf-5 | high | perf | `pulseforge/qml/components/ParametricEQ.qml:250-255` | ParametricEQ runs a 60 fps repaint that recomputes a 2048-transcendental curve every frame | open |
| PF-ux-1 | high | ux | `pulseforge/web/js/editors/clip.js:2165` | Web Clip Editor "Discard…" is destructive and immediate; the ellipsis promises a confirmation that never comes | open |
| PF-ux-2 | high | ux | `pulseforge/web/js/panels/soundboard.js:405` | Web soundboard pads are pointer-only: keyboard users cannot play, assign, clear, or edit a slot | open |
| PF-ux-3 | high | ux | `pulseforge/web/js/panels/soundboard.js:1213` | Web confirmation modals neither trap focus nor close on Escape | open |
| PF-ux-4 | high | ux | `pulseforge/web/js/editors/clip.js:2131` | `role="button"` spans are focusable but Enter/Space do nothing (close ✕, pad ✎/✕) | open |
| PF-ux-5 | high | ux | `pulseforge/web/js/core/ws.js:35` | A dropped WebSocket is shown only as a red dot: no text, no screen-reader state change, no toast | open |
| PF-visual-1 | high | visual | `pulseforge/web/css/tokens.css:34` | Light theme leaves the accent tokens pastel, so accent text fails WCAG AA | open |
| PF-visual-2 | high | visual | `pulseforge/web/css/tokens.css:4` | `--txf` secondary text is below AA everywhere it is used | open |
| PF-visual-3 | high | visual | `pulseforge/qml/Main.qml:22` | QML desktop UI is a second, dark-only visual language that diverges from the web tokens | open |
| PF-architecture-10 | medium | analysis | `pulseforge/web/js/panels/mic.js:89-100 vs pulseforge/qml/MicSettingsWindow.qml / components/ProcessingCard.qml` | Mic slider→physical conversion tables are duplicated across the web panel, QML, and backend defaults | open |
| PF-architecture-11 | medium | analysis | `pulseforge/web/js/panels/soundboard.js:846` | Soundboard slots/cache are re-fetched and re-hydrated by two web modules | open |
| PF-architecture-12 | medium | analysis | `pulseforge/main.py:911-2193` | 26 of 115 bridge slots are unreachable from the live (web) UI and duplicate backend logic already in `web_server` | open |
| PF-architecture-13 | medium | analysis | `pyproject.toml:24-28 vs pulseforge/backend/deepvqe.py:82-84` | AI denoise ships in the UI but `onnxruntime` is not a declared dependency | open |
| PF-architecture-7 | medium | analysis | `pulseforge/backend/config.py:103-106` | `config.json` has three concurrent, unlocked, non-atomic writers | open |
| PF-architecture-8 | medium | analysis | `pulseforge/backend/web_server.py:727-734` | Host control-port is configurable but two callers hardcode 8790, and the config key it reads is never written | open |
| PF-architecture-9 | medium | analysis | `pulseforge/web/index.html` | Pop-out tab routing is implemented twice (inline `index.html` script and `panels/soundboard.js`) | open |
| PF-bug-2 | medium | bug | `pulseforge/main.py:1300-1304 and pulseforge/main.py:1346-1350` | `setDeepvqeStrength` / `setAmbientNrLevel` persist the UNCLAMPED value while applying clamped | open |
| PF-bug-3 | medium | bug | `pulseforge/backend/web_server.py:1236-1261` | `POST /api/soundboard/clip/trim` returns `{"status":"ok"}` with no write when the backend is absent | open |
| PF-bug-4 | medium | bug | `pulseforge/backend/web_server.py:1224-1238` | `POST /api/soundboard/clip/trim` writes the single-clip trim unconditionally, before subject dispatch | open |
| PF-bug-5 | medium | bug | `pulseforge/web/js/panels/soundboard.js:121-125` | "Don't ask again" for tab delete has two conflicting homes: config vs localStorage | open |
| PF-bug-6 | medium | bug | `pulseforge/backend/web_server.py:1348-1368` | Output / main-mix state is duplicated in two web modules and the server never nudges on change | open |
| PF-bug-7 | medium | bug | `tools/api_smoke.py:76-77` | `api_smoke.py` leaves the entire write surface and most of the bridge surface unguarded | open |
| PF-deps-7 | medium | deps | `pyproject.toml:24-28` | no upper bounds, no lockfile, no hashes for Python deps | open |
| PF-deps-8 | medium | deps | `pyproject.toml:43` | `pulseforge.web` package-data key is largely dead config | open |
| PF-deps-9 | medium | hardening | `Makefile:12` | Makefile resolves site-packages at parse time and ships a QML wrapper | open |
| PF-hardening-10 | medium | hardening | `pulseforge/backend/vu_meter.py:238` | VU poll loop swallows every callback/read failure | open |
| PF-hardening-5 | medium | hardening | `pulseforge/backend/web_server.py:1009` | `_edit_revs` grows unbounded on client-controlled subject ids | open |
| PF-hardening-6 | medium | hardening | `pulseforge/backend/soundboard.py:1196` | `add_tab` has no backend cap; HTTP can append tabs forever | open |
| PF-hardening-7 | medium | hardening | `pulseforge/backend/native_chain.py:245` | NativeMicChain.start partial init leaves orphaned pw-cat processes | open |
| PF-hardening-8 | medium | hardening | `pulseforge/backend/soundboard.py:2644` | ffmpeg decode in load_sound_file has no timeout and no size cap | open |
| PF-hardening-9 | medium | hardening | `pulseforge/backend/process_manager.py:205` | cleanup_orphans can kill untracked-but-legitimate processes | open |
| PF-perf-10 | medium | perf | `pulseforge/backend/web_server.py:423-425` | Soundboard playing-state is reaped and walked at 30 fps even while idle | open |
| PF-perf-11 | medium | perf | `pulseforge/web/js/shell/strips.js:447-474` | Web meter rAF loop re-queries the DOM for every element every frame | open |
| PF-perf-6 | medium | perf | `pulseforge/backend/native_chain.py:650-665` | Playback write toggles O_NONBLOCK with 3 syscalls per 10 ms block | open |
| PF-perf-7 | medium | perf | `pulseforge/backend/native_chain.py:557-558 and 576-610` | Sanitizer float64 copy + 7 per-stage `np.isfinite` full passes per block | open |
| PF-perf-8 | medium | perf | `pulseforge/qml/components/VUMeter.qml:26-52` | VUMeter Canvas repaints unconditionally at 30 fps and rebuilds its gradient every paint | open |
| PF-perf-9 | medium | perf | `pulseforge/backend/web_server.py:321-329` | `_broadcast` holds the global WebSocket lock across blocking `sendall` | open |
| PF-ux-10 | medium | ux | `pulseforge/qml/SoundboardWindow.qml:933` | QML is mouse-only: pads, tab chips, channel select, and strip toggles are bare MouseAreas with no focus/Keys/Accessible | open |
| PF-ux-11 | medium | ux | `pulseforge/web/js/panels/soundboard.js:915` | Web clear-slot (✕ on a pad) is destructive with no confirmation or undo | open |
| PF-ux-12 | medium | ux | `pulseforge/web/js/panels/soundboard.js:245` | Error copy is "…failed (network)" with no actionable next step | open |
| PF-ux-13 | medium | ux | `pulseforge/qml/SoundboardWindow.qml:979` | QML sliders POST on every `onMoved` tick while the web panel commits once on release (latency/parity gap) | open |
| PF-ux-6 | medium | ux | `pulseforge/qml/SoundboardWindow.qml:1942` | Terminology drift: the QML UI calls soundboard pages "tabs", the web panel calls them "pages" | open |
| PF-ux-7 | medium | ux | `pulseforge/web/index.html:114` | Same export action is named "Export" in the web editor but "Publish" in QML (and "Publish clip" in the palette) | open |
| PF-ux-8 | medium | ux | `pulseforge/web/index.html:28` | Plausible fixture values are rendered as if they were live (no loading/placeholder state) | open |
| PF-ux-9 | medium | ux | `pulseforge/qml/SoundboardWindow.qml:864` | QML destructive actions Clear-slot and Discard are immediate (no confirmation, no undo) | open |
| PF-visual-10 | medium | visual | `pulseforge/web/css/app.css:30` | Light theme leaves several filled controls white-on-white (no light override) | open |
| PF-visual-11 | medium | visual | `pulseforge/web/css/app.css:874` | Literal RGB copies of token colours do not follow the chosen accent | open |
| PF-visual-12 | medium | visual | `pulseforge/web/css/app.css:998` | `#popClip` re-declares the whole token set, a second source of truth | open |
| PF-visual-13 | medium | visual | `pulseforge/web/css/tokens.css:19` | Locked mixer geometry with `overflow:hidden` clips content on narrow windows | open |
| PF-visual-4 | medium | visual | `pulseforge/web/css/app.css:291` | EQ spectrum colour is a hardcoded green matching no token, and the "hot" zone hardcodes the default accent | open |
| PF-visual-5 | medium | visual | `pulseforge/web/js/mic/eq-display.js:224` | eq-display.js writes the same green inline, duplicating a CSS rule that was never shipped | open |
| PF-visual-6 | medium | visual | `pulseforge/qml/components/VUMeter.qml:18` | VU meter colours diverge from the web palette and even from the QML window background | open |
| PF-visual-7 | medium | visual | `pulseforge/qml/components/ChannelStrip.qml:199` | Channel strips re-tint the meter to a third green/yellow pair | open |
| PF-visual-8 | medium | visual | `pulseforge/qml/SoundboardWindow.qml:1350` | QML waveform/trim colours differ from the web clip editor for the same tool | open |
| PF-visual-9 | medium | visual | `pulseforge/qml/components/ChannelStrip.qml:45` | QML "stream green" and dim-text constants are inconsistent across files | open |
| PF-architecture-14 | low | analysis | `pulseforge/ui_host.py:9` | Stale references to deleted files/trees (`pf-redesign/`, `web/app.js`, `manifest.vrmanifest`, empty `web/`) | open |
| PF-architecture-15 | low | analysis | `pulseforge/backend/soundboard.py:50` | Supported audio extensions are defined in three places with no shared source | open |
| PF-bug-10 | low | bug | `pulseforge/backend/web_server.py:721-736 vs pulseforge/backend/web_server.py:1525-1534` | Window live-apply hardcodes the host control port 8790 while `/api/host/open-file` honours the configured port | open |
| PF-bug-11 | low | bug | `pulseforge/web/js/shell/strips.js:142 and pulseforge/web/js/panels/mic.js:540-541 vs pulseforge/backend/web_server.py:331-341` | Web subscribes to WS push types the server never broadcasts ("apps", "preset") | open |
| PF-bug-12 | low | bug | `pulseforge/backend/web_server.py:1873-1908` | `/api/clip/gain` route exists but no client on the web path calls it (dead/duplicate gain path) | open |
| PF-bug-13 | low | bug | `pulseforge/backend/web_server.py:1516-1517 vs 1535-1551` | `/api/host/open-file` documents a 504 timeout but returns 200 with `error:"timeout"` | open |
| PF-bug-14 | low | bug | `pulseforge/web/js/shell/palette.js:125-136` | Command-palette "Audition" never stops recording and "Publish clip" ignores conflicts/mix state | open |
| PF-bug-15 | low | bug | `pulseforge/backend/web_server.py:1570-1574 and pulseforge/backend/soundboard.py:1196-1205` | Tab count is capped only in the UI; `POST /api/soundboard/tab/add` has no server-side maximum | open |
| PF-bug-8 | low | bug | `pulseforge/backend/web_server.py:1633-1639` | `/api/soundboard/master-volume` treats the value `1` (1%) as fraction `1.0` (100%) | open |
| PF-deps-12 | low | deps | `pyproject.toml:10` | declared/dev/CI Python versions diverge (dev 3.14, tested 3.11 & 3.13) | open |
| PF-bug-9 | low | hardening | `pulseforge/backend/web_server.py:1123-1125` | Scalar routes have no input validation; bad params become 500s leaking `str(e)` | open |
| PF-deps-10 | low | hardening | `pulseforge.sh:88` | shipped source references a `pf-redesign/` tree that does not exist | open |
| PF-deps-11 | low | hardening | `eslint.config.mjs:17` | eslint config ignores a scratch file that does not exist | open |
| PF-deps-13 | low | hardening | `Makefile:146` | `web-lint` gate step assumes a pre-installed JS toolchain | open |
| PF-hardening-11 | low | hardening | `pulseforge/backend/web_server.py:160` | WebSocket frame reader has no maximum payload size | open |
| PF-hardening-12 | low | hardening | `pulseforge/backend/native_chain.py:855` | `get_peak_vu()` mutates shared peak on every read | open |
| PF-hardening-13 | low | hardening | `pulseforge/backend/config.py:149` | `_deep_merge` shares nested default dicts with DEFAULT_CONFIG | open |
| PF-hardening-14 | low | hardening | `pulseforge/backend/deepvqe.py:82` | Invalid `# noqa` directive in deepvqe.py | open |
| PF-hardening-15 | low | hardening | `pulseforge/backend/web_server.py:1120` | Unvalidated numeric query params raise ValueError → HTTP 500 | open |
| PF-perf-12 | low | perf | `pulseforge/backend/web_server.py:398-402` | VU push serialises JSON and reads the poller map every frame, even with no clients | open |
| PF-perf-13 | low | perf | `pulseforge/backend/native_chain.py:81-90` | `_compute_spectrum` builds 64 dicts + numpy reductions in a Python loop | open |
| PF-perf-14 | low | perf | `pulseforge/backend/dsp.py:850-863` | MultibandCompressor allocates a list and one new array per band sum, per block | open |
| PF-perf-15 | low | perf | `pulseforge/backend/deepvqe.py:165-181` | DeepVQE builds a stacked float32 array and Python dict per frame when enabled | open |
| PF-ux-14 | low | ux | `pulseforge/web/js/shell/toasts.js:11` | Error toasts auto-dismiss in 2.2 s regardless of message length; no dismiss/pause control | open |
| PF-ux-15 | low | ux | `pulseforge/web/index.html:102` | Disabled controls give no reason: web `#revert`, the 3-page-floor delete, and the QML Capture button | open |
| PF-visual-14 | low | visual | `pulseforge/qml/Main.qml:34` | QML layout is fully fixed-px with no UI scale, unlike the web panel | open |
| PF-visual-15 | low | visual | `pulseforge/web/css/app.css:67` | Stream meters omit the green→amber→red level convention | open |
