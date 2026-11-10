# Verification — `fix/visual-polish` (commit 9f64892)

- **Worktree**: `/home/snow/.local/share/opencode/worktree/3746ed/fix-visual-polish`
- **Branch**: `fix/visual-polish` · **Base**: `feature/ui-port` · **Commit**: `9f64892`
- **Claims**: PF-visual-12 (delete `#popClip` duplicate token block → inherit
  `tokens.css`; dark byte-identical, light override appears) + PF-followup-6
  (a) `.fcLab.m` 1.43→5.2, (b) `.tbtn` STR/MUTE AA, (c) blur `#frame`
  theme-scoped, (d) headroom.
- **Method**: static + own WCAG script (standard relative-luminance formula;
  alpha compositing done by hand). Ratios computed against the *actual*
  composited surfaces, not the claim text. No browser. `make gate` run.
- **Verdict**: **FAIL** — every claimed prior nit is genuinely fixed, but the
  `#popClip` de-restatement introduces a **new light-theme AA regression** on
  `#popClip .btn.pri` (dark text on a now-dark accent gradient).

---

## Item 1 — `#popClip` dark byte-identity — **UPHELD** (with one scoping caveat)

Reconstructed the OLD restatement (`git show feature/ui-port:.../app.css:1025`)
and compared field-by-field against current `:root` dark (`tokens.css`):

| token | OLD `#popClip` | current `:root` dark | same |
|---|---|---|---|
| `--bg` | `#0B0D11` | `#0B0D11` | ✅ |
| `--win` | `#12161d` | `#12161d` | ✅ |
| `--s1` | `#161a22` | `#161a22` | ✅ |
| `--s2` | `#1b2029` | `#1b2029` | ✅ |
| `--s3` | `#232a35` | `#232a35` | ✅ |
| `--line` | `rgba(255,255,255,.07)` | same | ✅ |
| `--line2` | `rgba(255,255,255,.13)` | same | ✅ |
| `--tx` | `#D3DAE3` | `#D3DAE3` | ✅ |
| `--txd` | `#A6AFBD` | `#A6AFBD` | ✅ |
| `--txf` | `#8A93A3` | `#8A93A3` | ✅ |
| `--ac` | `#9CD4F7` | `#9CD4F7` | ✅ |
| `--acd` | `#3DAEE9` | `#3DAEE9` | ✅ |
| `--amber` | `#E3B261` | `#E3B261` | ✅ |
| `--green` | `#6FD68A` | `#6FD68A` | ✅ |
| `--red` | `#FF6B7A` | `#FF6B7A` | ✅ |
| `--violet` | `#B18CF7` | `#B18CF7` | ✅ |

`--r:16px` is still declared: `app.css:1036 #popClip{--r:16px; ...}`. ✅
New `#popClip` block contains only `--r` + font/color; no palette restatement.
**Dark default-accent output is byte-identical — no drift on any of the 16
tokens.**

**Caveat (not a defect, but the claim overstates):** `#popClip` no longer
shadows `--ac/--acd`, so with a **non-default accent** (`html[data-accent=…]`)
in *dark* theme, popClip's accent now changes (`--ac`, `--acd` flow in). That is
exactly the intended "follows accent switching" behaviour, but it means "no
dark pixel moves" is true **only at the default (cyan) accent**. Under e.g.
`data-accent="emerald"` dark, `#popClip .chip.kind{color:var(--ac)}` moves from
`#9CD4F7` to `#7FE3B0`. Intended; flagged for the record.

---

## Item 2 — Contrast ratios — **UPHELD** for every claimed pair; **NEW FAIL** for `.btn.pri`

My own numbers (WCAG relative luminance). Light strip surface = `rgba(0,0,0,.03)`
over `#frame` worst stop `--bg #E9ECF2` → **`#E2E5EB` (226,229,235)**.

### Dark (must not regress)
| pair | surface | mine | AA |
|---|---|---|---|
| `.fcLab.m` `--green-ink` (=`#6FD68A`) | base strip `#080A0D` | **11.02:1** | ✅ |
| `.fcLab.m` | mic strip | 10.46:1 | ✅ |
| `.tbtn` resting `--txf #8A93A3` | 5% white over strip | **5.86:1** | ✅ |
| `.tbtn.on.g` `--green-ink` | green fill /16 over strip | **8.34:1** | ✅ |
| `.tbtn.on.r` `--red-ink` (=`#FF6B7A`) | red fill /16 over strip | **5.95:1** | ✅ |

In dark `*--ink == base`, so these are byte-for-byte the pre-change colours →
**dark did not regress.**

### Light
| pair | surface | mine | claim | AA |
|---|---|---|---|---|
| `.fcLab.m` `#166B2E` | base strip `#E2E5EB` | **5.23:1** | 5.2 | ✅ |
| `.fcLab.m` | mic strip | 5.13:1 | — | ✅ |
| `.fcLab.m` | master strip | 4.89:1 | — | ✅ |
| `.tbtn` resting (MUTE) `--txf #565E6B` | 5% black over strip | **4.65:1** | 4.65 | ✅ |
| `.tbtn` resting | mic strip | 4.56:1 | — | ✅ |
| `.tbtn.on.g` `#166B2E` | green fill /16 over strip | **4.92:1** | 4.9 | ✅ |
| `.tbtn.on.r` `#A32027` | red fill /16 over strip | **5.21:1** | 5.1 | ✅ |
| blur `#frame` `--txf` / `--ac` | see item 4 | 5.53–5.97 / 5.74–6.20 | — | ✅ |

### Regression baselines (confirm the fixes are real)
| old (light) | old ratio | new | 
|---|---|---|
| `.fcLab.m` `#6FD68A` on strip | **1.43:1** (verifier said 1.43) | 5.23 ✅ |
| `.tbtn.on.g` `#6FD68A` on green fill | **1.34:1** (worse than quoted) | 4.92 ✅ |
| `.tbtn` (MUTE) `#5E6673` | **4.12:1** | 4.65 ✅ |
| `--ac #1A6BA3` on strip (headroom (d)) | 4.52:1 | `#155F93` = 5.38 ✅ |
| `--txf #5E6673` on strip (headroom (d)) | 4.59:1 | `#565E6B` = 5.23 ✅ |

### 🔴 REFUTED — `#popClip .btn.pri` in light theme (new regression)
`app.css:1050`
```
#popClip .btn.pri{background:linear-gradient(145deg,var(--ac),var(--acd));color:#06121c;border:0;font-weight:700}
```
The text colour is a **fixed near-black `#06121c`**, designed for the dark
theme where `--ac` is the *light* cyan `#9CD4F7`. Because PF-visual-12 now lets
`#popClip` inherit the light palette, in **light** theme the gradient becomes
`--ac #155F93 → --acd #0E4C77`, and dark text on it collapses:

| corner / spot | light composited | `#06121c` | AA |
|---|---|---|---|
| gradient top-left `--ac #155F93` | — | **2.78:1** | ❌ |
| gradient bottom-right `--acd #0E4C77` | — | **2.09:1** | ❌ |
| gradient mid (behind centered label ≈ `#125589`) | — | **2.41:1** | ❌ |
| `data-accent="violet"` `#5A3FBF` | — | 2.61:1 | ❌ |
| `data-accent="emerald"` `#177049` | — | 3.11:1 | ❌ |

Before this commit, light theme kept popClip a dark island (`--ac #9CD4F7`) so
the same button measured **11.86:1 (--ac) / 7.59:1 (--acd)**. So this is a
**regression from ≥7.6:1 to ~2.1–2.8:1** on a primary CTA
(`#expbtn` "★ Export → Soundboard", index.html:114, confirmed nested inside the
`#popClip` subtree; also the generated "Save as new name", clip.js:587). This
is the exact failure mode item 5 asks about ("a light-theme document now
bleeding into popClip").

Note the generic `.btn.pri` (non-popClip) is fine: it uses
`color:var(--ac)` on an 18%-accent tint, which re-tints per theme. Only the
popClip override uses a solid accent gradient + hardcoded dark text.

---

## Item 3 — Ink tokens used for label TEXT only — **UPHELD** (one minor NIT)

Every `*-ink` reference in `app.css` (32 occurrences) is on a `color:`
declaration — label/glyph text. **No** ink token is used in `background`,
`border-color`, or a gradient. Verified for all sites (`.fcLab.m`,
`.tbtn.on.g/.r`, `.rec`, `.chchip.on`, `.msb.*.on`, `.btn.ok/dng/on`,
`.toast.*`, `.sbicon`, `.sbmix.on/off`, `.kind.user`, `.chip.src/kind.user`,
`.rtog/.rso.on`, `.chc.on`, `.pad.place::after`, `#popClip …`).

Fills/borders/glows keep **base hues** (`color-mix(--amber)`, `rgba(111,214,138,…)`,
`rgba(255,107,122,…)`, `var(--red)` lamps, `var(--green)` dots). ✅

**NIT (claim is slightly absolute):** three indicator marks are painted via
`background:currentColor`, so they *do* adopt the ink in light:
- `.chchip i` (`app.css:211`) under `.chchip.on{color:var(--green-ink)}`
- `.chc .d` (`:1003`) under `.chc.on{color:var(--green-ink)}`
- `.sbmix .mixled` (`:709`, fill **and** glow) under `.sbmix.on/.off` (ink)

In dark this is byte-identical (ink==base), and in light a darker dot is
arguably *better* (a pastel green dot on a light strip is near-invisible), so
this is **not a regression** — but "dots/glows keep the base hues" is not 100%
literal.

---

## Item 4 — Blur `#frame` theme-scoped — **UPHELD**

`app.css:18`
```
html[data-finish="blur"] #frame{
  background:linear-gradient(180deg,color-mix(in srgb,var(--win) 72%,transparent),color-mix(in srgb,var(--bg) 78%,transparent));
  backdrop-filter:blur(22px) saturate(140%);…}
```
- **Dark byte-identity:** `color-mix(--win 72%,transparent)` = `rgba(18,22,29,.72)`
  and `color-mix(--bg 78%,transparent)` = `rgba(11,13,17,.78)` exactly (old
  literals). `--win dark #12161d`=(18,22,29), `--bg dark #0B0D11`=(11,13,17).
  **Same composite — dark unchanged.** ✅ No remaining `18,22,29`/`11,13,17`
  literals in the CSS.
- **Light now a light surface:** composited frame spans ≈ `#F2F5F8`(top)→`#E9ECF2`
  (bottom). Text `--txf` = 5.53–5.97:1, `--ac` = 5.74–6.20:1 → **AA**. ✅
- Old light+blur (hardcoded dark gradient) = `--txf` **1.20:1**, `--ac` **1.16:1**
  (FAIL). Fix real.

---

## Item 5 — Regression sweep / `make gate` — **SUSPECT → REFUTED (partial)**

- `make gate`: **passed** (`ruff` clean; static bridge guard OK all 54+87;
  route cross-check OK; `pytest 130 passed`; `eslint`; `qmllint` clean). ✅
- Swept `#popClip` scope for other dark-island assumptions: only `#popClip
  .btn.pri` carries a fixed dark-tuned colour (`#06121c`) and is now broken in
  light (item 2). `.trimz` uses `rgba(4,6,9,.55)` (text-free scrim) — fine.
  No other `rgba(255,255,255,…)`/`#fff`/fixed-dark text in the block.
- **REFUTED** the implicit "light popClip is now clean": the light clip editor
  regresses on its primary button. Gate does not catch it (goldens/CSS lint are
  theme-blind), so it ships silently.

---

## Overall: **FAIL**

The five previously-flagged nits are **all genuinely fixed** and every claimed
ratio reproduces in my independent computation (dark unchanged, light ≥AA on
strip/blur). The blur and `.fcLab.m` fixes are clean wins.

However, deleting the `#popClip` token block — the *point* of PF-visual-12 —
introduces a **new light-theme AA regression** on `#popClip .btn.pri`
(dark `#06121c` text on the now-dark accent gradient: **2.09–2.78:1**, mid
**2.41:1**, down from **7.6–11.9:1**). That is a user-facing primary CTA
("Export → Soundboard"), the exact "light document bleeding into popClip" risk,
and it is not covered by the gate.

### Must-fix nits
1. **`#popClip .btn.pri` light contrast (blocking).** The hardcoded
   `color:#06121c` cannot work in both themes (dark `--ac` is light cyan; light
   `--ac` is dark blue). Either drop the popClip override and let the generic
   `.btn.pri` (`color:var(--ac)`, tinted background) apply, or use a
   theme-aware on-accent text token (e.g. `--ac-contrast`) / `color:#fff` in
   light. Re-verify the gradient corners, not just the centre.

### Non-blocking nits
2. Claim wording: "no dark pixel moves" holds only at the **default accent**;
   with `data-accent=…` in dark, popClip's `--ac/--acd` now flow in (intended).
3. Claim wording: `*-ink` "dots/glows keep the base hues" — `.chchip i`,
   `.chc .d`, `.sbmix .mixled` use `currentColor` and therefore adopt the ink in
   light (dark is byte-identical; not a regression).
4. `#popClip .btn.pri` is the *only* fixed-dark colour left in the de-restated
   block; a grep-able class of defect worth adding to the visual gate.

---

## Re-verification (pass 2 — final)

- **Fix commit**: `88e155e` (on top of `9f64892`). Adds a theme-aware
  `--ac-contrast` token (dark `#06121c`, light `#FFFFFF`) and routes
  `#popClip .btn.pri` through `var(--ac-contrast)`.
- **Method**: same own-WCAG script; recomputed every accent ramp in both themes.

### Item 1 — `#popClip .btn.pri` light AA + dark byte-identity — **UPHELD**

Text colour is now `var(--ac-contrast)` = `#FFFFFF` in light. Computed against
**every** accent ramp's `--ac` (top), gradient mid, and `--acd` (deep corner):

| light accent | `--ac` | mid | `--acd` | worst |
|---|---|---|---|---|
| default `#155F93→#0E4C77` | 6.80 | 7.84 | 9.06 | 6.80 |
| emerald `#177049→#0E5236` | 6.09 | 7.47 | 9.22 | 6.09 |
| violet `#5A3FBF→#3F2C8F` | 7.25 | 8.79 | 10.67 | 7.25 |
| amber `#8A5A12→#68400A` | 5.91 | 7.29 | 9.03 | 5.91 |
| blue `#2A5FB0→#1E4585` | 6.25 | 7.63 | 9.35 | 6.25 |
| indigo `#4A3FBF→#332C8F` | 7.62 | 9.19 | 11.07 | 7.62 |
| magenta `#8A2FA8→#661F7D` | 6.88 | 8.38 | 10.21 | 6.88 |
| rose `#B0326E→#8A2354` | 5.95 | 7.13 | 8.57 | 5.95 |
| lime `#47700F→#35540A` | 5.85 | 7.10 | 8.66 | **5.85 (worst)** |

**Worst light case = 5.85:1 (lime) — every accent clears AA across the whole
gradient.** The previously-refuted default-light case is now **6.80/7.84/9.06**
(was 2.78/2.41/2.09). Regression closed.

**Dark:** on-accent ink is still `#06121c` → **byte-identical** to pre-`88e155e`
for the default accent: **11.86 top / 9.48 mid / 7.59 bottom** (reproduces the
pass-1 numbers exactly). ✅

### Item 2 — token defined in both themes, rule uses it — **UPHELD**
- `tokens.css:13` `:root{ … --ac-contrast:#06121c; … }`
- `tokens.css:68` `html[data-theme="light"]{ … --ac-contrast:#FFFFFF; … }`
- `app.css:1050` `#popClip .btn.pri{ … color:var(--ac-contrast); … }`
- `grep -rn ac-contrast pulseforge/web/css/` → exactly these 3 sites; no
  hardcoded value remains on the rule. ✅

### Item 3 — sweep for other hardcoded text colours — **UPHELD**
- `#popClip`-scoped rules: the only `color:` values are tokens
  (`var(--red-ink)`, `var(--green-ink)`, `var(--amber-ink)`, `var(--txd)`,
  `var(--ac)`, `var(--ac-contrast)`). **No hardcoded hex text colour remains in
  the popClip scope.** ✅
- Whole `app.css`: the only `color:#…` literal is
  `.sw2.custom{background:conic-gradient(…#f66,#fc6,#6f6,#6ff,#66f,#f6f…);color:#fff}`
  (`:440`) — a **theme-independent rainbow swatch** with a tiny "+" glyph.
  White on its segments measures **1.21–4.28:1** (`#6ff` 1.21, `#fc6` 1.49,
  `#6f6` 1.31, `#f66` 2.86, `#f6f` 2.44, `#66f` 4.28). This is **pre-existing,
  equally bad in both themes, untouched by this branch, and not an
  accent-gradient** — correctly out of scope. Logged as a residual nit.
- No `color:` on any other accent-gradient / accent-washed surface.

### Item 4 — earlier UPHELD items re-confirmed — **UPHELD**
`88e155e`'s diff touches only the two token declarations, their comments, and
the one `#popClip .btn.pri` line. Therefore:
- **`#popClip` dark byte-identity** (all 16 tokens; `--r:16px`) — unchanged. ✅
- **`*-ink` tokens text-only** (fills/borders/glows keep base hues) — unchanged;
  the three `background:currentColor` marks still adopt ink in light (known,
  intended, byte-identical dark). ✅
- **blur `#frame` theme-scoped**, dark `rgba(18,22,29,.72)/rgba(11,13,17,.78)`
  byte-identical, light AA (5.5–6.2) — unchanged. ✅
- **No new defect introduced by `88e155e`.** ✅

### Item 5 — `make gate` — **PASS**
`ruff` clean · static bridge guard OK (54+87) · route cross-check OK ·
`pytest 130 passed` · `eslint` · `qmllint` clean → **gate passed**.

### Residual (non-blocking, disclosed): dark **non-default** accent corner
`#popClip` no longer shadows `--ac/--acd` (from `9f64892`), so a non-default
`data-accent` now flows into the clip editor. With the dark-ramp deep ends that
are mid pastels, the **extreme gradient corner** (not where the centered label
sits) dips below 4.5:

| dark accent | mid (label band) | deep corner |
|---|---|---|
| violet `#B9A2F7→#7C5CFC` | 6.11 | 4.31 |
| indigo `#A99BF7→#6C5CE0` | 5.54 | **3.82** |

The label is centered ("★ Export → Soundboard", default-centered `<button>`,
6px padding); sampling the actual glyph band (t≈0.3–0.7 of the gradient) gives
**6.39–7.03 (violet)** / **5.54–6.39 (indigo)** — all AA. Only the un-texted
far corner (below the padding) falls short. So this is **not a reachable text
regression**, and the fixer's note ("no solid on-accent ink can satisfy that
corner; a property of the ramp") is accurate. Residual, not blocking.

### Final overall (pass 2): **PASS-WITH-NITS**

The pass-1 blocker (`#popClip .btn.pri` light contrast) is **fully closed**:
`--ac-contrast` is defined in both themes, the rule consumes it, light clears AA
on every accent ramp (**worst 5.85:1**), and dark is **byte-identical**
(11.86/7.59/9.48 default). No other hardcoded failing text colour exists in the
popClip scope; all earlier UPHELD items still hold; gate is green.

**Residual nits (non-blocking):**
1. Dark **non-default** accents (violet/indigo): `#popClip .btn.pri` gradient
   *corner* 3.82–4.31:1 — below the centered glyph band, not reachable by the
   label; inherent to a single-colour ink on a solid two-stop ramp. Consider a
   flatter/less-steep gradient or a mid-stop if this must be airtight.
2. `.sw2.custom` "+" white on the theme-independent rainbow conic gradient
   (1.21–4.28:1) — **pre-existing**, both themes, out of scope.
