# Adversarial verification — packaging (fix/packaging)

Verifier: adversarial. Scope: PF-deps-1,2,3,4,5,6,8 + PF-architecture-1,2,3.
Worktree verified: `/home/snow/.local/share/opencode/worktree/3746ed/fix-packaging`
Diff base: `chore/safety-net` ; HEAD = `c318284`. (`findings/DECISIONS.md` deletion is a
base-offset artifact, ignored as instructed.)

Method: built an sdist AND a wheel in a scratch copy (`/tmp/opencode/vfy`), built a
second wheel *from the sdist*, installed the wheel into a fresh venv, ran
`make install DESTDIR=...` twice, grepped the whole tree, and ran `make gate`.

Artifacts produced by the verifier (all outside the repo):
`/tmp/opencode/artifacts/pulseforge-1.2.0-py3-none-any.whl`,
`/tmp/opencode/artifacts/pulseforge-1.2.0.tar.gz`, `/tmp/opencode/vfy-inst`,
`/tmp/opencode/vfy-fresh`.

---

## PF-deps-1 — wheel ships full web panel (css/js/img) — UPHELD

Evidence:
- `pyproject.toml` now sets `include-package-data = true`, adds `MANIFEST.in`
  (`recursive-include pulseforge/web *`), and rewrites the glob to
  `"pulseforge.web" = ["index.html", "css/*.css", "js/**/*.js", "img/*"]`.
- Wheel listing: 33 `pulseforge/web/**` files — `css/app.css`, `css/tokens.css`,
  29 `.js`, `img/logo.png`, `index.html` (the base had only `index.html`).
- Wheel-from-sdist listing is identical (css + 29 js).
- Installed into a fresh venv (`pip install --no-deps`):
  `pulseforge/web/css/app.css`, `js/shell/boot.js`, `index.html` all present.
- Runtime path resolves: `ws._web_dir = Path(__file__).parent.parent / "web"` and
  `web/index.html`, `web/css/app.css`, `web/js/shell/boot.js` all `exists: True`.
Attempted falsification (namespace sub-packages dropping their data, globs not
recursing, sdist/wheel divergence): all failed to produce a counterexample.
Verdict: UPHELD.

## PF-deps-2 — wheel ships the DeepVQE ONNX model — UPHELD

Evidence:
- `"pulseforge.models" = ["*.onnx"]` added; `MANIFEST.in` has
  `include pulseforge/models/*.onnx`.
- Wheel contains `pulseforge/models/deepvqe.onnx`; sdist contains it; wheel built
  from sdist contains it. Fresh-venv install has the 2323370-byte file.
- Runtime resolution verified by import:
  `deepvqe._MODEL_PATH = <site-packages>/pulseforge/models/deepvqe.onnx` →
  `exists: True`.
Verdict: UPHELD.

## PF-deps-3 — `make install` no longer aborts on `web/` and is idempotent — UPHELD

Input/command: `make install DESTDIR=/tmp/opencode/vfy-inst`
Output: `EXIT=0` (no `install: omitting directory` line).
- Full installed tree: `find $INST -type f` = 65 files, **exactly equal** to the
  source tree (65 files); `comm` diff empty in both directions. Includes
  `pulseforge/ui_host.py`, `pulseforge/web/js/**`, `pulseforge/web/css/**`,
  `pulseforge/web/img/logo.png`, `pulseforge/models/deepvqe.onnx`, and every
  `pulseforge/qml/**` file.
- Second run: `EXIT=0`, file list byte-identical (`diff` clean), no error lines.
Attempted falsification (missing runtime file, non-idempotent re-copy): no
counterexample found.
Verdict: UPHELD.

## PF-deps-4 — installed entry points run the host launcher — UPHELD

Evidence:
- `pyproject.toml`: `pulseforge = "pulseforge.launch:main"` and
  `pulseforge-gui = "pulseforge.launch:main"`. No remaining reference to
  `pulseforge.main:main` in `pyproject.toml`.
- Wheel `entry_points.txt`:
  `[console_scripts] pulseforge = pulseforge.launch:main`,
  `[gui_scripts] pulseforge-gui = pulseforge.launch:main`.
- In the fresh venv: `import pulseforge.launch` OK; `inspect.signature(main)`
  = `()` (zero parameters); `entry_points(group='console_scripts')['pulseforge'].load()`
  returns the function.
- Makefile wrapper: `exec python3 -u -m pulseforge.launch "$@"` (was
  `-m pulseforge.main`).
- `pulseforge.sh:89` still execs `python3 -m pulseforge.launch` — consistent, not
  broken by the change. README's `pip install .` → `pulseforge` (README.md:127)
  now reaches the documented host default.
Verdict: UPHELD.

## PF-deps-5 — hard-coded dev-machine path removed — UPHELD (with a nit)

Evidence:
- `pulseforge/main.py` diff removes both
  `Path("/home/snow/.openclaw/workspace/sonar-linux/Icon.png")` fallbacks; both
  icon sites now use `Path(__file__).parent / "Icon.png"` and else
  `QIcon.fromTheme("pulseforge")` (the latter resolves to the installed
  `hicolor/.../apps/pulseforge.png` theme name).
- Whole-tree grep for `/home/snow` finds zero hits under shipped source
  (`pulseforge/`, `tools/`, `Makefile`, `pyproject.toml`, `pulseforge.sh`) and
  no other absolute dev path (`/Users/`, `.wt/`, `/tmp/opencode`).
- Remaining `/home/snow` hits are only: `.git/*` (gitdir), `findings/raw/deps.md`
  (the finding itself), and `CHANGES.md` (historical shell transcripts).
Nit: `CHANGES.md` still embeds dev-machine `/home/snow/.openclaw/...` lines
(changelog prose, not source). It is **not** shipped in the sdist (verified: no
`CHANGES.md`/`CHANGELOG.md`/`TODO.md` in the tarball) and carries no runtime
effect. Optional cleanup for PF-architecture-14, not a deps-5 defect.
Verdict: UPHELD.

## PF-deps-6 — onnxruntime declared + ffmpeg surfaced — SUSPECT (partial)

What was implemented:
- `[project.optional-dependencies] ai = ["onnxruntime>=1.17"]` added; wheel
  metadata carries `Requires-Dist: onnxruntime>=1.17; extra == "ai"`. The
  dependency is now *declared*.

What was NOT implemented (the second half of the prescribed fix):
- The finding's fix also requires: "at startup, surface
  `shutil.which("ffmpeg") is None` to the UI/logs instead of failing at the first
  publish." `grep -rn "shutil.which" pulseforge/` → **no hits**. No startup
  signal was added; ffmpeg absence still only fails at first publish.
- The new `[ai]` extra is undocumented: `grep "\[ai\]" README.md` → no hits;
  README still only says `pip install .` (127) with a prose `pip install
  onnxruntime` (100). So the "half-working app with no install-time signal"
  remains for anyone following the README.
Assessment: the packaging side is genuinely improved, but "fixed" overstates the
result — one of the two prescribed changes is absent and the other is
undiscoverable from the docs. Not a blocker for a packaging branch (the ffmpeg
surfacing is runtime behavior), but the finding should not be closed as fully
fixed without the README pointer and/or the ffmpeg guard.
Verdict: SUSPECT.

## PF-deps-8 — `pulseforge.web` package-data no longer dead — UPHELD

Evidence:
- The stale `["*.html","*.js","*.css","*.vrmanifest"]` (with the deleted
  `.vrmanifest`) is replaced by `["index.html","css/*.css","js/**/*.js","img/*"]`,
  and `include-package-data = true` + `MANIFEST.in recursive-include
  pulseforge/web *` covers every discovered namespace sub-package.
- Both build modes verified: wheel-from-source and wheel-from-sdist each contain
  `css/*` (2), `js/**` (29), `img/*` (1), `index.html`; sdist carries the same
  under `pulseforge/web/**`. So the config is correct for setuptools *and* the
  sdist.
Verdict: UPHELD.

## PF-architecture-1 — install surfaces converge on the selector — UPHELD

Same evidence as PF-deps-4 (entry points + Makefile wrapper all →
`pulseforge.launch`). Both install surfaces and the repo launcher now agree.
Verdict: UPHELD.

## PF-architecture-2 — `make install` ships `ui_host.py` + recursive `web/` — UPHELD

Evidence (from `make install DESTDIR=/tmp/opencode/vfy-inst`):
- `pulseforge/ui_host.py` is present in the installed tree; the exact
  source↔installed file-set diff is empty (65 = 65).
- `web/` is copied with `cp -r pulseforge/web/. …/web/`, so `css/`, `js/**`,
  `img/` land (the old bare `install … web/*` emitted `omitting directory`).
- On a real (non-DESTDIR) install the wrapper `exec python3 -u -m
  pulseforge.launch` + present `ui_host.py` + present web assets compose into a
  renderable host UI.
Verdict: UPHELD.

## PF-architecture-3 — package-data reaches JS/CSS, dead `.vrmanifest` dropped — UPHELD

Same evidence as PF-deps-8: recursive globs + `include-package-data` +
`MANIFEST.in` deliver the panel in wheel and sdist; the deleted
`manifest.vrmanifest` glob is gone. (The fixer chose the "recursive globs +
MANIFEST" option rather than reinstating `web/__init__.py`; the empirical build
shows the namespace-package route works.)
Verdict: UPHELD.

---

## Cross-cutting checks

- **Gate run by verifier:** `make gate` → `ruff check .` "All checks passed!",
  static bridge guard OK (54/54), `pytest` 6 passed, eslint clean, `qmllint: all
  QML clean`; overall `GATE_EXIT=0` / "gate passed".
- **No gate evasion / scope creep:** `git diff --name-only` = `MANIFEST.in`,
  `Makefile`, `pulseforge/main.py`, `pyproject.toml` (+ the ignored
  `findings/DECISIONS.md`). `tests/`, `.github/`, `eslint.config.mjs`, the ruff
  `select` set and all gate targets are untouched — no rules or tests weakened.
- **No accidental inclusion/exclusion:** wheel package files = 65, source files =
  65, set difference empty in both directions (including the namespace packages
  `pulseforge.web.js.*`). `find_packages`/`packages.find` config adds nothing
  spurious and drops nothing.

## Overall: PASS-WITH-NITS

All ten claimed fixes hold up under empirical build/install/sdist falsification,
except **PF-deps-6**, which is only half-implemented (extra declared, but the
prescribed ffmpeg-absence startup signal is absent and the `[ai]` extra is
undocumented). Nothing regressed; `make gate` passes; no gate weakening; no
absolute dev paths remain in shipped source.

Must-fix nit:
1. PF-deps-6: either add a README pointer to the `.[ai]` extra (e.g.
   "`pip install .[ai]` for AI denoise") and/or implement the
   `shutil.which("ffmpeg")` startup signal, or downgrade the finding to
   "partially fixed" rather than "fixed".
