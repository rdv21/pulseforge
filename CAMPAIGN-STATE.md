# CAMPAIGN STATE — Sonar mic chain (resumable)

Build copy: `/home/snow/.openclaw/workspace/pulseforge-sonar` (branch `feature/sonar-mic-chain`).
Cap: **5 concurrent children** (maxChildrenPerAgent=5).

## Wave 1 — backend + UI (4 launched)

| Package | taskName | runId | Files | State |
|---|---|---|---|---|
| DSP core | `w1-dsp-core` | `968ebb82-419a-44a8-8506-9d69efa97887` | dsp.py, aec.py, tests/test_mic_dsp.py | running |
| Chain/config/bridge | `w1-chain-config` | `974b6a44-a8b0-4267-97b3-d8cf04d5dd12` | native_chain.py, config.py, main.py, tests/test_mic_chain.py | running |
| Routes | `w1-routes` | `e87e20e5-5d7b-480a-8743-8f38d595474f` | web_server.py, tests/test_mic_routes.py | running |
| UI designer | `w1-ui-designer` | `4bc43ba7-2048-41a7-8960-813be60fbfde` | index.html, panels/mic.js, editors/mic-settings.js, mic/eq-display.js, css/app.css, pf-redesign/pulseforge-ui.html, DOM test | running |

## Wave 2 — integration (control brain)
- Merge W1; run full `make gate` + all DOM suites + test-lab route sweep.
- Write the cross-module integration test (assemble + drive mic surface end-to-end).
- Reconcile the WIRE map (api.js) with the actual routes.

## Wave 3 — hardening (explicit test agent, ≤5)
- Edge-case audit agent: non-finite/clamp, block-rate, param-key hazard, persistence + restart
  re-apply, DNN↔legacy-NR exclusion, EQ 10-band/preset loops, two-source drift. Returns work to be fixed.

## Wave 4 — verification (explicit test agent)
- Independent refute-style verification agent over the whole change.
- Control-brain live behavioural probe (test-lab + headless browser).

## Gate status
- `make gate` = green at base (after config isolation + scaffolding commits).
- Pixel gate = environmentally stale (template fails its own goldens 12/12). NOT re-baselining.
- Visual verification = direct render + structural compare, evidence PNGs.

## Base ref
- `fa828de` (live repo HEAD) → clone; campaign commits: `324f7b3`, `321a7eb`, `2f3635e`.
