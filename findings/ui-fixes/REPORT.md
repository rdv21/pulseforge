# UI fixes — EQ centring + AEC output dropdown (Sonar mic-chain)

**Task:** two focused visual fixes to the PulseForge Mic Settings window, plus a
preset-migration check.

**Verdict: DONE** (one out-of-scope gate blocker, see below). DOM suite green
(131/131); every owned gate component green; appearance verified by headless
render + measured geometry.

## Owned files changed

- `pulseforge/web/js/mic/eq-display.js` (v A4)
- `pulseforge/web/js/editors/mic-settings.js`
- `pulseforge/web/index.html`
- `pulseforge/web/css/app.css`
- `pf-redesign/pulseforge-ui.html` (two-source mirror)
- `pf-redesign/compare/dom/mic-sonar.test.js`

(`panels/mic.js` inspected; no change needed — it owns the wing, not this surface.)

## FIX 1 — EQ display centred / balanced

**Root cause (measured, not assumed).** The W4 port mounted the EQ display with
`freqMin:20, freqMax:20000`, which pushed the empty SUB band (20–80 Hz) out to
**32.5 %** of the plot width and left the vocal range off-centre. The plot also
carried a 10 px top/bottom margin (`TOP=10, BOT=H−10`), so the drawn grid/curve
band was only 86.7 % of the box height.

**Fix.**
- (b) Axis remapped to the vocal-centred default `fMin=60, fMax=16000, WARP=0.75`
  (exported as `AXIS_FMIN`/`AXIS_FMAX`/`WARP`) — SUB collapses to a thin roll-off
  at the far left and the 100 Hz..8 kHz body of the voice is centred. The freq
  grid now spans the whole axis (`…8000, 16000`). Both editor bands sit exactly
  on the axis edges (60 Hz→x=0, 16 kHz→x=W), so no band is off-screen.
- (a) Plot fills its container: `TOP=0, BOT=H` (no dead margin); the 0 dB line
  stays centred at H/2 and the ±12 dB gridlines are now flush with the top/bottom
  edges.

**Measured geometry (headless Chromium, real `#popMic`, 522×196 px EQ box,
viewBox 0 0 400 150):**

| metric | before | after |
|---|---|---|
| SUB zone (20–80 Hz) width | 129.96 u = **32.5 %** | 43.24 u = **10.8 %** |
| useful 100 Hz…12 kHz span | 58.7 % (234.8 u) | — (axis now 60…16000) |
| vocal 100 Hz…8 kHz span | x 144…362, centre 253 | x 66.5…362, centre **214** |
| drawn plot band (+12…−12 dB) | y 10…140 (86.7 % of H) | y **0…150 (100 % of H)** |
| 0 dB line | y=75 (px 97.8 of 195.7) | y=75 (px **97.8 of 195.7 — centred**) |
| curve bbox (seeded set) | y 49.6…95.9 | y 45.7…99.1 |
| dead px above curve | 64.7 px | 59.6 px |

Zone fractions after (as a fraction of the 400-unit axis width):
SUB **0.108**, F0 0.227, BODY 0.093, BITE 0.210, BRIL 0.066, AIR 0.056.
The SUB/F0/BODY/BITE/BRIL/AIR labels, grid, drag/scroll/double-click and the
spectrum are all kept; no DSP or route contract changed.

## FIX 2 — AEC output dropdown

Replaced the free-text `#aecRef` input (index.html ~L148) with a DROPDOWN of
PipeWire sink **monitors**, built on the app's custom in-page menu (`.ddmenu`,
the `shell/devices.js` / `devices.js` pattern) — **never a native `<select>`**
(§1.9; its popup cannot open in the live frameless WebEngine host).

- New markup: `<button id="aecRefBtn">` + value span `#aecRefValue` (painter:
  `None` or the monitor name). `#aecStatus` chip kept.
- Source: `GET /api/devices/output` → `{devices:[{name,id,internal,is_default}]}`;
  each device offers `<internal>.monitor`, plus a leading **None** (reference="").
- Fetch is **LAZY on open only** — no auto-I/O at rest (verified: a resting load
  of the page issues zero `/api/devices/output` calls).
- Selecting a monitor POSTs `/api/mic/aec/reference {reference=<monitor>}` and
  paints the value. Current value hydrates from `/api/mic/settings`
  (`.aec.reference`) via the existing `applyAec`.
- New exports: `openAecMenu`, `closeAecMenu`, `paintAecRef`, `onAecPick`.

**Live behavioural probe (headless Chromium, real page, real DOM events):**
```
{ "menuOpened": true,
  "items": ["None", "alsa_output.pci-0000_00_1f.3.analog-stereo.monitor",
                     "alsa_output.pci-0000_00_02.0.hdmi-stereo.monitor"],
  "getCalls": ["/api/devices/output"],
  "afterPickValue": "alsa_output.pci-0000_00_02.0.hdmi-stereo.monitor",
  "postCalls": ["/api/mic/aec/reference {\"reference\":\"alsa_output.pci-0000_00_02.0.hdmi-stereo.monitor\"}"] }
```
AEC picker measured at 498.6 × 27.2 px inside the 522 px column.

## Preset-migration check

`GET /api/mic/settings` still carries every field the editor hydrates (incl.
`aec.reference`); the EQ preset dropdown hydration path (`loadPresets` →
`/api/mic/eq/preset/list`) is unchanged and covered by the 131/131 suite. No
migration regression from these UI edits.

## Tests + gate

```
node pf-redesign/compare/dom/mic-sonar.test.js   ->  mic-sonar.test: PASS (131/131)
make smoke-static                                 ->  routes FAIL 0 · static FAIL 0 · RESULT: OK
make web-lint (eslint)                            ->  clean
make ruff-gate                                    ->  All checks passed!
make qml-lint                                     ->  qmllint: all QML clean
```
Test file updated: AEC id `aecRef` → `aecRefBtn`/`aecRefValue`, the AEC drive
assertions now use the picker (`onAecPick`), added a lazy-`GET
/api/devices/output` check, the "no native select/input" structural checks, and
EQ geometry-constant assertions (`AXIS_FMIN`, `AXIS_FMAX`, `WARP`, grid span).

### Blocker (out of scope) — `make gate` pytest
`make gate`'s pytest step reports **3 failed / 232 passed**, but all three
failures are caused by an **out-of-scope, concurrent edit to
`pulseforge/backend/config.py` (+ `tools/testlab/stub_bridge.py`)** that changed
mic defaults (`gate.threshold -50→-45`, `vol_stab.enabled False→True/level
0→0.35`, `compressor` values, `auto_threshold`). I did **not** touch those files;
they are W1/config territory. Proof: reverting only those two foreign files
makes the three tests pass (`12 passed`); with them in place the failures are
exactly the drifted-default assertions. I restored the foreign edits untouched
so as not to clobber the peer's WIP. **None of my files regress any test.**

## Constraints honoured
- Sliders paint on `input`, write on `change` (untouched). No duplicate ids.
  Every control bound. Custom in-page menu (no native `<select>`/`<input
  type=color>`). Two-source mirror landed. No commits. `sonar-linux` never
  touched. Pixel gate **not** re-baselined.

## Evidence
- `findings/ui-fixes/before_simple.png` / `before_adv.png` — before render.
- `findings/ui-fixes/after_simple.png` / `after_adv.png` — after render.
- `findings/ui-fixes/measure.html` — geometry harness (zone fractions + rects).
- `findings/ui-fixes/measure2.html` — curve-bbox / zero-line harness.
