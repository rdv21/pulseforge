# Performance scout — raw findings

Scope: audio DSP loop (`dsp.py`, `native_chain.py`), mic chain / ONNX cadence,
VU polling (`vu_meter.py`), web push loop (`web_server.py`), QML Canvas repaint
(`VUMeter.qml`, `ParametricEQ.qml`, `SoundboardWindow.qml`), web panel
(`strips.js`, `eq-display.js`, `spectrum.js`), and soundboard ring-buffer I/O.

DSP config observed in the default mic chain (`native_chain.py:106-134`):
DeepVQE **disabled**, `ambient_nr` **enabled**, `hpf` **enabled**, `eq` **enabled**
(8 bands), `mb_compressor` **enabled**, `limiter` **enabled**. Audio block is 10 ms
(480 samples), so every "per block" cost below is multiplied ×100/s.

### PF-perf-1 — 20 per-sample Python IIR loops per 10 ms block in the real-time mic thread
- **severity**: high
- **concern**: perf
- **location**: pulseforge/backend/dsp.py:472 (also :281, :385, :785)
- **evidence**: `BiquadPeak._process_channel` and every other biquad use a pure-Python recursive loop: `for i in range(blen): y = ff[i] - a1 * y1 - a2 * y2; out[i] = y; y2 = y1; y1 = y`. `EQProcessor.process` runs all 8 (dsp.py:541-542 `for f in self._filters: block = f.process(block)`), and `MultibandCompressor` runs 12 more via `_LinkwitzRiley4.split` (dsp.py:805-808 `low = self._lp2.process(self._lp1.process(x)); high = self._hp2.process(self._hp1.process(x))`, ×3 crossovers). ≈20 × 480 ≈ 9,600 Python loop iterations per 10 ms block ≈ 960k iterations/s.
- **why**: These run on the single mic processing thread that also feeds `pw-cat` playback; the GIL-bound loops hold the interpreter and add per-block jitter that can turn into audible glitches/dropouts under load.
- **fix**: In `EQProcessor.process`, skip bands whose gain is effectively 0 (a peaking biquad with `gain_db==0` is bit-identical to unity, so this is safe) — the flat-EQ default then costs 0 loops instead of 8×480. Apply the same skip to `MultibandCompressor` when disabled. Do NOT attempt to parallelise the IIR recurrence; correctness depends on sample order.
- **gate_risk**: medium
- **needs_runtime**: no
- **status**: open

### PF-perf-2 — Always-on FFT noise reduction allocates ~15 float64 temporaries every 10 ms block
- **severity**: high
- **concern**: perf
- **location**: pulseforge/backend/dsp.py:717-752 (enabled at pulseforge/backend/native_chain.py:122)
- **evidence**: `self.ambient_nr = dsp.AmbientNoiseReduction(level=0.4, enabled=True)` yet `process` does `X = np.fft.rfft(self._inwin * self._win)` (float32→complex128), `mag = np.abs(X)`, `self._floor = np.where(mag < self._floor, ...)`, `sub = np.maximum(...)/np.maximum(...)`, `Y = X * self._gain_s`, `frame = np.fft.irfft(Y, n=self.N)`, `self._ola += frame * self._win`, `out = self._ola[:self.HOP] / np.maximum(self._wsum[:self.HOP], 1e-8)`, plus the `_ola`/`_wsum` slice shifts — each is a fresh allocation, all in float64.
- **why**: Two 1024-pt FFTs plus ~15 array allocs per 10 ms block (~1,500 allocs/s) execute in the audio thread by default, inflating CPU and GC/allocation jitter with no user-visible default need.
- **fix**: Preallocate scratch buffers (`out=` on `np.multiply`/`np.maximum`/`np.add`) and keep the accumulator math in float32 unless offline A/B shows a difference; or default `enabled=False` (the DeepVQE denoiser already covers that role) until the allocation churn is removed.
- **gate_risk**: medium
- **needs_runtime**: no
- **status**: open

### PF-perf-3 — VU monitor thread unpacks 1024 Python floats + generator `max()` per chunk
- **severity**: high
- **concern**: perf
- **location**: pulseforge/backend/vu_meter.py:150-151
- **evidence**: `samples = struct.unpack(f"{count}f", data[:count * 4])` then `peak = max(abs(s) for s in samples) if samples else 0.0`, where `chunk_size = 1024 * 4` (line 141). One monitor thread runs per sink; `RECORDABLE_CHANNELS` plus the master monitor means ~5 of these threads.
- **why**: Each chunk (≈21 ms of audio) materialises 1024 boxed Python floats and walks them in a generator — ~48k object ops/s per monitor, ~240k/s across monitors — all competing with the real-time mic thread for the GIL. This is the classic source of periodic mic-thread stalls.
- **fix**: `arr = np.frombuffer(data, dtype=np.float32); self._peak = _linear_to_vu(float(np.abs(arr).max()))`. Allocation-free and releases the GIL for the reduction.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-4 — Live-waveform timer copies the entire 15 s ring buffer under lock, 10×/s
- **severity**: high
- **concern**: perf
- **location**: pulseforge/backend/soundboard.py:882-900 (called by the QML timer at pulseforge/qml/SoundboardWindow.qml:323-336 via `get_waveform`, soundboard.py:1517-1522)
- **evidence**: `_snapshot` holds `self._lock` while doing `raw = bytes(mv[start * 4:(start + filled) * 4])` (or the wrapped two-slice variant); `SoundboardWindow.qml` runs `liveWaveformTimer { interval: 100; running: sbWindow.visible && !editorMode; ... liveWaveform = PulseForge.getChannelWaveform(selectedChannel) }`. The buffer is `SAMPLE_RATE * CHANNELS * BUFFER_SECONDS` = 1,440,000 float32 ≈ 5.76 MB (soundboard.py:33, 771-772).
- **why**: Up to 5.76 MB is copied and then reduced to 150 peaks on the UI thread 10×/s; the copy is held under the recorder lock, so it also stalls `_write_bytes` on that channel, risking capture-pipe back-pressure.
- **fix**: Compute the peak/RMS buckets directly from the `memoryview`/`bytearray` under the lock using numpy views (no `bytes()` copy), or cache the bucket peaks and recompute at a lower rate when the window is merely visible.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-5 — ParametricEQ runs a 60 fps repaint that recomputes a 2048-transcendental curve every frame
- **severity**: high
- **concern**: perf
- **location**: pulseforge/qml/components/ParametricEQ.qml:250-255 (paint at :392-399)
- **evidence**: `Timer { interval: 16; running: _smoothedSpectrum.length > 0; repeat: true; onTriggered: { _smoothSpectrum(); requestPaint(); } }`, and `onPaint` builds `numPoints = 256` points where each calls `eqResponse(f)` → `for (...) total += bellResponse(f, ...)` with `Math.log`/`Math.exp` over 8 bands.
- **why**: ~2,048 `log`/`exp` pairs per paint at 60 fps ≈ 120k transcendentals/s, plus two full Canvas path builds (fill + stroke) each frame, for as long as the smoothed spectrum array is non-empty — i.e. continuously while the mic EQ view is open.
- **fix**: Make the timer self-terminating like the web port (`eq-display.js` stops when `settling` is false): track a "converged" flag from `_smoothSpectrum` and stop the timer when no level changed by > epsilon; restart on `onSpectrumChanged`. Also cache `curvePoints` when `bands` is unchanged during a spectrum-only repaint.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-6 — Playback write toggles O_NONBLOCK with 3 syscalls per 10 ms block
- **severity**: medium
- **concern**: perf
- **location**: pulseforge/backend/native_chain.py:650-665
- **evidence**: inside the per-block loop: `import os` (650), `import fcntl` (654), `flags = fcntl.fcntl(fd, fcntl.F_GETFL)` (655), `fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)` (656), `os.write(fd, data_bytes)` (658), `fcntl.fcntl(fd, fcntl.F_SETFL, flags)` (665). It also creates `data_bytes = block.tobytes()` every block (651).
- **why**: 2 fcntl syscalls plus ~4 imports (module-cache lookups) per block = ~300 syscalls/s on the audio thread, each a scheduling-jitter opportunity; the flag dance is unnecessary per call.
- **fix**: `import os, fcntl` at module top and set `O_NONBLOCK` once right after the playback `Popen` (and in `_restart_playback`), leaving only `os.write` in the loop.
- **gate_risk**: low
- **needs_runtime**: yes (drop/restart behaviour)
- **status**: open

### PF-perf-7 — Sanitizer float64 copy + 7 per-stage `np.isfinite` full passes per block
- **severity**: medium
- **concern**: perf
- **location**: pulseforge/backend/native_chain.py:557-558 and 576-610
- **evidence**: `_raw = np.asarray(block, dtype=np.float64)` runs on every block, and after nearly every stage there is `if not np.all(np.isfinite(block)): block = np.zeros_like(block)` (lines 576, 581, 586, 592, 596, 604, 609).
- **why**: A float64 copy plus up to 7 full-array finiteness reductions per 10 ms block (~3,400 element scans/block) for a guard that almost never fires.
- **fix**: Keep the sanitizer but make the common path cheaper: `np.max(np.abs(block))` (already computed for the clamp at :531) can serve as a single finite+clamp check in float32, and the per-stage `isfinite` scans are redundant if the snapshot clamp + a single end-of-chain check are kept.
- **gate_risk**: medium (a NaN guard must remain — removing it can let one bad block poison the whole chain)
- **needs_runtime**: no
- **status**: open

### PF-perf-8 — VUMeter Canvas repaints unconditionally at 30 fps and rebuilds its gradient every paint
- **severity**: medium
- **concern**: perf
- **location**: pulseforge/qml/components/VUMeter.qml:26-52 (paint at :90)
- **evidence**: `Timer { interval: 33; running: true; repeat: true; onTriggered: { ... vu.requestPaint(); } }` fires every tick regardless of whether `peak`/`holdPeak`/`clip` changed; `onPaint` calls `var grad = ctx.createLinearGradient(0, h, 0, 0)` (line 90) and adds 6 colour stops each paint. `ChannelStrip.qml` instantiates a `VUMeter` per column (:193, :239).
- **why**: With 6–7 meters this is ~210 full Canvas repaints and 210 gradient allocations per second even when the level is static (silence, paused channel).
- **fix**: Only call `requestPaint()` when the tick actually changed `peak`, `holdPeak`, or `clip` (compare against cached previous values); build the gradient once per width/height change and reuse it.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-9 — `_broadcast` holds the global WebSocket lock across blocking `sendall`
- **severity**: medium
- **concern**: perf
- **location**: pulseforge/backend/web_server.py:321-329 (send in :63-75)
- **evidence**: `with self._ws_lock: for client in self._ws_clients: if not client.send_text(message): ...` and `send_text` performs `with self._send_lock: self._sock.sendall(frame)`.
- **why**: A single slow/back-pressured browser tab blocks `sendall` while holding `_ws_lock`, stalling the whole 30 fps VU push thread and every other client's frames — visible as a frozen meter for all clients.
- **fix**: Copy the client set under `_ws_lock`, release it, then send outside the lock; collect and `discard` failures afterwards. Keep per-connection `_send_lock`, or better, drop to non-blocking sends.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-10 — Soundboard playing-state is reaped and walked at 30 fps even while idle
- **severity**: medium
- **concern**: perf
- **location**: pulseforge/backend/web_server.py:423-425 (via soundboard.py:1358-1378 and 3109-3121)
- **evidence**: every `_vu_loop` iteration runs `self._push_soundboard_state(force=(self._sb_tick % 30 == 0))`, which calls `sb.playing_state()` → `_reap()` walking `for page in self.pages: for slot in page: ... p.poll()` plus `get_playing_slots()` walking all pages/slots again.
- **why**: ~810 slot iterations + `poll()` syscalls per second plus repeated list allocations (`slot._procs = [...]`, playing list), every second of every session, even when no sound has played for hours.
- **fix**: Track a dirty flag set on `play_sound`/`stop_playback`/`stop_preview`, and only compute `playing_state()` when dirty or on the existing forced 1 s tick; otherwise reuse the last computed list.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-11 — Web meter rAF loop re-queries the DOM for every element every frame
- **severity**: medium
- **concern**: perf
- **location**: pulseforge/web/js/shell/strips.js:447-474
- **evidence**: `step()` calls `var bars = meterEls();` each frame, where `meterEls()` does `document.querySelectorAll(".strip .vf[data-vu]")` + `Array.prototype.slice`, then per bar does `m.closest(".strip")`, `m.parentNode.querySelector(".peak")`, `m.parentNode.querySelector(".clipLed")`.
- **why**: At up to 60 fps while any meter is converging this is repeated selector/layout work on 12 meter elements; `closest`/`querySelector` walks the tree and can force style resolution, causing main-thread jank on slow machines.
- **fix**: Build a cached list of `{fill, peak, led, stripCh, kind}` once on init/`fitMeters`, then in `step()` only mutate `style.height/bottom` and `classList`. Refresh the cache on DOM changes only.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-12 — VU push serialises JSON and reads the poller map every frame, even with no clients
- **severity**: low
- **concern**: perf
- **location**: pulseforge/backend/web_server.py:398-402 (collection at :458-491)
- **evidence**: `vu_data = self._collect_vu(); msg = json.dumps({"type": "vu", "data": vu_data}); self._broadcast(msg)` runs unconditionally each 33 ms; `_collect_vu` reads `self._bridge._vu_poller._monitors` directly with no lock (`monitors = self._bridge._vu_poller._monitors` at :468 and :477).
- **why**: With zero WebSocket clients this is pure wasted dict building + JSON serialisation at 30 fps; the unlocked dict access also races with `VUMeterPoller._start_monitor`/`remove_callback` mutating the same map from other threads.
- **fix**: Skip `_collect_vu`/`json.dumps` when `not self._has_clients()` (the spectrum path already guards this way); snapshot `_monitors` under a lock or expose a thread-safe accessor on `VUMeterPoller`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-13 — `_compute_spectrum` builds 64 dicts + numpy reductions in a Python loop
- **severity**: low
- **concern**: perf
- **location**: pulseforge/backend/native_chain.py:81-90
- **evidence**: `for i in range(num_points): idx = _SPEC_BIN_IDX[i]; lo = max(0, idx - 1); hi = min(len(db) - 1, idx + 1); level = float(np.mean(db[lo:hi + 1])); ... points.append({"freq": float(_LOG_FREQS[i]), "level": level})`.
- **why**: 64 small numpy `mean` calls (each paying numpy call overhead on a 3-element slice) plus 64 dict allocations every `HOP_SIZE` (=3072 samples, ~64 ms) on the audio thread.
- **fix**: Vectorise with `np.add.reduceat`/`np.interp` over the precomputed `_SPEC_BIN_IDX` and build the list once with a comprehension; avoids per-point numpy dispatch.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-14 — MultibandCompressor allocates a list and one new array per band sum, per block
- **severity**: low
- **concern**: perf
- **location**: pulseforge/backend/dsp.py:850-863
- **evidence**: `bands = [] ... bands.append(low) ... out = None; for comp, band in zip(self._comps, bands): y = comp.process(band); out = y if out is None else out + y`.
- **why**: `out + y` allocates a fresh (480,) array for each of the 3 additional bands every 10 ms block (~300 allocs/s) plus the `bands` list churn.
- **fix**: Preallocate one accumulator array and `out += y` into it (CompressorProcessor already returns an internal buffer, but the sum allocates); or `np.add.reduce` over the band outputs.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-perf-15 — DeepVQE builds a stacked float32 array and Python dict per frame when enabled
- **severity**: low
- **concern**: perf
- **location**: pulseforge/backend/deepvqe.py:165-181
- **evidence**: `inp = np.stack([spec.real, spec.imag], axis=-1).astype(np.float32); inp = inp[None, None, ...]` then `feed = dict(self._state); feed["input"] = inp` and `self._state = {name: v for name, v in zip(self._state_names, outs[1:])}` per 480-sample call.
- **why**: Per-frame `np.stack` + `astype` (two allocations) plus a dict copy and a dict rebuild of the recurrent state; combined with ONNX inference at 10 ms cadence this eats budget and holds the GIL in the audio thread when the user enables the AI denoiser (disabled by default, so currently latent).
- **fix**: Preallocate the `[1,1,513,2]` input buffer and write real/imag with `.real`/`.imag` views into it (no `stack`/`astype`); cache the `feed` dict and mutate `feed["input"]`/state entries in place.
- **gate_risk**: low
- **needs_runtime**: yes (needs the ONNX model / audio to verify)
- **status**: open
