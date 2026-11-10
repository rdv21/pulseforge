# Verify — QML Theme singleton + dirty-repaint (fix/qml @ ad12c1f)

**Base:** `integrate/wave2` (HEAD `71cec59`) → **tip:** `ad12c1f`
**Claims:** PF-visual-3,6,7,8,9,14 + PF-perf-5,8
**Verdict:** **PASS-WITH-NITS** — no refutations; 2 non-blocking nits on the fix, 2 pre-existing latent bugs noted.

---

## Method / environment

- Diff inspected: `git diff integrate/wave2..HEAD` (17 files, +508/−350).
- `qmllint` on PATH is **Qt5** (`/usr/bin/qmllint`, links `libQt5Core`) — it is a
  syntax-only checker, so "qmllint clean" from `make gate` is weak evidence.
  Re-ran the real checker: `/usr/lib/qt6/bin/qmllint` (6.12.0).
- Runtime exercised with PySide6 6.12.0, `QT_QPA_PLATFORM=offscreen`, real
  `QQmlEngine`/`QQmlComponent`. `make gate` run locally (PASSES).
- Could **not** exercise: on-screen pixel rendering of the full windows
  (retired/WebEngine path, no display); did exercise Canvas rendering via
  `QQuickView.grabWindow()` offscreen for the gradient question.

---

## Singleton correctness (structural, gates all six visual claims)

**UPHELD.** Runtime-verified, not just lint-verified.

- `Theme.qml` has `pragma Singleton`; `components/qmldir` declares
  `singleton Theme 1.0 Theme.qml` (+ all 9 components). Correct for Qt 6.
- Every consumer imports the module: `Main.qml`, `MicSettingsWindow.qml`,
  `SoundboardWindow.qml` use `import "components"`. The `components/*.qml`
  files reference `Theme` from the **implicit same-directory import**, which
  resolves the `qmldir` singleton. Confirmed by instantiating **every** file
  directly (`QQmlComponent` from absolute path):
  `AppRoutingPanel, ChannelStrip, DeviceSelector, Fader, ParametricEQ,
  ProcessingCard, SliderRow, VUMeter, Main, MicSettingsWindow, SoundboardWindow`
  → all `create=OK`, zero `Theme`-related errors. `Main.qml` also loads as an
  `ApplicationWindow` root (1 root object).
- `qmldir` is load-bearing (it is what declares the singleton). It is shipped.
- The only qmllint complaint is
  `Theme.qml:: Type Theme not declared as singleton in qmldir but using pragma Singleton [import]`.
  **This is a qmllint quirk, not a defect:** reproduced with a minimal
  `pragh Singleton` file in a fresh dir *with the correct qmldir* and even with
  **no** qmldir at all. Runtime resolves fine. Both Qt5 and Qt6 qmllint exit 0
  (warnings don't fail the gate), so the gate is not broken by this.
- `import "components"` directory import + `module components` qmldir line
  coexist cleanly; `main.py:2284-2291` adds the import path, so both
  directory-import and module-import paths work.

---

## PF-visual-14 — `Theme.sc()` UI scale

**UPHELD for the stated invariant; SUSPECT for the finding's intent (nit).**

- `function sc(px) { return Math.round(px * scale) }`, `scale: 1.0` default.
- All **24 distinct** `sc()` arguments are integer literals
  (47×`sc(10)`, 34×`sc(11)`, …, `sc(195)`, `sc(620)`, `sc(660)`, …). No
  fractional argument anywhere, so `Math.round` does not truncate anything at
  1.0 and there is no `Math.floor`/raw-cast issue.
- Identity verified in-engine: `Theme.sc(153)==153`, `Theme.sc(11)==11`.
- Numeric-drift sweep: for every changed QML file I normalised `Theme.sc(N)`→`N`
  on HEAD and diffed against `git show integrate/wave2:<file>`. The only
  numeric differences are the *intended* perf changes in `ParametricEQ.qml` and
  `VUMeter.qml`; no geometry literal changed value. **No scale-1.0 drift.**
- Cycle coverage: only `accentDim`→`accentDeep` colors changed; geometry is
  untouched (locked layout preserved). Color changes are the point of the other
  PFs, not a layout regression.
- **Nit / incomplete remediation:** nothing anywhere sets `Theme.scale`
  (`grep 'Theme\.scale'` finds only comments). The QML launch path
  (`main.py`) has no scale wiring and no user control. The *mechanism* is added
  but is unreachable, so PF-visual-14's actual complaint ("desktop users have no
  size control") is not functionally resolved. Low impact: QML is retired.
  Verified scale≠1.0 works if set (`Theme.scale=1.5` → `sc(153)=230`, `sc(11)=17`).

## PF-visual-3 — shared palette seeded from web tokens

**UPHELD.** `Theme.qml` is a single source of truth; values are byte-identical
to `pulseforge/web/css/tokens.css:2-6`:
`bg=#0B0D11`, `win=#12161d`, `card=#161a22`, `cardHover=#1b2029`,
`raised=#232a35`, `text=#D3DAE3`, `textDim=#8C94A3`, `textFaint=#5f6774`,
`accent=#3DAEE9(--acd)`, `accentText=#9CD4F7(--ac)`,
`green=#6FD68A`, `amber=#E3B261`, `red=#FF6B7A`, `violet=#B18CF7`.
- Nit: `Theme.accentDim` (derived `Qt.darker`) is **dead**; all call sites use
  `Theme.accentDeep` = legacy literal `#2a5a8a`, so accent-derivation doesn't
  reach those surfaces.
- The light-theme gap the finding mentions is explicitly deferred in a NOTE
  (QML is dark-only). Not a regression; out of scope for a retired surface.

## PF-visual-6 — VU meter colours

**UPHELD.** `tintGreen/tintYellow/tintRed` now default to
`Theme.green/amber/red`; `bg: Theme.bg`; border `Theme.insetLine`
(was `#22222e`). Matches `--green/--amber/--red`.

## PF-visual-7 — strip meter re-tint

**UPHELD.** The per-instance `tintGreen:"#3a9a5a"` / `tintYellow:"#aabd3a"`
overrides are gone. `grep tintGreen|tintYellow|tintRed` now hits **only
VUMeter.qml** (the defaults). Channel and master meters share one gradient.

## PF-visual-8 — waveform / trim colours

**UPHELD.** Old literals are gone from the whole QML tree:
`grep '#ff8c42|#2a6a4a|#3a8a4a'` → none. Now
`trimColor: Theme.trim`(amber) for handles, `Theme.greenFill`/`Theme.green`
for kept audio, `Theme.textFaint` for discarded — matching `--amber`/`--green`/`--txf`.
- Nit: the on-screen hint text (line 1769) still says *"Drag **orange** handles"*
  while the handles are now amber (`#E3B261`). Cosmetic wording drift.

## PF-visual-9 — stream green / dim text

**UPHELD.** One `streamGreen` value (`Theme.streamGreen`, = green) used by
Main/MicSettings/ChannelStrip; Soundboard references `Theme.green` directly
(same value — harmless alias split). Inactive toggle text `"#888"` replaced with
`Theme.textDim` (ChannelStrip:130,158). Dim-text constants unified.

---

## PF-perf-5 — EQ response-curve cache + self-terminating timer

**UPHELD.**

- `_curveDirty` is set on **every** curve input:
  drag press (`:236`) and move (`:252`), wheel/Q (`:268`), bands reassignment
  (`onBandsChanged:274`), width (`:275`), height (`:276`). There is **no
  in-place band add/remove** anywhere (`bands` is only ever assigned wholesale
  from `PulseForge.getEqBands()`), so the "band add/remove" case is covered by
  `onBandsChanged`. No stale-curve path found.
- `onPaint` rebuilds only when `_curveDirty || _curvePoints.length !== 256`,
  otherwise reuses `_curvePoints` verbatim.
- Timer self-termination is **real and verified**: after 20 spectrum pushes
  (coalesced to 2 paints), the smoothing timer drove paints `2 → 13` and then
  **stopped** (paints `13 → 13` over the next 1.5 s). It restarts on every
  `onSpectrumChanged` (`smoothTimer.restart()`). The `Timer` is a child of the
  `Canvas`, so a closed window destroys it — no runaway timer.
- Verified a `bands` reassignment still repaints (`paints 2 → 3`).
- **Pre-existing (not introduced here):** `ParametricEQ.qml:321` dereferences
  `clipY` before its `var` declaration at `:326` → `NaN` y for the vocal-zone
  labels. Same in the base commit (`git show integrate/wave2:…:284 vs :289`).
  Latent label-draw bug; **not** a regression of this branch.

## PF-perf-8 — VU change-only repaint + cached gradient

**UPHELD** (both sub-questions answered empirically).

- **Repaint-only-on-change** works: `_maybeRepaint()` compares
  `peak`/`holdPeak`/`clip` with epsilon. Driven test: paints `13 → 73 → 102`
  while the level rose and hold decayed (`holdPeak 1.0 → 0.58 → 0.0`), then
  **froze at 102** once static. So hold-decay is *not* frozen, and silence does
  *not* spin.
- **Gradient invalidation** on size (`onWidthChanged`/`onHeightChanged`) and on
  every tint change (`onTintGreen/Yellow/RedChanged`) is present; `onBgChanged`
  also repaints.
- **Reusing the gradient across `ctx.reset()` is valid** in this Qt —
  empirical test: a `CanvasGradient` created in paint #1, reused in paint #2
  after `ctx.reset()`, renders correctly (bottom `#0cf300`, top `#f20d00`).
- **Pre-existing (not introduced here):** `VUMeter.qml:14` `property bool clip`
  shadows `QQuickItem.clip` (qmllint `property-override`). Present in base; the
  new `_lastClip` logic builds on it. Harmless here (no child items).

---

## Colour-literal sweep (leftovers)

Only these remain outside `Theme.qml`:
`"#ffffff"` (ParametricEQ pointActive, VUMeter holdColor), `"white"` (on-fill
label text), `rgba(0,0,0,0.5)` (waveform trim scrim), `Qt.rgba(0,0,0,0.3)`
(fader shadow). None are palette tokens; all are legitimate. **Clean.**

## Packaging — is `qmldir` shipped?

**UPHELD.**
- Wheel: built with `pip wheel` → `pulseforge/qml/components/qmldir` **and**
  `Theme.qml` present in the `.whl`.
- sdist: built via `setuptools.build_meta.build_sdist` →
  `pulseforge-1.2.0/pulseforge/qml/components/qmldir` present in the `.tar.gz`
  (so `MANIFEST.in`'s new `qmldir` glob works).
- `Makefile install:` now `install -m644 $(QML_CMP)/qmldir …`;
  `pyproject.toml` package-data adds `qmldir`. All three ship paths covered.

## `make gate`

**PASSED** locally: `ruff` (all checks), `api_smoke --static-only` (OK),
`pytest` 26 passed, `web-lint`, `qml-lint: all QML clean`. (Note the gate's
`qmllint` is Qt5; Qt6 qmllint also exits 0 on every file.)

## Scope creep / gate evasion

- No gate weakening: the fix only *adds* `qmldir` to install/manifest; it does
  not touch the gate steps. No evasion.
- The Soundboard dialog colour consolidation (danger/gold/scrim surfaces) is
  beyond the six named PFs but is in-family with PF-visual-3 (palette
  consolidation) and introduces no behavioural change. Acceptable.

---

## Must-fix nits (non-blocking; none prevent merge if QML stays retired)

1. **`Theme.scale` is unreachable** — no host/user wiring. If PF-visual-14 is
   meant to be "done", `main.py` (or the QML launcher) must set `Theme.scale`
   from the existing window-scale config. Otherwise the finding is only
   structurally addressed.
2. **`Theme.accentDim` is dead / legacy literal retained** — either remove it or
   point the `accentDim` call sites at it instead of `accentDeep=#2a5a8a`.
3. Minor: stale "orange handles" hint text vs amber handles.

## Pre-existing issues surfaced (NOT regressions of this branch — do not attribute)

- `ParametricEQ.qml:321` `clipY` used before declaration → `NaN` zone-label y.
- `VUMeter.qml:14` `property bool clip` shadows `Item.clip`.

## Per-PF ledger

| PF | Result |
|----|--------|
| PF-visual-3 | UPHELD |
| PF-visual-6 | UPHELD |
| PF-visual-7 | UPHELD |
| PF-visual-8 | UPHELD (wording nit) |
| PF-visual-9 | UPHELD |
| PF-visual-14 | UPHELD (scale-1.0 identity); SUSPECT (not wired to any user control) |
| PF-perf-5 | UPHELD |
| PF-perf-8 | UPHELD |

**Overall: PASS-WITH-NITS.** No claim refuted; singleton resolves at runtime for
every referencing file, scale-1.0 is identity, the cache/timer and the
dirty-repaint behave as claimed, `qmldir` is packaged in both wheel and sdist,
and the gate passes.
