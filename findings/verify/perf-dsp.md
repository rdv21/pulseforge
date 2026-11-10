# Verification — DSP perf (`fix/perf-dsp`) — adversarial

Worktree: `/home/snow/.local/share/opencode/worktree/3746ed/fix-perf-dsp`
Branch `fix/perf-dsp` vs base `feature/ui-port`; single commit `ece2167`
("perf(dsp): skip unity EQ bands + preallocate FFT-NR scratch").
Scope: **PF-perf-1** (`BiquadPeak` unity-skip) and **PF-perf-2**
(`AmbientNoiseReduction` preallocated scratch).

Method: source audit of both diff hunks + my own independent harnesses
(`/tmp/opencode/perf-dsp/attack1*.py`, `attack2*.py`, `final_repro.py`). None of
the author's tests were reused as the comparison basis. The "legacy" side is the
**verbatim pre-commit module** (`git show ece2167~1:pulseforge/backend/dsp.py`
dumped to `/tmp/opencode/perf-dsp/base_dsp.py` and imported as `base_dsp`), not a
re-derived formula.

Environment note: run everything from the worktree with `PYTHONPATH=$PWD`;
`pulseforge` is also installed in site-packages and shadows the worktree
otherwise. numpy 2.5.4.

Gate / suite (no rule weakened — the commit touches only `dsp.py` and
`tests/test_perf_optimizations.py`; no import/Makefile/pyproject/ruff changes):
```
$ make gate                                                       → gate passed
        ruff: All checks passed!
        smoke-static: routes FAIL 0, bridge FAIL 0, OK
        pytest -q: 80 passed
        eslint clean ; qmllint: all QML clean
$ PYTHONPATH=$PWD .venv/bin/python -m pytest tests/test_perf_optimizations.py -q
        → 15 passed
```

---

## PF-perf-1 — unity-gain EQ skip — **REFUTED**

Two sub-claims were made:

* **(a) "unity ⇒ identity, BIT-EXACT"** — **UPHELD.** The detector
  `_unity = (b0==1.0 and b1==a1 and b2==a2)` is correct: those are the *actual
  float32 coefficients*, and `H(z)=1` exactly when numerator == denominator, so
  the skip returns `block` unchanged. A 9-freq × 97-gain × 5-q sweep found **0
  cases** where `_unity` disagrees with coefficient identity. All reachable
  "gain is 0 dB" spellings (0.0, -0.0, and any gain small enough that
  `10**(g/40)` / the float32 coefficients collapse to 1.0, incl. `freq=0` or
  `freq=Nyquist` where `alpha=0`) are detected; near-zero-but-nonzero gains
  (e.g. 1e-5 dB) are correctly **not** unity. No false positive ⇒ no added error
  when the gain is static.

* **(b) "same audio as the legacy recursion within the documented ≤1e-3
  tolerance, including a mid-stream gain change" — REFUTED.**

The skip is only the identity *while the filter state is consistent*
(`y1==x1, y2==x2`). On a **non-unity → unity transition** the legacy recursion
still holds `y1,y2` from the previous (boosted) filter, so it emits a decaying
transient; the optimised path bypasses and emits the raw input. The two outputs
differ by an *audible-scale, one-to-three-block transient*, not by the removed
float32 rounding.

Exact failing input (deterministic, `/tmp/opencode/perf-dsp/final_repro.py`):

```python
f = BiquadPeak(freq=1000.0, gain_db=0.0, q=10.0)     # 480-sample blocks
stream = 3 blocks of sin(2*pi*1000*t)*0.9 at 0 dB,
         3 blocks at +12 dB, 3 blocks at 0 dB
```

```
worst |new − legacy| = 2.4142   at sample 2892 (block 6 = first block after +12→0)
input peak           = 0.9
relative error       = 2.6825          (documented bound 1e-3 → exceeded ~2682x)
legacy y = 3.3142      optimized y = 0.9000
error envelope blocks 6,7,8 = 2.414, 0.1049, 0.0046   (decays over ~3 blocks / ~30 ms)
```

Guardrail-scale repro (realistic 8-band `EQProcessor`, default bands, band 4 at
1000 Hz toggled 0→+6→0, driven by a 1 kHz sine at 0.9):
```
transition-block max|new−legacy| = 0.395   (rel 0.44 of input peak)
all static blocks                ≈ 5e-5 .. 1.5e-4   (this is the genuine
                                                     "removed rounding")
```

Worst case over a resonant-toggle sweep (`Freq∈{60..8000}, Q∈{1,4,10},
Gain∈{±6,±12}`, sustained sine built up at the band centre before toggling):
relative error up to **2.68× the input peak** (multiple configs > 1.0). With
sine+noise excitation the worst was 1.31× at 120 Hz/Q=2/+12.

The author's own tolerance test (`test_eq_unity_skip_within_documented_tolerance`)
passes only because its `_adversarial_stream` never lets a band resonate before
the toggle — the worst case it measures (1.45e-4) is the *static* rounding, and
it does not exercise the state-mismatch regime. The comment "worst case over
swept low-freq/high-Q configs was 9.3e-4" is therefore misleading for this
failure mode.

All-unity static streams are benign: long (300-block) noise gave 9.3e-6 relative
drift, non-accumulating, so part (b) holds only with no coefficient change. The
*transition* is what breaks.

Impact: `set_eq_band`/`set_eq_bands` change a band at runtime while the mic chain
is live; setting a band back to exactly 0 dB (default/reset is exactly `0.0`, the
only value that is `_unity`) produces a ~10–30 ms discontinuity. That is a
click/glitch on a user-reachable path.

**Verdict: REFUTED** (detection and static identity correct; the
gain-change equivalence and the ≤1e-3 tolerance are false).

---

## PF-perf-2 — FFT noise-reduction scratch — **UPHELD**

Independently diffed the new `AmbientNoiseReduction` against the verbatim
pre-commit class (`base_dsp.AmbientNoiseReduction`), not the author's reference:

* **Bit-identity:** 30 seeds × 130-block mixed streams (zeros/DC/impulse/noise,
  1e6, 1e-7, 1e30, -1e30, NaN, ±Inf) → **0 mismatches** (`equal_nan=True`).
  A second 200-seed fuzz with **randomised** `level/over_factor/floor_down/
  floor_up/gain_smooth`, random block counts, and random NaN/Inf injection →
  **0 mismatches.**
* **Dtype/promotion unchanged:** `np.fft.rfft(float32)→complex64` here, so the
  whole magnitude/subtraction chain is float32; OLA accumulators stay float64.
  Output is `float32` for float32, float64 **and** int16 input (identical to
  reference); 2-D stereo input returns `(480,)` float32 identically. Internal
  scratch dtypes exactly as documented (`complex64`, `float32`, `float64`,
  `bool`).
* **Scratch reuse:** all 13 scratch buffers keep the same object id across a
  40-block mixed stream (no reallocation).
* **No aliasing into the returned array:** the returned object is a fresh
  `nan_to_num(...).astype(float32)` (not `self._out`, no `.base`). Mutating the
  returned array and calling `process` again does not affect the next result
  (matches a fresh reference).
* **NaN/non-finite guard intact and unchanged:** `np.nan_to_num(self._out,
  nan=0.0, posinf=0.0, neginf=0.0)` kept verbatim (only the input to it changed).
  All-NaN block → finite zeros, identical to reference; the following block is
  bit-identical too.
* **In-place orderings** (`multiply`/`subtract`/`maximum`/`divide`/`copyto`
  floor branch, `gain_s` update) reproduce the original operand order; this is
  confirmed by the bit-identity above.

*(Note: the pre-existing stereo `BiquadPeak` buffer-aliasing quirk is out of
scope and unchanged; the mic chain is mono — `native_chain.py:561` squeezes to
1-D — so it is not reached. Flagged only so it is not mistaken for a regression.)*

**Verdict: UPHELD.**

---

## Attack items

3. **No new dependency / numpy-only:** the diff introduces **no** import; `dsp.py`
   already imported only `numpy/ctypes/subprocess/os/pathlib`. Tests import only
   `gc/struct/tracemalloc/numpy` + the package. NaN/non-finite guards unchanged
   and intact (NR `nan_to_num` kept; `native_chain.py` untouched by this commit —
   its sanitizer and 7 per-stage `isfinite` guards remain).
4. **Disabled paths:** `EQProcessor(enabled=False).process(x) is x` → confirmed
   identity, no copy. `MultibandCompressor(enabled=False).process(x) is x` →
   confirmed identity. Also `AmbientNoiseReduction` disabled / `level<=0.001` /
   wrong length all return the input object unchanged (pre-existing).
5. **Multiband crossover loop — genuinely not skippable.** The 12 loops come from
   `BiquadLowPass`/`BiquadHighPass` inside `_LinkwitzRiley4`; LP/HP stages are
   never identity at any gain, so there is no safe identity-skip while the MB
   compressor is enabled. The only available win is the disabled path, which is
   already present (`if not self.enabled: return block`). The fixer left the
   loop for a correct reason — no missed safe win found.
6. **Gate:** `make gate` → passed; `pytest tests/test_perf_optimizations.py -q`
   → 15 passed. No gate rule weakened (only `dsp.py` + test additions; additions
   only, no test assertions removed; ruff/eslint/qmllint/smoke config untouched).

---

## Overall: **FAIL**

PF-perf-2 is a clean, bit-identical optimisation and should land. PF-perf-1's
detection is sound, but the claim that the skip "produces the same audio as the
legacy recursion within ≤1e-3" is false: a non-unity → unity gain change yields a
transient up to **2.68× the input peak**, ~2700× the documented bound, on a
runtime-reachable path.

### Must-fix
1. **PF-perf-1 transition artifact.** Either (a) do not bypass when the filter
   state is inconsistent — e.g. only trust the skip when `x1==y1 and x2==y2`
   (bitwise), otherwise run the recursion for that block; or (b) explicitly
   accept/design the bypass discontinuity (ramp gain, or document it) and fix
   the false "≤1e-3 vs legacy" comment/test. As written the code and the claim
   are wrong for gain changes.
2. **PF-perf-1 test coverage.** `test_eq_unity_skip_within_documented_tolerance`
   must exercise a **resonant** build-up before the toggle (drive each band at
   its centre freq at high Q), and the 1e-3 comment/claim must be corrected;
   as-is the test gives false assurance.

### Nit
3. `test_eq_disabled_and_all_bands_disabled_are_passthrough` claims to test
   "all bands disabled" but only tests `enabled=False`; add the per-band
   zero-gain case (or rename).
4. The NR comment "only the OLA accumulators stay float64" is accurate here
   (rfft→complex64) but is numpy-version-dependent; a one-line note that this
   relies on numpy's single-precision FFT would harden it. Not a correctness
   issue on 2.5.4.
