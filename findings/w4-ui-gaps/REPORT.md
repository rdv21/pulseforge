# W4 — UI gaps report (Sonar mic-chain)

**Task:** close the two UI gaps the independent verification found — D3 (10-band
EQ + per-band filter TYPE) and D4 (gate Release control).

**Verdict: DONE.** Both gaps closed; DOM suite green (119/119); `make gate`
green; appearance verified by headless render.

## What changed (owned files only)

- **D3 — 10-band parametric EQ + per-band TYPE selector**
  - `pulseforge/web/js/mic/eq-display.js` (v A3): the editor now mounts **10
    bands** (was 8) and each band carries a `type`. New `FILTER_TYPES` (the full
    RBJ set: PeakingEQ, LowShelf, HighShelf, LowPass, HighPass, BandPass, Notch,
    AllPass) + `DEFAULT_TYPE = PeakingEQ`. New API: `setBands` preserves
    `b.type`; `inst.setBandType(idx,type)` / `inst.bandType(idx)`;
    `inst.select(idx)` / `inst.selected()` / `inst.onSelect(fn)` — a node
    pointerdown/wheel now SELECTS that band (`.eqpt.sel`) so the TYPE control
    targets it. Drag/scroll/double-click behaviour unchanged; the extra 2 nodes
    are added by the existing `syncPoints()` (no new code path).
  - `pulseforge/web/js/editors/mic-settings.js`: mounts with `bands:10`,
    `freqMin:20`, `freqMax:20000` (the DSP's Sonar range, D-8). Added a per-band
    **Band** + **Type** control row under the EQ display (`#eqBandBtn`,
    `#eqTypeBtn`) rendered with the app's custom in-page `.rtmenu`
    (`openBandMenu` / `openTypeMenu` / `buildEqMenu`) — **never a native
    `<select>`** (§1.9; matches `panels/routing.js`). Commit path
    `setEqBand(idx,freq,gain,q,type)` sends the whole band in one POST
    (`commitBandType`). `EQ_FREQS` → 10 centres; `RANGE`/`SCALE_IN` untouched.
  - `pulseforge/web/js/panels/mic.js`: `setEqBand` extended to always send
    `type` (default PeakingEQ); exports `FILTER_TYPES`.
- **D4 — gate Release slider**: added `GATE — FULL` **Release** row
  (`data-c="gate.release"`) in `index.html`; `CKey`/`RANGE_MAP`/`RANGE_INV`/
  `RANGE_FMT` already carried `gate/release` in both modules, so the row binds
  on the existing machinery → `POST /api/mic/gate/release {value}`.
- **app.css**: `.eqpt.sel` (selected node) + `.eqctl` / `.eqctl-btn` styles.
- **Two-source mirror**: the same structural changes (EQ Band/Type row, gate
  Release row, `bands:10` mount opts) mirrored into
  `/home/snow/.openclaw/workspace/pf-redesign/pulseforge-ui.html` (the template
  lives at the workspace root, unversioned — per CAMPAIGN-STATE §Known gaps).
- **Test**: `pf-redesign/compare/dom/mic-sonar.test.js` — added `gate.release`
  to the NEW_KEYS uniqueness set, `eqBandBtn`/`eqTypeBtn` id checks, the type
  DRIVE assertions (`/api/mic/eq/band?idx=…&…&type=Notch`), the menu-open check
  (in-page `.rtmenu`, 8 items), gate-release DRIVE + HYDRATE, and 10-band /
  8-type export checks. **119/119 PASS.**

## Evidence

### Test + gate
```
node pf-redesign/compare/dom/mic-sonar.test.js   ->  mic-sonar.test: PASS (119/119)
make gate                                         ->  gate passed
    (routes FAIL 0 · static FAIL 0 · pytest 235 passed · eslint clean · qmllint clean)
```

### Headless render (microsoft-edge-stable --headless=new, --allow-file-access-from-files)
- `findings/w4-ui-gaps/mic_simple.png` — Simple tab: 10-node EQ curve + the new
  **Band 7 / HighShelf** TYPE control row.
- `findings/w4-ui-gaps/mic_adv.png` — Advanced tab: **GATE — FULL** now shows
  Threshold · Range · Attack · Hold · **Release**.
- `findings/w4-ui-gaps/render-harness.html` — the render harness (loads the real
  `pulseforge/web/index.html`, shows `#popMic`, seeds a 10-band non-default set).

### Live behavioural probe (real DOM events, headless)
`findings/w4-ui-gaps/live-probe-dom.html` drove the real page:
```
{ "menuOpened": true, "menuItems": 8,
  "type":    ["/api/mic/eq/band?idx=0&freq=60&gain=0&q=1&type=Notch"],
  "release": ["/api/mic/gate/release?value=505"] }
```
- a real document **click** on the TYPE button opened an in-page `.rtmenu` with
  **8 filter-type items** (no native popup) and picking **Notch**
  fired `POST /api/mic/eq/band?idx=0&freq=60&gain=0&q=1&type=Notch` (the
  `band`→`idx` WIRE rename applied, `type` passes through);
- a real `change` on the **Release** slider fired
  `POST /api/mic/gate/release?value=505` (raw 50 → `10+50*9.9` ms).

### Route round-trip (isolated test-lab, real WebServer + stub bridge)
```
POST /api/mic/eq/band?idx=6&freq=3000&gain=-2&q=1.0&type=HighShelf  -> ok
POST /api/mic/eq/band?idx=2&freq=200&gain=1&q=2.5&type=Notch        -> ok
GET  /api/mic/eq/bands  -> band[2].type = "Notch", band[6].type = "HighShelf" (persisted)
POST /api/mic/gate/release?value=450  -> /api/mic/settings gate.release = 450.0
```

## Constraints honoured
- Sliders paint on `input`, write on `change` (unchanged); Simple/Advanced tab
  structure kept; wing untouched (minimal); no duplicate ids (DOM suite asserts);
  every control bound; custom in-page menu for TYPE (no native `<select>`).
- **No commits.** Only owned files touched. `sonar-linux` never touched. Pixel
  gate **not** re-baselined.

## Notes / blockers
- The template mirror `pf-redesign/pulseforge-ui.html` is at the **workspace
  root** (outside this git repo, unversioned) — mirrored per the two-source
  rule; not tracked by git.
- The repo's OTHER DOM suites hardcode `sonar-linux` and are out of scope
  (not run/updated).
- No blockers.
