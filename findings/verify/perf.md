# Verification — performance workstream (adversarial)

Worktree: `/home/snow/.local/share/opencode/worktree/3746ed/fix-perf`
Branch `fix/perf` vs base `integrate/wave2` — commits `7080a70, b4798c9, 4620f60, 75fdc5e, 45291b2, 48c6254`.

Method: source audit of every diff hunk + my own independent fuzz/probe scripts
(`/tmp/opencode/verify_perf.py`, `/tmp/opencode/strips_harness.js`). None of the
author's tests were reused.

Environment note: `.venv` is `--system-site-packages`, and a *installed* copy of
`pulseforge` exists in `~/.local/lib/python3.14/site-packages`. Running a script
from `/tmp` without `PYTHONPATH=$PWD` silently imports the STALE installed copy
(no `_peak_from_bytes`). All commands below therefore pin `PYTHONPATH=$PWD`.

Gate / suite:
```
$ make gate          → ruff OK, static bridge OK, pytest 32 passed, eslint clean, qmllint clean, "gate passed"
$ .venv/bin/python -m pytest tests/test_perf_optimizations.py -q   → 6 passed
```

---

## PF-perf-3 — `_peak_from_bytes` (vu_meter.py) — **SUSPECT**

Numerically identical for **finite** samples; **diverges on non-finite input**,
which the finding's own docstring excludes ("for finite samples") but which the
old code handled differently and which is *reachable* on this path (the raw
`.monitor` bytes are not sanitized anywhere).

- Finite fuzz (20k buffers: sizes 0…49, magnitudes 1e-3…1e2, trailing partial
  bytes, both implicit channels): **0 divergences** vs
  `max(abs(s) for s in struct.unpack(...))`.
- Empty buffer → `0.0`; odd/non-multiple-of-4 length → trailing bytes dropped
  exactly like `data[:count*4]`. Both UPHELD.
- Endianness matches: `struct '<f'` == native `np.float32` on this x86-64 LE host.
- Lock/caller: `_read_audio` passes the whole `data`; `count=len(data)//4` reads
  the same first `count*4` bytes as before. OK.

Failing input (exact):
```
$ PYTHONPATH=$PWD .venv/bin/python -c "..."   (NaN not first)
[0.9, nan, 0.2]: old_peak=0.8999999761581421 old_vu=0.9873 | new_peak=nan new_vu=0.0000
[nan, 0.9, 0.2]: old_peak=nan               old_vu=0.0000 | new_peak=nan new_vu=0.0000
[0.9, 0.2, inf]: old_peak=inf               old_vu=0.0000 | new_peak=inf new_vu=0.0000
```
`np.abs(arr).max()` propagates NaN (numpy), whereas Python `max()` never lets a
later NaN displace the running max. `_linear_to_vu(nan)` returns `0.0` (the
`math.isfinite` guard IS intact and untouched), so a chunk containing one stray
NaN now blanks the meter (`vu=0.0`) where the old path kept the finite peak
(`vu=0.9873`). Not corruption — fails safe — but not "identical".

**Nit / candidate must-fix:** decide the intended non-finite policy for VU
(e.g. `np.nan_to_num(arr).max()`, or `np.fmax`/masked max) or document that a
non-finite sample blanks the chunk. Guard is present, so no crash/corruption.

---

## PF-perf-4 — `get_waveform` zero-copy + `_ordered_mono`/`_waveform_buckets` — **UPHELD**

- Ring fuzz (3000 trials, channels 1…3, capacities 5…200, forced multiple wraps,
  `num_peaks` 1…11) vs the old `_snapshot()`-based reference: **0 mismatches**.
- Non-frame-aligned offsets (mid-frame wrap point), 2000 trials: **0 mismatches**.
  Tail/head index math `(cap+start)*4:cap*4` + `0:write_pos*4` reproduces
  `bytes(mv[start*4:]) + bytes(mv[0:write_pos*4])` exactly, and any partial
  trailing frame is dropped identically (`usable = len//ch*ch`).
- **Lock covers the whole reduction.** Adversarial probe: monkeypatched
  `_waveform_buckets` attempts `self._lock.acquire(blocking=False)` while inside
  `get_waveform`; it FAILED to acquire (`reduction runs under self._lock`).
  The recorder writer `_write_bytes` runs under the same `self._lock`
  (`_capture_loop`), so there is **no torn read** — this is strictly safer than
  the old copy-out-then-reduce-outside-lock shape.
- Concurrent-writer stress (writer thread + 2000 `get_waveform` calls): no
  exceptions, no inconsistent values.
- Output is a fully materialised `list[dict[str,float]]`; no memoryview escapes
  the lock.

Perf caveat (not correctness): the lock is now held across the numpy reduction
(previously only across the 5.76 MB `bytes()` copy, reduction outside). Total
lock-hold may be comparable, but the "stalls `_write_bytes`" concern is not
strictly eliminated — it is traded for a different hold profile. Not a blocker.

---

## PF-perf-9 — `_broadcast` outside lock — **UPHELD**

- Blocking-send probe: with `send_text` blocked on an Event, a *second* thread
  successfully acquired `_ws_lock` (`client-set lock released during blocking
  send`). No global lock is held across `sendall`.
- Dead client is discarded, live retained: `UPHELD`.
- Mid-broadcast self-removal: no leak, no exception: `UPHELD`.
- Callers (`broadcast_type`, `_nudge_*`) have no atomicity requirement wrt
  client-set changes; a client removed after the snapshot may receive one extra
  frame (client discards / `send_text` closes) — harmless. A client added after
  the snapshot misses the frame, exactly as under the old lock. No caller relies
  on `_broadcast` being atomic with client-set mutation.
- Exception path unchanged from old (unexpected raise aborts remaining sends and
  skips the discard in both versions) — not a regression.

---

## PF-perf-10 — `playing_state` cache — **UPHELD**

- `force=False` reuses the cached object when clean; `force=True` (default)
  recomputes a fresh object every call; `_playing_dirty` forces recompute:
  all confirmed.
- Every writer marks dirty: `play_sound` (end), `stop_playback` (after clear),
  `preview_sound`, `stop_preview`; `stop_all_sounds` routes through
  `stop_playback`/`stop_preview`, so it marks dirty too. No mutation path found
  that fails to set the flag.
- Callers (grep, excluding tests): `web_server.py:469` `playing_state(force=force)`
  from the push loop; `web_server.py:1498` `playing_state()` (default `force=True`,
  fresh). No REST/UI route reads stale state.
- Forced ~1 s tick actually runs: `_sb_tick` increments once per `_vu_loop`
  iteration and `force=(_sb_tick % 30 == 0)`; loop sleeps 0.033 s → ~0.99 s,
  and the tick is reached whenever `_has_clients()`.
- Max staleness ≈ 1 s for a clip that ends **on its own** (demonstrated:
  after killing the proc with no dirty flag, `force=False` returns the stale
  "playing" list, forced call returns empty). This is the documented tradeoff and
  self-heals within ~1 s.

---

## PF-perf-11 — `strips.js` cached DOM — **UPHELD (with a must-fix nit)**

Harness: `/tmp/opencode/strips_harness.js` loads the real `strips.js` under a
minimal DOM stub and drives `applyVu`.
```
frames 1/2 querySelectorAll(.vf) calls: 1 then 1 (cache reused = true)
after fitMeters, extra .vf query: true
after silent DOM re-render: .vf queries=0, cache rebuilt=false
```
- Cache is built once, reused every frame (query count stays at 1). Good.
- Invalidated by `PF.shell.strips.fitMeters()` (`vuEls = null`). Good.
- **Structural changes are NOT all covered.** Invalidation happens ONLY in
  `fitMeters`. A re-render that swaps `#strips` nodes *without* calling
  `fitMeters` leaves the cache holding detached nodes and `step()` keeps mutating
  them (last line: no rebuild, no exception, meters silently freeze).
- Current codebase is nevertheless safe: the only re-render path is
  `renderStrips()`, which is idempotent (`if (host.querySelector(".strip")) return;`)
  and is called only from `init()`, immediately followed by `fitMeters()`.
  `refreshApps()/applyApps()` only rewrite `.apps` text (not used by the cache),
  and no other module touches `#strips` structure (grep). `meterKind()` reads the
  static `.fcLab` label ("STR"/"VOL"/"M"/"S"), which is never mutated, so the
  frozen `kind` is fine.
- `view.js` wires its own resize/ResizeObserver to `view.fitMeters` (not
  `strips.fitMeters`), so a window resize does not clear `vuEls` — harmless,
  because resize doesn't replace nodes; node refs stay valid.

**Nit / candidate must-fix:** add a connectivity guard (rebuild if
`bars.length === 0 || !bars[0].m.isConnected`, or clear on a re-render hook)
so a future re-render cannot silently freeze the meters.

---

## PF-perf-13 — `_compute_spectrum` vectorisation — **UPHELD (nit)**

- Adversarial exactness vs the original per-point loop: zeros, ones, constant
  negative, 1e30, 1e-30, empty, short, 200× random, 200× scaled
  (`×1e-20`/`×1e20`), 200× constant equal-value ⇒ **0 level divergences**.
  `sliding_window_view(db,3)[idx-1].mean(axis=1)` is bit-identical to `np.mean`
  over the same 3 contiguous float64 elements (sequential pairwise sum for n<8);
  the `words[0]`/`words[-1]` edges use `db[:2]` / `db[-2:]` exactly as the old
  `lo=max(0,idx-1)`, `hi=min(len-1,idx+1)`.
- All 64 `means` slots are always assigned (every idx ∈ [0, len-1] is either 0,
  len-1, or interior), so `np.empty` never leaks an uninitialised value.
- `length >= 3` is always true here (len(db)=1025); the fallback branch is dead
  but correct.

Nit (unreachable): with a NaN in the input, `db` is NaN and `np.clip(nan,...)`
propagates NaN, whereas the old Python `max(-60, min(6, nan))` yielded `1.0`
(64 divergences on a NaN input). The mic chain zeroes every non-finite block
(`if not np.all(np.isfinite(block)): block = np.zeros_like(block)`) *before* it
reaches `_spec_buffer`, and `_compute_spectrum` has no other caller, so this is
unreachable in production. Guard intact. Optional: use `np.nan_to_num`/
finite-aware clip for defence in depth.

---

## PF-perf-14 — multiband accumulator — **UPHELD (must-fix nit)**

- Bit-identity vs the old `out + y` path: 500 trials × magnitudes 0.01/0.3/10.0
  ⇒ **0 mismatches** (in-place f32 `+=` is elementwise-identical to f32 `+`).
- Inputs are not mutated: **0 input mutations**.
- Shape-change path (`480 → 240`) returns the correct shape.
- Aliasing of an *input* array: none — `np.empty_like(block)` is a fresh buffer;
  `x.split()` returns fresh arrays, so `copyto(out, y)`/`out += y` never write
  through `block`. The `copyto`-first plumbing is correct (`block` is never
  `_mix_buf` at the call site).

**Must-fix nit (API contract):** the returned accumulator is the shared
`self._mix_buf`, so it is overwritten by the next `process()` call:
```
returned buffer same object across calls: True; previous result mutated: True
```
The single production caller (`native_chain.py:618 block = self.mb_compressor.process(block)`)
consumes the result immediately and reassigns `block` before the next call, so
this is currently safe. But it is a behaviour change from the old code (which
returned a fresh array for a multi-band sum) and any future caller that retains
the result across blocks gets silently corrupted audio. Add a comment stating the
returned buffer is valid only until the next `process()`, or return `out.copy()`.

---

## Non-finite guards — intact

- `_linear_to_vu`: `if peak <= 0.0 or not math.isfinite(peak): return 0.0` — untouched.
- Native chain: all per-stage `if not np.all(np.isfinite(block)): block = np.zeros_like(block)`
  checks and the capture sanitizer are untouched by this diff (diff only touches
  `_compute_spectrum`'s resample tail).
- `_peak_from_bytes` has no guard of its own but its result feeds `_linear_to_vu`.

---

## Overall: **PASS-WITH-NITS**

No audio-corrupting or lock/race defect found. PF-4 (lock covers reduction),
PF-9, PF-10, PF-13 (finite), PF-14 (numeric identity, no input mutation) are
upheld; PF-11 works in the current codebase. Two real-but-scoped deviations:

Must-fix nits
1. **PF-perf-3** — non-finite divergence on a reachable path: a NaN in a monitor
   chunk now blanks the VU (0.0) instead of reporting the finite peak. Pick and
   document a non-finite policy.
2. **PF-perf-14** — returned buffer aliases `_mix_buf`; safe only because the
   sole caller consumes it immediately. Document the lifetime or copy.
3. **PF-perf-11** — cache is invalidated only via `fitMeters`; add a connectivity
   guard so a future re-render cannot silently freeze the meters.

Non-blocking
4. **PF-perf-13** — NaN input gives `nan` vs old `1.0` (unreachable; upstream
   sanitizer). Optional finite-aware clip.
5. PF-perf-4 lock-hold profile changed (correct, but not obviously lower
   contention than the old copy-out).

---

# Re-verification (pass 2)

Fixer commits `8fc2fcb` (PF-14), `7f7c169` (PF-3), `ac9472a` (PF-11),
`06c271f` (tests). Re-attacked the same three must-fix nits with independent
harnesses (`/tmp/opencode/verify_perf2.py`, `/tmp/opencode/strips_harness2.js`)
plus the pass-1 scripts re-run.

Environment: `.venv/bin/python` run **from the worktree with `PYTHONPATH=$PWD`**
(the stale installed `pulseforge` in `~/.local/...` shadows the worktree when a
script runs from `/tmp` — confirmed again).

Gate / suite:
```
$ make gate                                                        → gate passed (ruff, bridge, 34 pytest, eslint, qmllint)
$ .venv/bin/python -m pytest tests/test_perf_optimizations.py -q   → 8 passed
```

## Nit 1 — PF-perf-3 non-finite policy — **UPHELD**

New code: `finite = np.isfinite(arr); if not finite.any(): return 0.0;
return float(np.abs(arr[finite]).max())`.

- Finite identity: 20k-trial fuzz (sizes 0…49, magnitudes 1e-3…1e2, trailing
  partial bytes) vs old `struct.unpack` + generator `max` ⇒ **0 divergences**.
  Specials (signed zero, denormals, FLT_MAX) identical.
- Non-finite placements fuzzed (leading / middle / trailing / multiple / all,
  for NaN, +Inf, -Inf; 22 cases) ⇒ **0 violations** of the stated policy
  "max |finite|, 0.0 iff none finite". Deterministic and order-independent.
- End-to-end: `[0.9,nan,0.2]` → `0.9` (was `nan`→vu 0.0); leading non-finite
  robust; all-non-finite → `0.0` (still blank, same net VU as old). `+Inf` now
  correctly reads full-scale (`1.0`) instead of old `inf`→`_linear_to_vu`→0.0.
  Policy is sane and consistent.
- Performance: no Python loop (source check); still one vectorised reduction.
  `isfinite` adds a boolean pass + boolean-index copy, but measured
  `2.03 µs` vs the old struct path `33.94 µs` per 1024-sample chunk
  (20 000 iters) ⇒ ~16× faster. No hot-path regression.
- `_linear_to_vu` non-finite guard untouched.

## Nit 2 — PF-perf-14 caller-owned result — **UPHELD**

- `a = process(block_a); snap = a.copy(); b = process(block_b)`:
  `a is not b` ✓, `np.array_equal(a, snap)` ✓ (retained result NOT mutated),
  `a is not mb._mix_buf` ✓ (not the scratch). Shape-change path retains
  ownership too.
- Bit-identity to the old `out + y` path: 500 trials ⇒ **0 mismatches**.
- Inputs unmutated: **0**.
- Allocation win preserved: `np.copyto` count = 100 over 100 calls; `empty_like`
  = 1201 over 100 calls (≈12/call from the crossover-biquad internals, the
  `+1` being the one-time scratch) ⇒ scratch is genuinely reused. Per block the
  band sum is now **1 allocation (`out.copy()`)** vs the old **3 (`out + y`
  ×3)**: `out.copy()` did NOT undo the win, it caps it at one owned array.
  Peak per block is unchanged (14464 B), dominated by filter temps.

## Nit 3 — PF-perf-11 self-healing cache — **UPHELD**

New guard: `vuEls && vuEls.length > 0 && vuEls[0].m.isConnected !== false`.

- Cache reuse still holds (0 `querySelectorAll` calls on repeat frames).
- Silent re-render without `fitMeters` (old sentinel node detached,
  `isConnected===false`) ⇒ cache rebuilds and picks up the new nodes. No freeze.
- Node removal → empty DOM ⇒ rebuilds each frame (no crash), then re-populates
  correctly when nodes return.
- `fitMeters` still nulls the cache. `!== false` behaves correctly for the real
  boolean property.

Residual, non-blocking observations (not reachable in the current codebase):
1. The connectivity check is **sentinel-only** (`vuEls[0]`). If only a non-first
   meter were detached while the first stayed connected, those stale entries
   would not be rebuilt — a full `renderStrips` replaces the whole `#strips`
   subtree, so this does not occur today.
2. `isConnected !== false` **fails open** if the property is `undefined`
   (non-DOM/older stub). Every modern browser and jsdom define it as a real
   boolean, so this is theoretical.
3. While the DOM legitimately has zero meters, `querySelectorAll` re-runs each
   VU frame (`vuEls.length > 0` is false). Trivial cost, self-heals.

## Non-finite guards in native_chain.py — still intact

Source re-check after pass 2 (new commits did not touch `native_chain.py`):
sanitizer (`np.isfinite(_max)` / `np.nan_to_num` / `np.clip(..., -CAPTURE_CLAMP,
CAPTURE_CLAMP)` / `self._deepvqe.reset()`) all present, and **7** per-stage
`if not np.all(np.isfinite(block)): block = np.zeros_like(block)` guards remain.

Regression sweep: pass-1 scripts re-run — PF-perf-4 (0 mismatches, lock proven),
PF-perf-9, PF-perf-10, PF-perf-13 all still UPHELD.

## Pass-2 overall: **PASS**

All three prior must-fix nits are fixed and independently verified. The three
residual observations above are theoretical/defensive and not must-fix. No new
defect, no regression; gate and suites green.
