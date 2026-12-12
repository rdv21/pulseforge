# W3 — UI hardening / test report (Sonar mic-chain)

**Verdict: FAIL (as delivered) → defects found & FIXED → PASS.**

The mic UI was **not** a rubber-stamp. Adversarial driving of the REAL web UI
(headless Chromium against the isolated test-lab) found that **every Mic
Settings slider and stage toggle was a dead control** — present in markup,
painted on input, but writing nothing on release. Fixed in the owned editor
module; added regression assertions to the DOM suite.

## Defects found + fixed (all in owned files)

### D1 — `#popMic` range sliders never committed (silent no-op) — HIGH
`editors/mic-settings.js::onChange` bailed with `if (panelOwns()) return;`,
deferring `#popMic` range rows to `panels/mic.js`. But the frozen sibling:
- gates its range handler on `closest(".block")`, while the new Sonar rows are
  `.mset-block` (never matched), **and**
- explicitly returns for anything inside `#popMic` ("the window's scope").

Result: a one-directional deadlock — the chip moved on `input` (editor paints)
but **no POST ever fired on `change`**. Every window slider (gain, gate
threshold/range/attack/hold/offset/hysteresis, hpf, comp, limiter, denoise
strength, ambient NR, impact NR, vol-stab) was write-dead.
**Fix:** the editor — which declares `ownsSurface()` and to whom the sibling
yields `#popMic` — now commits `#popMic` ranges itself. No double-POST (proven:
exactly 1 POST per change).

### D2 — `#popMic` stage toggles never committed — HIGH
`editors/mic-settings.js::onClick` had the same `if (panelOwns()) return;` bail,
and `panels/mic.js::onClick` returns early for `#popMic` switches. Every stage
toggle except AEC/EQ (handled before the bail) was visual-only.
**Fix:** removed the bail; the editor commits `#popMic` switches.

### D3 — `switchLabel()` resolved "" for every `.mset-block` row — HIGH
The editor's `switchLabel` looked up `closest(".block")` only; the Sonar rows
are `.mset-block`, so it returned `""` → `routeFor("")` → null → no route.
**Fix:** prefer the `[data-c]` block title (`.bn`), mirroring `panels/mic.js`.

### D4 — `routeFor()` table missing Impact NR + Volume Stabilizer — MEDIUM
Neither stage had a route mapping, so their toggles could never resolve a route
even after D2/D3.
**Fix:** added both (`/api/mic/impact_nr/enabled`, `/api/mic/vol_stab/enabled`),
per CAMPAIGN §4.

## Angle checklist — results (all driven, not inspected)

1. **Simple + Advanced tabs** — both exist, switch (adv hides simple, and back);
   wing stays minimal (0 sliders, 2 switches). ✅
2. **Bound-ness** — every new control DRIVEN; exact route + wire params fire,
   exactly once:
   `gain→/api/mic/gain?value=`, `gate.hysteresis?value=`, `gate.offset?value=`,
   `impact_nr/aggressiveness?value=`, `vol_stab/level?value=`,
   `deepvqe/strength?strength=`, `ambient_nr/level?level=`, `hpf/freq?value=`,
   `comp/*?value=`, `limiter/ceiling?value=`, `gate/auto_threshold?auto=`,
   `aec/enabled?enabled=`, `eq/enabled?enabled=`, `aec/reference?reference=`. ✅
3. **Hydration** — non-default `/api/mic/settings` payload paints EVERY control
   (sliders + `.rv` chips + toggles + AEC field + AEC status chip). gain 0.5→50,
   threshold −30→60 ("−30 dB"), hyst 5→13 ("+5 dB"), vol-stab 55, impact 45,
   hpf 120→51, ambient 66, denoise 78 (no double-scale). ✅
4. **Param-key matrix** — wire key == handler param name for each new control
   (value / enabled / auto / level / strength / reference); round-trip with a
   non-default value confirmed against the live test-lab (POST → GET readback). ✅
5. **Live paint** — slider paints `.rv` on `input` with **0 fetches**; writes on
   `change`. ✅
6. **No native popup** — 0 `<input type=color>`; the single `#popMic` `<select>`
   is the PRE-EXISTING `eqPreset` (present at base `fa828de`, count unchanged),
   not introduced; it opens the custom `.rtmenu`. ✅
7. **No duplicate ids / dead controls** — 0 duplicate ids; every referenced id
   exists once. All controls now bound (that was D1–D4). ✅
8. **Two-source drift** — template `pf-redesign/pulseforge-ui.html` mic region is
   structurally IDENTICAL to the port: same `data-c` list/order (20 rows incl.
   the intentional `gate.threshold` duplicate), same tabs, same 19 range inputs,
   same 15 switches, same ids (empty diff both ways). ✅
9. **Ranges** — gate threshold maps −60..−10; EQ f 20–20000/gain ±12/Q 0.5–10
   (in dsp, out of UI row scope); levels 0..1; auto-gate offset default +3.
   Non-default positions map correctly through RANGE_MAP; RANGE_INV round-trips
   (INV(threshold(20))==20). ✅
10. **Hydration is quiet** — `applySettings` makes **0 requests**; no toast path
    on an absent route (the static harness has no backend). ✅

## Tests

- `node pf-redesign/compare/dom/mic-sonar.test.js` → **PASS (102/102)**
  (95 → 102: +7 assertions covering the document `change`/`click` binding path,
  the two missing `routeFor` entries, no-double-POST, and quiet hydration).
  Verified the new assertions FAIL against the reverted defect.
- `make gate` → **gate passed** (ruff, static guards, **235** pytest, **eslint**,
  qmllint).
- Live behavioural probe (headless Chromium vs test-lab): 16 sliders + 6 toggles
  each fire exactly 1 POST; hydration quiet; 0 dup ids.

## Evidence

- `findings/w3-ui-hardening/mic_simple.png` — headless render, Simple tab.
- `findings/w3-ui-hardening/mic_adv.png` — headless render, Advanced tab.
- `findings/w3-ui-hardening/live-probe.json` + `live-probe-dom.html` — the live
  probe output (drive/toggle/hydrate/quiet/dup-id evidence).

## Defects returned (not mine to fix)

None. All defects were inside owned files. Note for the control brain:
`pulseforge/web/js/core/api.js` (WIRE additions) and `tests/test_mic_integration.py`
carry pre-existing uncommitted changes from another owner; I did not touch them.

## Blockers

None.
