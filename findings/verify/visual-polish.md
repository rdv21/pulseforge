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
