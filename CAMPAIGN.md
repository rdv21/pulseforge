# CAMPAIGN — Sonar-aligned mic chain rewrite (PulseForge)

**Build copy:** `/home/snow/.openclaw/workspace/pulseforge-sonar` (git branch `feature/sonar-mic-chain`, base `fa828de`).
**Live app (DO NOT EDIT):** `/home/snow/.openclaw/workspace/sonar-linux` — running instance on :8765.
**Reference analyses:** `/home/snow/.openclaw/workspace/sonar-mic-analysis/` (PLAN.md, COMPARISON.md, sonar/*, pf/*).
**Reference implementation (SteelSeries Sonar):** `/home/snow/re/steelseries/` (decompiled C# + native APO).

Read `sonar-mic-analysis/PLAN.md` and `COMPARISON.md` first. This file freezes the *contracts*; those
freeze the *design*.

---

## 0. Objective

Rewrite PulseForge's mic processing chain to follow Sonar's capture graph — correct order, Sonar's
block inventory/parameters/defaults, the "AI denoiser supersedes legacy NR" rule — keeping
PulseForge's Python/NumPy + PipeWire architecture. Deliver a **Simple** and **Advanced** tab set in Mic
Settings. Every stage must be correct, tested, and free of the bug classes this project has been bitten
by. Keep the code clean and efficient.

## 1. Non-negotiable rules (repeat in every brief)

1. **Work only in `pulseforge-sonar`.** Never touch `sonar-linux`. Never touch the live config
   (`~/.config/pulseforge`) — the copy isolates config via `PULSEFORGE_CONFIG_DIR`.
2. **Own only your named files.** Touch nothing else. If blocked, STOP and report.
3. **No commits** unless the brief says so (the control brain commits).
4. **`make gate` must be green** before you report done. It runs ruff + api_smoke-static + pytest +
   eslint + qmllint (offline). Use `.venv/bin/python` (venv symlinked into the copy).
5. **Never fake a route/API.** If a dependency is missing, wire the UI and log a warning — never a
   silent no-op or a fake call.
6. **Writes verified by reading the value back**, never by a 200.
7. **Params ride the query string**; the wire key must be the handler's exact param name (see §4).
8. **Live probes write only to scratch targets you created** (a `ZZ_` fixture / `PULSEFORGE_CONFIG_DIR`),
   never the user's real data or a populated slot.
9. **No native `<select>` / `<input type=color>`** in the web UI (their popup cannot open in the live
   QtWebEngine host) — use the app's custom in-page menu / `PF.shell.colorPicker`.
10. **Two-source rule:** `pulseforge-sonar/pulseforge/web/` is what runs; `pf-redesign/pulseforge-ui.html`
    is the appearance authority. An appearance/structure change lands in BOTH. (See §7 for this campaign's
    pixel-gate status.)

## 2. Architecture decisions (frozen — do not relitigate)

- **D-1 Keep Python/NumPy DSP + `pw-cat` capture.** Do not port Sonar's C++/APO. Reuse the existing
  block loop (`native_chain.py::_process_loop`), 480-sample (10 ms) mono blocks, 48 kHz, sanitizer clamp.
- **D-2 Target chain order** (final):
  ```
  sanitizer → capture gain → param EQ(10-band) → AEC(opt-in) → DeepVQE(ON by default)
            → [ambient NR + impact NR] (auto-bypassed when DeepVQE on) → gate(manual|auto)
            → volume stabilizer → limiter(safety) → VU/spectrum
  ```
- **D-3 Volume Stabilizer replaces the mic multiband compressor as the default mic dynamics stage.**
  `mbcomp` stays available but defaults OFF on the mic (Sonar reserves MB for render).
- **D-4 Limiter is KEPT as a final safety stage** (deliberate divergence: PF has makeup + EQ boosts
  Sonar's mic path lacks). Document it in code.
- **D-5 DeepVQE supersedes legacy NR:** when `deepvqe.enabled`, `ambient_nr` and `impact_nr` are forced
  bypassed at the chain level (not just UI). Replicate Sonar's `!noiseCanceling && legacy`.
- **D-6 EQ goes from 8 → 10 bands and gains the full filter-type set** (PeakingEQ, LowShelf, HighShelf,
  LowPass, HighPass, BandPass, Notch, AllPass) via RBJ biquads. HPF stays as a discrete stage (folded
  conceptually, but keep the `hpf` route/keys working).
- **D-7 Gate gains true hysteresis** (separate close threshold) and an **auto mode** with a **+3 dB**
  offset default (Sonar's value), replacing PF's 12 dB.
- **D-8 Sonar parameter ranges/defaults** (from `sonar-mic-analysis/sonar/dsp-params.md`): gate threshold
  −60…−10 dB (default −60); EQ f 20–20000 Hz, gain ±12 dB, Q 0.5–10; NR/impact/vol-stab/denoise-mix
  0…1; EQ default 5 bands on @ 35/120/1000/6000/18000 Hz, Q 0.7071, PeakingEQ; auto-gate offset +3 dB.

## 3. Config schema — `DEFAULT_CONFIG["mic"]` (frozen shape)

```python
"mic": {
    "volume": 1.0, "muted": False, "monitor": False, "processing_enabled": True,
    "gain": 1.0,                                   # NEW capture pre-gain, linear 0..1
    "deepvqe": {"enabled": True, "strength": 0.9}, # CHANGED: was False / 0.7
    "aec": {"enabled": False, "reference": ""},    # NEW (opt-in; "" = no reference)
    "eq": {"enabled": True, "bands": []},          # bands: up to 10 dicts {freq,gain,q,type}
    "hpf": {"enabled": True, "freq": 90.0},        # kept
    "ambient_nr": {"enabled": True, "level": 0.4},
    "impact_nr": {"enabled": False, "aggressiveness": 0.0},   # NEW
    "gate": {"enabled": True, "threshold": -50.0, "attack": 25.0, "hold": 300.0,
             "release": 200.0, "range": -25.0, "auto_threshold": False,
             "offset": 3.0, "hysteresis": 3.0},    # offset CHANGED 12->3; hysteresis NEW
    "vol_stab": {"enabled": False, "level": 0.0},  # NEW
    "limiter": {"enabled": True, "ceiling": -1.0},
    "compressor": {"enabled": True, "threshold": -20.0, "amount": 3.0,
                   "attack": 3.0, "release": 250.0, "makeup": 0.0},
    "mbcomp": {"enabled": False},                  # CHANGED: mic default OFF
}
```
Defaults must auto-merge for existing users (config.py already deep-merges defaults on load).

## 4. Route table (frozen) — web_server.py

**Existing routes stay working** (see `pf/ui.md`). **New/changed:**

| Method | Path | Params (query) | Bridge method |
|---|---|---|---|
| POST | `/api/mic/gain` | `value` (1.0) | `setMicGain` |
| GET  | `/api/mic/aec/status` | — | `getAecStatus` |
| POST | `/api/mic/aec/enabled` | `enabled` | `setAecEnabled` |
| POST | `/api/mic/aec/reference` | `reference` | `setAecReference` |
| POST | `/api/mic/impact_nr/enabled` | `enabled` | `setImpactNrEnabled` |
| POST | `/api/mic/impact_nr/aggressiveness` | `value` | `setImpactNrAggressiveness` |
| POST | `/api/mic/vol_stab/enabled` | `enabled` | `setVolStabEnabled` |
| POST | `/api/mic/vol_stab/level` | `value` | `setVolStabLevel` |
| POST | `/api/mic/gate/hysteresis` | `value` | `setGateHysteresis` |
| POST | `/api/mic/eq/band` | `idx`,`freq`,`gain`,`q`,`type` | `setEqBand` (extended with `type`) |

`/api/mic/settings` (GET) MUST include every new field, with the **route unit** (0..1 for
level/strength/aggressiveness; dB for thresholds; Hz for freq) — see the SCALE_IN pitfall in `pf/ui.md`
(settings must NOT pre-scale by 100 for any new 0..1 field).

**Wire-key rule:** `core/api.js` `WIRE` maps the UI semantic key to the handler's exact key. New routes
that take a scalar named `value` use wire key `value`; `enabled`/`auto`/`level`/`strength`/`reference` as
named. Keep this consistent across route + client + tests.

## 5. Ownership map (one owner per file)

| Owner | Files (exclusive) |
|---|---|
| DSP core (W1) | `pulseforge/backend/dsp.py` |
| AEC (W1) | `pulseforge/backend/aec.py` (NEW) |
| Chain/config/bridge (W1) | `pulseforge/backend/native_chain.py`, `pulseforge/backend/config.py`, `pulseforge/main.py` |
| Routes (W1) | `pulseforge/backend/web_server.py` |
| Backend tests (W1) | `tests/test_mic_sonar_chain.py` (NEW) |
| Web UI (W2) | `pulseforge/web/index.html`, `pulseforge/web/js/panels/mic.js`, `pulseforge/web/js/editors/mic-settings.js`, `pulseforge/web/js/mic/eq-display.js`, `pulseforge/web/css/app.css` |
| Web tests (W2) | `pf-redesign/compare/dom/mic-sonar.test.js` (NEW) |
| Template mirror (W2) | `pf-redesign/pulseforge-ui.html` |
| Control brain (me) | `CAMPAIGN.md`, `tools/testlab/*`, `pf-redesign/compare/dom/harness.js` (only if needed), integration test |

**Every file that renders/hosts the mic surface is owned:** the web modules above + the template mirror.
QML (`pulseforge/qml/MicSettingsWindow.qml`) is OUT OF SCOPE this campaign (retired path); note it, do
not edit it.

## 6. Test-lab (control brain) — how to exercise routes without a live app

`tools/testlab/serve.py` starts a real `WebServer` on a distinct port with a **stub bridge** that
implements the mic API and persists to an isolated config dir. Use it for route round-trip tests and the
UI behavioural probe. (Implemented in this repo; see `tools/testlab/README.md`.)

Env:
```
PULSEFORGE_CONFIG_DIR=/tmp/pf-sonar-cfg       # isolate config
```
Do NOT start the full app (PipeWire node collision). The test-lab serves the real `web/` + real routes.

## 7. Gates (this campaign)

- **G1 `make gate`** — green (ruff/api_smoke-static/pytest/eslint/qmllint).
- **G2 backend DSP tests** — `tests/test_mic_sonar_chain.py` (offline, synthetic signals).
- **G3 route round-trip** — against the test-lab (POST then GET, assert value changed + persisted).
- **G4 UI DOM suite** — `pf-redesign/compare/dom/mic-sonar.test.js` (node stub harness) + existing suites.
- **G5 live behavioural probe** — drive the real web UI against the test-lab (headless Chromium
  `--dump-dom` / `live_probe.py`-style), assert control → route fired → DOM/state changed.
- **G6 structural check** — Simple + Advanced tabs present; every control bound (driven, observable).
- **Pixel gate status:** the repo's pixel gate is environmentally stale (even the frozen template fails
  its own 2026-10-19 goldens 12/12 — Chromium drift; port↔template also diverged repo-wide). **Do not
  re-baseline it.** Visual verification is by **direct render + structural compare** against the approved
  design (the existing mic surfaces + the Sonar control set), captured as evidence PNGs.

## 8. Waves (≤5 concurrent children — cap is 5)

- **Wave 1 (backend):** dsp core, aec, chain/config/bridge, routes, backend tests — 5 packages.
- **Wave 2 (UI):** UI designer builds Simple/Advanced tabs (port), template mirror, web DOM test — 3 packages.
- **Wave 3 (hardening):** edge-case audit (finite/clamp, block-rate, param hazard, persistence, DNN
  supersede, restart re-apply) + fixes.
- **Wave 4 (verification):** independent verification agent (refute-style) + control-brain integration test.

## 9. Per-agent brief spine

Every brief carries: read this file first; the design docs; exact owned files; the test command; "all
your tests pass then run `make gate`"; report honestly what was missing; stop-and-report if blocked; no
commits; scratch-only live probes; the project prohibitions (native select, config isolation, two-source).

## 11. Frozen interfaces (agents MUST match these exactly)

### 11.1 DSP processor protocol (`pulseforge/backend/dsp.py`)

Every processor exposes:
```python
class X:
    def __init__(self, enabled: bool = True, **params): ...
    def set_enabled(self, enabled: bool) -> None: ...
    def process(self, block: np.ndarray) -> np.ndarray: ...   # (480,) float32 in/out, stateful across calls
    def reset(self) -> None: ...                              # clear filter/envelope state
    def set_params(self, **kw) -> None: ...                   # live param updates (clip/validate inside)
```
Blocks are `np.float32`, length `BUFFER_SAMPLES=480`, mono. Processors MUST be robust to non-finite
input (never let a NaN/Inf propagate into filter state — mirror the existing `np.isfinite` guard).

Classes (existing ones are extended, not rewritten from scratch):
- `GateProcessor` — add `hysteresis_db` (close threshold = threshold − hysteresis) and `auto_threshold`
  offset default `3.0`.
- `EQProcessor` — 10 bands; each band `{freq, gain, q, type}`; `type` ∈
  `{"PeakingEQ","LowShelf","HighShelf","LowPass","HighPass","BandPass","Notch","AllPass"}`;
  implement the RBJ cookbook coefficients for the non-peaking types. `set_bands(list[dict])`.
- `BiquadHighPass` — unchanged (discrete HPF stage kept).
- `CompressorProcessor` — unchanged single-band (also the MB per-band engine).
- `AmbientNoiseReduction` — unchanged; `level` 0..1.
- `LimiterProcessor` — unchanged (kept as safety).
- `MultibandCompressor` — unchanged (default OFF on mic now).
- `CaptureGain` — NEW; linear gain, `process` multiplies.
- `VolumeStabilizer` — NEW; slow gain-riding compressor (long attack/release, low ratio). Params:
  `level` 0..1 (maps to an internal target range).
- `ImpactNoiseReduction` — NEW; FFT-domain transient/impulse suppressor. Param: `aggressiveness` 0..1.

### 11.2 AEC (`pulseforge/backend/aec.py`, NEW)
```python
class AecProcessor:
    def __init__(self, enabled: bool = False, reference: str = "", sample_rate: int = 48000): ...
    def set_enabled(self, enabled: bool) -> None: ...
    def set_reference(self, reference: str) -> None: ...     # PipeWire monitor source name; "" = none
    def process(self, block: np.ndarray) -> np.ndarray: ...  # reads its own reference capture internally
    def reset(self) -> None: ...
    def available(self) -> bool: ...                          # False if it cannot run (no ref / dep)
```
When `enabled` is False or no reference, `process` is a passthrough and `available()` is False. It must
never block the mic loop; capture the reference in a background thread.

### 11.3 Bridge methods (`pulseforge/main.py`, `PulseForgeBridge`)

Must exist (exact names), each persisting via `config.save_config`:
`getMicState`, `getMicSettings`, `setMicProcessingEnabled`, `setMicMonitor`, `setMicVolume`,
`setMicMute`, `setMicStream`, `setMicGain`, `getDeepvqeStatus`, `setDeepvqeEnabled`,
`setDeepvqeStrength`, `setGateEnabled`, `setGateThreshold`, `setGateRange`, `setGateAutoThreshold`,
`setGateOffset`, `setGateAttack`, `setGateHold`, `setGateRelease`, `setGateHysteresis`,
`setHpfEnabled`, `setHpfFreq`, `setAmbientNrEnabled`, `setAmbientNrLevel`, `setImpactNrEnabled`,
`setImpactNrAggressiveness`, `setVolStabEnabled`, `setVolStabLevel`, `getAecStatus`, `setAecEnabled`,
`setAecReference`, `setMbCompEnabled`, `setLimiterEnabled`, `setLimiterCeiling`, `setCompEnabled`,
`setCompThreshold`, `setCompRatio`, `setCompMakeup`, `getEqBands`, `setEqEnabled`, `setEqBand`,
`getEqPresets`, `loadEqPreset`, `saveEqPreset`.

`setEqBand(idx, freq, gain, q, type)` — `type` defaults to `"PeakingEQ"`.

### 11.4 Chain API (`pulseforge/backend/native_chain.py`, `NativeMicChain`)

`_process_loop` order (D-2). Passthrough setters mirror the bridge. `set_eq_bands(list[dict])` accepts up
to 10 bands with `type`. The DNN↔legacy-NR exclusion (D-5) is enforced IN THE LOOP: when
`self._deepvqe.enabled`, `ambient_nr` and `impact_nr` are bypassed regardless of their own enabled flag.

## 12. Decisions log

- **2026-12-12** — Config isolation added (`PULSEFORGE_CONFIG_DIR`) so the copy never reads the live
  config. Committed to the build copy.
- **2026-12-12** — Node-name collision (PipeWire) NOT refactored; instead the campaign verifies routes/UI
  via an isolated test-lab (stub bridge) and DSP via offline tests. Rationale: 6-file node-name refactor
  is riskier than the payoff; the live app already owns those nodes.
- **2026-12-12** — Pixel gate declared environmentally stale; visual verification via direct render +
  structural compare. Not re-baselining (would certify drift).
