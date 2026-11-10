# Adversarial verification — visual fix (branch `fix/visual`)

VERIFIER: subagent (adversarial). No browser/app available — static analysis +
independent WCAG 2.x computation (own script, standard relative-luminance
formula; fixer ratios NOT trusted).

Worktree: `/home/snow/.local/share/opencode/worktree/3746ed/fix-visual`
Diff: `integrate/wave2..HEAD` — 3 files only
(`tokens.css`, `app.css`, `js/mic/eq-display.js`), commits `9ff30a9`, `f853958`.
`make gate` run here: **passed** (ruff, smoke-static, pytest 26 passed, eslint,
qmllint). No scope creep, no golden/Makefile edits, no gate evasion.

## Independent contrast engine (key results)

Token values parsed from `tokens.css`. Surfaces:
dark `--bg #0B0D11 --win #12161d --s1 #161a22 --s2 #1b2029 --s3 #232a35`;
light `--bg #E9ECF2 --win #F6F8FB --s1 #FFFFFF --s2 #EEF1F6 --s3 #E2E7EF`.

### Fixer's stated ratios — reproduced (small rounding only)
| pair | fixer | mine |
|---|---|---|
| light `--ac #1A6BA3` vs `--bg` | 4.83 | **4.83** |
| light `--ac #1A6BA3` vs `--s3` | 4.60 | **4.60** |
| dark `--txf #8A93A3` vs `--bg` | 6.3 | **6.28** |
| dark `--txf #8A93A3` vs `--s3` | 4.7 | **4.66** |
| light `--txf #5E6673` vs `--bg` | 4.9 | **4.90** |
| light `--txf #5E6673` vs `--s3` | 4.7 | **4.67** |

All light `--ac`/`--acd` ramps vs their worst enumerated light surface (`--s3`):
default 4.60, emerald 4.90, violet 5.84, amber 4.76, blue 5.03, indigo 6.14,
magenta 5.54, rose 4.79, lime 4.71 — **all ≥ 4.5**. `--acd` all ≥ 6.90.
So on the *enumerated token surfaces* the fix holds.

### But the "actually used on" surface disagrees
In **light theme the mixer strip is NOT a light surface**: `.strip{background:
rgba(0,0,0,.26)}` has no light override, composited over `#frame`'s gradient
(`linear-gradient(180deg,var(--win),var(--bg))`), giving **~#acafb3…b6b8ba**
(mid-grey). Text that lives on the strip:
- accent `=` `.fcLab.s` ("S"/"STR" label, `strips.js:44,68,70`) → `--ac` on strip
- `--txf` `=` `.apps`, `.fcLab`, `.pct`
- `--txd` `=` `.sname`

Computed:
| pair | before fix | after fix | need |
|---|---|---|---|
| light `--ac #9CD4F7`→`#1A6BA3` on strip | 1.38 | **2.59** | 4.5 |
| light `--txf #7B8492`→`#5E6673` on strip | 1.72 | **2.63** | 4.5 |
| light `--txd #4E5765` on strip | 3.32 | 3.32 | 4.5 |
| light `--txf` on light `.tbtn` fill over strip | — | **2.37** | 4.5 |

So the fix **improved** the strip but did **not** clear AA there; the comment's
"clears AA" is true only on the page/token surfaces.

## Per-PF verdicts

### PF-visual-1 — light-theme accent now clears AA — **SUSPECT**
Token surfaces pass (see table). Counterexample: accent *text* on the strip
surface (`.fcLab.s`) is **2.59:1** — still below AA. The finding's own cited
cases (`.rv`, `.fgrid .v`, `.hint b`, `.mtab.on`) are on light surfaces and do
now pass, so the finding's *evidence* is addressed; the general claim is not.
Must-fix nit: add a light `.strip` surface override (or route accent strip
labels off `--ac`).

### PF-visual-2 — `--txf` clears AA — **SUSPECT**
Dark `#8A93A3` passes every dark token surface (6.28/5.86/5.63/5.28/4.66);
light `#5E6673` passes every light token surface (4.90/5.45/5.79/5.12/4.67).
Two counterexamples:
1. On the light strip, `--txf` = **2.63:1** (`.apps`/`.fcLab`/`.pct`).
2. `#popClip` still declares `--txf:#5f6774` → **3.41:1** on its own `--bg`
   (2.53 on its `--s3`). Before the fix `:root` and `#popClip` agreed on
   `#5f6774`; now they diverge, so the clip editor is the one remaining surface
   still on the old failing value (drift *introduced* by this commit).
Must-fix nit: raise `#popClip --txf` (or delete the block, PF-visual-12).
Also note dark `--txf #8A93A3` is now essentially identical to `--txd #8C94A3`
(per-channel Δ2; ratio between them 1.01) — the secondary/faint hierarchy is
collapsed (side effect of following the finding's suggested value).

### PF-visual-4 — spectrum tint tokenised — **UPHELD**
`grep` for `90,204,106`/`rgb(90,204,106)` across `pulseforge/web` finds only the
explanatory comment (app.css:299). `.eqspec`/`.eqspec.voice` now
`color-mix(in srgb,var(--green) 18%|50%|30%|85%,transparent)`,
`.eqzone.hot` `color-mix(in srgb,var(--ac) 9%,transparent)`. No inline colour
survives.

### PF-visual-5 — inline green bridge removed — **UPHELD**
The `specPath.setAttribute("style", …)` branch is gone (`eq-display.js` keeps
only the class toggle). Repo-wide grep of `pulseforge/web/js` shows **no**
`setAttribute("style"` and no eqspec `.style.fill/.color` writes (remaining
`.style.background` writes in `ws.js`/`clip-sessions.js`/`capture.js`/`theme.js`
use tokens/hex for status dots, unrelated). No stale inline style can remain.

### PF-visual-10 — light filled controls — **SUSPECT** (introduced regression)
The fill mirror was added (`rgba(0,0,0,.05)` / hover `.1`), which fixes the
"unbounded text" look. **But it introduces a specificity clobber:**
`html[data-theme="light"] .pill` = (0,2,1) beats `.pill.on` = (0,2,0), so in
light theme the **selected pill loses its `--ac` accent fill**
(`.pill.on{background:color-mix(in srgb,var(--ac) 15%,…)}` is overridden by
`rgba(0,0,0,.05)`). Same for `.tbtn2.rec`: light `.tbtn2` (0,2,1) > `.tbtn2.rec`
(0,2,0) → the **recording button loses its red fill** (`rgba(255,107,122,.14)`).
(`.tbtn.on.g/.r` = (0,3,0) are safe.) Additional gap: `.ptab`/`.pad` (and
`.mbtn`) still have no light override — not in the finding's named list, so a
nit, not a miss of the finding.
Must-fix nit: scope the rule to the resting state or re-add `.pill.on` /
`.tbtn2.rec` with ≥ equal specificity.

### PF-visual-11 — literal accent copies — **UPHELD (residual gap is real)**
Every accent/violet literal copy named by the finding and its siblings is gone:
no `156,212,247` (=`--ac`) or `177,140,247` (=`--violet`) remains anywhere in
app.css; the `.kind`/`.kind.user`/`.chip.*`/`#popClip .chip.*` borders now use
`color-mix(in srgb,var(--ac|--violet|--amber) 35%,transparent)`. However the
finding explicitly named a broader "181-literal sweep" and that is **deferred,
not done**: ~25+ literal `rgba()` copies of `--green` `(111,214,138)`,
`--red` `(255,107,122)` and `--amber` `(227,178,97)` remain (app.css lines
38,52,84,85,131,193,231,254,255,270,279,280,356,358,593,693,695,820,908,909,924,
948,985,992,1026,1043,1044,1056,1066,1109,1127). These are semantic state
colours (not accent-dependent), so accent switching is complete — but the
"sweep" the finding asked for is a genuine remaining gap.

### PF-visual-15 — stream meter threshold band — **UPHELD**
`.vf.st` now `linear-gradient(0deg,var(--acd) 0%,var(--ac) 55%,var(--amber) 78%,var(--red) 100%)`,
reusing the **tokens** `--amber`/`--red` at the same 78%/100% stops as the main
meter (`var(--green),var(--amber),var(--red)`) — not a similar-looking literal.
Nit: the 0–55% band is the accent ramp, not green, so the two meters differ at
the low end (intended per the fix comment; the finding only asked for the
amber/red threshold).

## Regression hunt
- **`color-mix` fallback** — *not* a new regression: the base already depends on
  `color-mix` in 40+ declarations (`.strip.master`, `.pill.on`, `.ptab.on`,
  `.pad.set`, `.bm.on`, …). The new uses are consistent; no literal fallback was
  expected or added. (If the host's WebEngine predates `color-mix`, the whole
  UI was already broken before this branch.)
- **Dark `--txf` moved beyond the finding?** No — it is exactly the value the
  finding recommended (`#8A93A3`). Side effect (hierarchy collapse, above).
- **`#popClip` (PF-visual-12)** — *worse than unchanged*: it still re-declares
  the dark palette and now also carries the **stale `--txf:#5f6774`** that the
  rest of the app has moved off, so the clip editor's 8–10px secondary text
  remains at 3.41:1 while everything else clears. This commit introduced the
  drift. It also remains a dark island in light theme (pre-existing).
- **Gate** — `make gate` passed; changes confined to the 3 claimed files.

## Overall: **PASS-WITH-NITS**

The core tokenisation claims (PF-visual-4, -5, -15) are upheld and the token
ratios are correct. PF-visual-1/-2 are only partially true (they clear the
enumerated token surfaces but not the real light mixer strip; `#popClip` still
carries the old failing `--txf`), and PF-visual-10 introduced a real
specificity regression. None are gate-affecting; all are light-theme-only.

### Must-fix nits
1. **PF-visual-10 specificity clobber** — `html[data-theme="light"] .pill` and
   `.tbtn2` override `.pill.on` / `.tbtn2.rec` backgrounds; re-scope or re-add
   the state rules so the selected pill and record button keep their fills.
2. **`#popClip --txf`** — still `#5f6774` (3.41:1); update to `#8A93A3` or
   delete the re-declared block. This is the drift PF-visual-2 introduced.
3. **Light strip surface** — `.strip` has no light override, so its
   `--ac`/`--txf`/`--txd` labels (`2.59`/`2.63`/`3.32:1`) still fail AA; the
   PF-visual-1/-2 "clears AA" claim is only true off-strip.
4. **Hierarchy** — dark `--txf #8A93A3` ≈ `--txd #8C94A3`; consider lifting
   `--txd` or lowering `--txf` while keeping AA.

---

## Re-verification (pass 2)

Commit reviewed: `b605c64` (HEAD). Same method: independent WCAG script against
the ACTUAL new token values and real composited surfaces. `make gate` re-run:
**passed** (ruff, smoke-static, pytest 26, eslint, qmllint). Diff still confined
to the 3 files; no scope creep, no gate evasion.

### Nit 1 — specificity regression — **UPHELD**
Rescope uses `:not(...)` so the light resting rules simply **do not match** the
state elements; the state rules then apply on their own merits. Verified:
- Old `html[data-theme="light"] .pill` (0,2,1) > `.pill.on` (0,2,0) was the
  clobber. New `.pill:not(.on)` / `.tbtn:not(.on)` / `.tbtn2:not(.rec)` cannot
  match `.on`/`.rec` elements at all → `.pill.on` and `.tbtn2.rec` keep their
  accent/red `color-mix` fills in light theme.
- `.tbtn.on.g/.r` (0,3,0) unchanged and unaffected.
- New `:where()` strip rule is `html[data-theme="light"] :where(.strip)` =
  **(0,1,1)**; `.strip.master` / `.strip.mic` are (0,2,0) → **tints still win**
  (confirmed by specificity compare).
- Swept every other light rule for state clobber: `.row/.block/.arow/.rack/
  .swpill/.scard/.eq/.wtrimz` expose no `.on/.rec/.active/[aria-pressed]`
  variants they could beat; `.strip` has only `.master/.mic/.dragover` (all
  0,2,0, safe). No other clobber found.

### Nit 2 — `#popClip` text tokens — **UPHELD**
Now `--txd:#A6AFBD; --txf:#8A93A3`, internally consistent with `:root`.
On the clip editor's dark-island surfaces (its own `--bg #0B0D11`,
`--s3 #232a35`):
- `--txf #8A93A3`: **6.28** on `--bg`, **4.66** on `--s3` (was 3.41/2.53) — AA.
- `--txd #A6AFBD`: **8.79** / **6.53** — AA.
Still **no light override** in `#popClip` (PF-visual-12, out of scope): in light
theme the clip editor remains a dark island — noted, not a regression.

### Nit 3 — light strip surface — **UPHELD** (claimed pairs exact) + residuals
Rule `html[data-theme="light"] :where(.strip){background:rgba(0,0,0,.03)}`
composites over the `#frame` gradient (`linear-gradient(180deg,var(--win),var(--bg))`);
worst case over `--bg` → **#E2E5EB**. Confirmed exactly:
| token | claim | mine |
|---|---|---|
| light `--txd #4E5765` | 5.79 | **5.79** |
| light `--txf #5E6673` | 4.59 | **4.59** |
| light `--ac #1A6BA3` (default) | 4.53 | **4.53** |
| light `--tx #1B2028` | — | 12.96 |
- Master strip tints preserved (5% accent over gradient): all 9 ramps
  **4.54–6.04** (worst default `#1A6BA3` = 4.54). Mic tint preserved;
  `--amber-ink #8A5A12` = **4.88** on the mic strip (claim 4.7), **4.69** on the
  plain strip.
- **Residual AA failures still on the strip (not among the 3 claimed tokens):**
  - `.fcLab.m{color:var(--green)}` "M/VOL" label → `#6FD68A` on `#E2E5EB` =
    **1.43:1** (dark theme 10.80) — needs a `--green-ink` like `--amber-ink`.
  - `.tbtn` "STR/MUTE" label `--txf` on its own light ink fill
    (`rgba(0,0,0,.05)` over strip = `#d7dadf`) = **4.13:1** — below AA.
    (Both were worse before pass 2 — 1.18 and 2.37 — so pass 2 improved, not
    regressed; but the blanket "strip labels clear 4.5" is not fully true.)
- **Edge case — `data-finish="blur"`:** `html[data-finish="blur"] #frame` uses a
  hard-coded *dark* gradient (`rgba(18,22,29,.72)→rgba(11,13,17,.78)`) that is
  **not theme-scoped**. In light+blur the "light" strip composites to **~#3a3c41**
  and all light text fails: `--tx` **1.48**, `--txf` **1.90**, `--ac` **1.93**.
  Pre-existing (dark text on a dark frame) and `finish` is independently
  selectable/persisted (`store.js` DEFAULTS), but it refutes the absolute
  "the light strip is now a light surface".

### Nit 4 — dark `--txd` lift — **UPHELD**
`#A6AFBD`: **8.79** on `--bg` (claim 8.79→8.8), **6.53** on `--s3` (claim 6.5);
`--txf #8A93A3` unchanged **6.28 / 4.66**. Hierarchy restored:
lum tx 0.70 > txd 0.42 > txf 0.29; **txd/txf = 1.40** (claim 1.40), tx/txd 1.57.

### Regression sweep
- `--txd` is text-only in the app; the sole non-text uses are the two
  `#popClip .sw::after` switch knobs (`background:var(--txd)`) — lighter knob vs
  the dark track, no failure. No other dark pair fails.
- The strip lightening improved (not worsened) `--txf`/`--ac` on the strip.
- Visual nit: master strip (`#dfe6ee`) and plain strip (`#E2E5EB`) are now nearly
  the same lightness — differentiation rests on the accent `.sname` text.
- Margins are razor-thin (`--ac` 4.53, `--txf` 4.59): any future strip tint or
  frame-gradient change drops them under AA.

## Overall (pass 2): **PASS-WITH-NITS**
All four prior nits are addressed and their claimed ratios reproduce exactly
(nit 3 with residual off-claim failures). No new regression was introduced by
`b605c64`; gate passes. Remaining AA gaps are pre-existing surfaces the fix
didn't touch.

### Must-fix nits (updated)
1. `.fcLab.m` green label on the light strip = **1.43:1** — add `--green-ink`
   (mirror `--amber-ink`).
2. `.tbtn` STR/MUTE label = **4.13:1** in light — darken its text or drop the
   ink fill on the toggle.
3. `html[data-finish="blur"] #frame` is theme-blind → light+blur fails all text
   (`1.5–1.9:1`); gate the dark gradient to dark theme or add a light variant.
4. Razor-thin margins (`--ac` 4.53, `--txf` 4.59) — add headroom.
5. `#popClip` still lacks a light override (PF-visual-12, out of scope).
