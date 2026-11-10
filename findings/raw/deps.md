# Findings — deps / packaging hardening (scout: deps)

All findings verified against commit `9bb9305` on a fresh checkout of the
worktree. Empirical wheel contents were obtained by copying the tree to
`/tmp/opencode/pkgtest` and running `python3 -m pip wheel . --no-deps
--no-build-isolation` (read-only w.r.t. the repo; no files were changed in the
project). No network was required.

---

### PF-deps-1 — pip wheel ships only `web/index.html`; all CSS/JS/IMG are dropped
- **severity**: critical
- **concern**: deps
- **location**: pyproject.toml:43
- **evidence**: `"pulseforge.web" = ["*.html", "*.js", "*.css", "*.vrmanifest"]`.
  The panel lives in subdirectories (`pulseforge/web/js/**`, `pulseforge/web/css/**`,
  `pulseforge/web/img/`). `setuptools` `package_data` globs are per-package and do
  **not** recurse: `fnmatch('js/core/api.js', '*.js') == False` and
  `fnmatch('css/app.css', '*.css') == False`. A locally built wheel contains
  exactly `pulseforge/web/index.html` and no `.css`/`.js`/`.png`:
  `python -c "... print([n for n in names if n.endswith(('.css','.js','.onnx'))])" -> []`.
  `index.html` references `css/tokens.css`, `css/app.css` and 24 `js/**/*.js`
  files (pulseforge/web/index.html:7-8,203-226).
- **why**: The README's primary install path is `pip install .` (README.md:127).
  An installed wheel starts the web server (launch.py → backend/web_server.py) with
  `_web_dir = <site-packages>/pulseforge/web` (web_server.py:233) containing only
  `index.html`, so every script/style request 404s (`_serve_static`, web_server.py:638-649)
  and the default QtWebEngine host renders a blank/broken UI.
- **fix**: Ship the recursive tree. Either add per-package data for the discovered
  namespace packages (`"pulseforge.web.js.core"`, `"pulseforge.web.js.shell"`, …)
  or, simpler, add a `MANIFEST.in` with `recursive-include pulseforge/web *` and set
  `[tool.setuptools] include-package-data = true`; verify with a wheel listing that
  `pulseforge/web/css/*.css` and `pulseforge/web/js/**/*.js` are present.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-deps-2 — pip wheel omits the DeepVQE ONNX model; AI denoise silently off
- **severity**: critical
- **concern**: deps
- **location**: pyproject.toml:40-44
- **evidence**: `pulseforge/models/deepvqe.onnx` is tracked (`git ls-files
  pulseforge/models` → `pulseforge/models/deepvqe.onnx`, 2323370 bytes) but there is
  **no** `"pulseforge.models"` entry in `[tool.setuptools.package-data]` (only
  `pulseforge.qml`, `pulseforge.qml.components`, `pulseforge.web`, `pulseforge`).
  The built wheel contains no `.onnx` file. Runtime resolves it at
  `_MODEL_PATH = Path(__file__).resolve().parent.parent / "models" / "deepvqe.onnx"`
  (pulseforge/backend/deepvqe.py:39) and bails with `"model not found: …"`
  (deepvqe.py:86-88).
- **why**: On any `pip install .` or `make install`, the AI denoise feature is
  dead — the user sees no error until they enable it, then it is simply disabled.
  The repo ships the binary but the installer never places it.
- **fix**: Add `"pulseforge.models" = ["*.onnx"]` to `[tool.setuptools.package-data]`
  (the namespace package `pulseforge.models` is already discovered), or add the
  model via `[tool.setuptools.data-files]` / MANIFEST; assert presence in a wheel
  listing.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-deps-3 — `make install` errors out on the web directory (`omitting directory`)
- **severity**: high
- **concern**: bug
- **location**: Makefile:48
- **evidence**: `install -m644 $(PKG_DIR)/web/* $(DESTDIR)$(PYTHON_SITE)/pulseforge/web/`.
  `$(PKG_DIR)/web/*` expands to files **and** the directories `css/`, `js/`, `img/`.
  Reproduced in a scratch tree: `install -m644 src/* dst` →
  `install: omitting directory 'src/sub'` and exit status `1`. GNU `install`
  aborts the whole target on the first directory argument.
- **why**: `sudo make install` (README.md:148, the documented system-install path)
  fails partway: the web panel is never installed and, because `make` stops the
  recipe, later steps (`.desktop`, icons, wrapper) may be skipped depending on
  ordering, leaving a broken system install. There is also no `pulseforge/models`
  copy anywhere in the target, so even a "successful" run omits the ONNX model
  (see PF-deps-2).
- **fix**: Create the subdirs and copy recursively, e.g.
  `install -d …/web/css …/web/js …/web/img`, `cp -r $(PKG_DIR)/web/. $(DESTDIR)…/web/`,
  and add a `models` dir + `install -m644 $(PKG_DIR)/models/*.onnx …/models/`.
  Verify with `make install DESTDIR=$(mktemp -d)`.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

---

### PF-deps-4 — installed entry points run the retired QML UI, not the default host launcher
- **severity**: high
- **concern**: bug
- **location**: pyproject.toml:31
- **evidence**: `[project.scripts] pulseforge = "pulseforge.main:main"` (and
  `pulseforge-gui` at pyproject.toml:34). `pulseforge.main:main` builds a
  `QQmlApplicationEngine` and loads `qml/Main.qml` (pulseforge/main.py:2282-2291).
  The default launch path is the QtWebEngine host via `pulseforge.launch:main`
  (pulseforge.sh:89 → `exec python3 -m pulseforge.launch`; launch.py:1-11,86
  document "default: host"). The Makefile wrapper likewise hardcodes the QML
  entry: Makefile:54 `exec python3 -u -m pulseforge.main "$$@"`.
- **why**: README.md:127-132 tells users to `pip install .` then run `pulseforge`,
  but that gives the retired QML UI, contradicting the documented P7 default and
  the web panel. The two launch paths diverge between source-run and installed-run.
- **fix**: Point both scripts (and the Makefile wrapper) at `pulseforge.launch:main`
  so `pip install .` + `pulseforge` matches `./pulseforge.sh`.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

---

### PF-deps-5 — hard-coded absolute dev-machine path in shipped source
- **severity**: high
- **concern**: hardening
- **location**: pulseforge/main.py:2238
- **evidence**: `icon_path = Path("/home/snow/.openclaw/workspace/sonar-linux/Icon.png")`
  (identical fallback again at pulseforge/main.py:2306). This is the sonar-linux
  scout workspace path, embedded in a distributable module.
- **why**: On any other machine the fallback resolves to a path that cannot exist;
  the app silently loses its window/tray icon when `pulseforge/Icon.png` is absent.
  It also leaks the author's private directory layout into a public package.
- **fix**: Resolve relative to the package only (`Path(__file__).parent / "Icon.png"`),
  drop the absolute fallback, and fall back to `QIcon.fromTheme("pulseforge")`.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

---

### PF-deps-6 — onnxruntime and ffmpeg used at runtime but absent from declared dependencies
- **severity**: high
- **concern**: deps
- **location**: pyproject.toml:24-28
- **evidence**: `dependencies = ["PySide6>=6.6", "numpy>=2.0", "Pillow>=10.0"]`.
  `onnxruntime` is only a local optional import — `import onnxruntime as ort  #
  noqa: local import — optional dependency` (pulseforge/backend/deepvqe.py:82) — and
  `ffmpeg` is shelled out by name: `["ffmpeg", "-v", "error", "-i", path, …]`
  (pulseforge/backend/soundboard.py:2640). Both are listed only in prose
  (README.md:100-101,205-206); neither is in `dependencies` nor in
  `[project.optional-dependencies]` (pyproject.toml:52-53).
- **why**: `pip install .` succeeds but yields a build where AI denoise and
  soundboard publishing are non-functional with no install-time signal. Users get
  a half-working app and must reverse-engineer the README to find the gap.
- **fix**: Declare onnxruntime in a named extra (e.g.
  `[project.optional-dependencies] ai = ["onnxruntime>=1.17"]`) and, at startup,
  surface `shutil.which("ffmpeg") is None` to the UI/logs instead of failing at the
  first publish. Keep ffmpeg a documented system package.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-deps-7 — no upper bounds, no lockfile, no hashes for Python deps
- **severity**: medium
- **concern**: deps
- **location**: pyproject.toml:24-28
- **evidence**: all three runtime deps are open-ended lower bounds:
  `"PySide6>=6.6"`, `"numpy>=2.0"`, `"Pillow>=10.0"`; `[build-system]
  requires = ["setuptools>=61.0"]` (pyproject.toml:2) likewise. `ls` shows only
  `package-lock.json` (JS) — there is no `requirements*.txt`, `uv.lock`,
  `poetry.lock`, or `pylock.toml` anywhere in the repo.
- **why**: `pip install .` resolves to whatever PyPI serves that day; a future
  PySide6/numpy major can break the audio DSP path (numpy 2.x ABI changes already
  matter for compiled extensions) with no reproducible pin. Installs are not
  byte-reproducible (no hashes).
- **fix**: Add a committed lockfile (`uv lock` → `uv.lock`, or `pip-compile`
  with `--generate-hashes`) and install from it in CI/dev; at minimum add sensible
  upper bounds (`PySide6>=6.6,<7`, `numpy>=2.0,<3`).
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-deps-8 — `pulseforge.web` package-data key is largely dead config
- **severity**: medium
- **concern**: deps
- **location**: pyproject.toml:43
- **evidence**: `[tool.setuptools.packages.find]` (pyproject.toml:36-38) resolves,
  with default `namespaces = true`, to `['pulseforge', 'pulseforge.backend',
  'pulseforge.models', 'pulseforge.qml', 'pulseforge.qml.components',
  'pulseforge.web', 'pulseforge.web.js', 'pulseforge.web.css', 'pulseforge.web.img',
  'pulseforge.web.js.core', 'pulseforge.web.js.shell', 'pulseforge.web.js.editors',
  'pulseforge.web.js.mic', 'pulseforge.web.js.panels']` (verified with
  `find_namespace_packages`). The single `"pulseforge.web"` pattern only governs the
  top-level `web/` dir; the eight `pulseforge.web.*` sub-packages it creates have no
  data patterns, so their files are dropped.
- **why**: Reinforces PF-deps-1 at the config level: authors adding `"pulseforge.web"`
  patterns reasonably expect the panel to ship, but the data keys silently do not
  cover the sub-packages. Future additions under `web/` will also miss packaging.
- **fix**: Cover each discovered sub-package (or switch to `include-package-data =
  true` + `MANIFEST.in` `recursive-include pulseforge/web *`), and add a test that
  asserts the built wheel contains the panel's css/js.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-deps-9 — Makefile resolves site-packages at parse time and ships a QML wrapper
- **severity**: medium
- **concern**: hardening
- **location**: Makefile:12
- **evidence**: `PYTHON_SITE = $(shell python3 -c "import site; print(site.getsitepackages()[0])")`
  is evaluated when `make` starts, with whatever `python3` is first on `PATH`; the
  wrapper it writes is `exec python3 -u -m pulseforge.main "$$@"` (Makefile:53-54).
  TODO.md:64-69 already records that a stale system install at
  `/usr/lib/python3.14/site-packages/pulseforge/` exists and is "deferred: needs sudo".
- **why**: Under `sudo`, `PATH`/`python3` may differ from the user's environment, so
  the package can land in a site-packages dir the launching `python3` does not
  import (the exact class of stale-install confusion documented in TODO.md). The
  wrapper also launches the retired QML UI (see PF-deps-4), so a system install and
  a repo run disagree about which UI is default.
- **fix**: Compute `PYTHON_SITE` lazily/with an explicit interpreter, or accept
  `PYTHON_SITE` as an override; change the wrapper to
  `python3 -u -m pulseforge.launch "$@"`; document `sudo make uninstall` to clear
  the stale tree.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

---

### PF-deps-10 — shipped source references a `pf-redesign/` tree that does not exist
- **severity**: low
- **concern**: hardening
- **location**: pulseforge.sh:88
- **evidence**: stale pointers to the removed neighbouring project remain in shipped
  files: pulseforge.sh:88 "See pf-redesign/P7-CUTOVER-REPORT.md"; launch.py:11
  "see ``pf-redesign/P7-CUTOVER-REPORT.md``"; ui_host.py:9
  "``pf-redesign/spike/{run.py,spike3.py,spike_multi.py}``" and ui_host.py:184
  "Reproduce exactly what pf-redesign/spike/run.py does"; web_server.py:1512
  "see pf-redesign/EDITOR-REDESIGN-SPEC.md"; plus JS/CSS comments
  (web/js/mic/spectrum.js:3, web/js/panels/soundboard.js:4, web/css/app.css:564-565).
  `ls` of the repo root shows no `pf-redesign/` directory; none of those docs are
  tracked.
- **why**: Non-functional now, but dead references to a deleted tree mislead anyone
  reading the code on a fresh clone and signal unfinished migration; they are the
  "leftover references" the hardening pass is meant to clear.
- **fix**: Replace with in-repo doc paths (e.g. docs/) or delete the parentheticals;
  keep the launch rollback note but point it at the actual command, not a missing report.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

---

### PF-deps-11 — eslint config ignores a scratch file that does not exist
- **severity**: low
- **concern**: hardening
- **location**: eslint.config.mjs:17
- **evidence**: `ignores: ["node_modules/**", "pulseforge/web/img/**", "_check_sqlite.js"]`.
  The scratch file `_check_sqlite.js` is not present (`find . -name _check_sqlite.js`
  → nothing), not tracked (`git log --all -- _check_sqlite.js` → no commits), and the
  only occurrence is this one line. There is also an empty, untracked top-level
  `web/` directory (`ls -la web/` → only `.`/`..`).
- **why**: A dangling ignore is a leftover from the redesign work and hides nothing;
  if a file with that name reappears it will be silently unlinted. Harmless today but
  it is exactly the kind of scratch artifact that should not ship.
- **fix**: Remove the `_check_sqlite.js` entry (and the empty `web/` dir); if a real
  scratch script is still used locally, keep it out of the repo via `.gitignore` instead.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

---

### PF-deps-12 — declared/dev/CI Python versions diverge (dev 3.14, tested 3.11 & 3.13)
- **severity**: low
- **concern**: deps
- **location**: pyproject.toml:10
- **evidence**: `requires-python = ">=3.11"`; CI matrix `python-version: ["3.11",
  "3.13"]` (.github/workflows/gate.yml:26-28); the dev machine and `.venv` both run
  `Python 3.14.9` (`python3 --version`, `.venv/bin/python --version`). README claims
  only "Python 3.11+" (README.md:97,203).
- **why**: The environment actually used for development (3.14) is not exercised by
  the gate, so a 3.14-only regression (stdlib/dep behaviour) would pass CI. The
  stated support range is also unverified above 3.13.
- **fix**: Add `"3.14"` to the CI matrix (or pin the dev interpreter to a tested
  version) and state the tested range explicitly in README/pyproject classifiers.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-deps-13 — `web-lint` gate step assumes a pre-installed JS toolchain
- **severity**: low
- **concern**: hardening
- **location**: Makefile:146
- **evidence**: `@npx --no-install eslint "pulseforge/web/**/*.js"`. `--no-install`
  means eslint must already exist in `node_modules` (populated only by `make
  web-deps` → `npm install`, Makefile:120-121). By contrast `qml-lint` guards its
  tool: `if command -v qmllint …; else echo "qmllint not installed — skipping"`
  (Makefile:150-158). On a fresh clone `node_modules/` is absent (it is `.gitignore`d,
  .gitignore:36), so `make gate` fails on `web-lint` until `npm` has run.
- **why**: `make gate` is documented as the merge criterion (docs/QUALITY-GATE.md:3-9);
  a fresh-clone run without `make dev-install` fails for a toolchain reason rather
  than a code defect, which is confusing and breaks the "offline, hardware-free"
  promise if npm cannot reach the registry.
- **fix**: Emit a clear precondition check/message when `node_modules/.bin/eslint`
  is missing (or auto-run `npm ci` once), mirroring the graceful `qmllint` guard.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open
