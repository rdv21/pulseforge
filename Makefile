PREFIX ?= /usr
DESTDIR ?=

PKG_DIR = pulseforge
QML_DIR = $(PKG_DIR)/qml
QML_CMP = $(QML_DIR)/components
BACKEND_DIR = $(PKG_DIR)/backend
ICON = Icon.png
DESKTOP = pulseforge.desktop

# Detect Python site-packages
PYTHON_SITE = $(shell python3 -c "import site; print(site.getsitepackages()[0])")

.PHONY: install uninstall smoke smoke-static

# API smoke guard — vendored at tools/api_smoke.py (see docs/QUALITY-GATE.md).
# WHY: a bulk edit once deleted a 2-line method (`is_recording_enabled`) while
# inserting another, so GET /api/soundboard/recording 500'd (AttributeError)
# under the generic "Unknown endpoint" shape. `smoke` GET-sweeps every read
# route derived from web_server.py against a RUNNING app. `smoke-static` is the
# no-app-needed half and is part of `make gate`; it is pure text inspection and
# covers (a) main.py `self._soundboard.*` -> soundboard.py, (b) web_server.py
# `bridge.*` -> main.py slots, (c) `getattr` feature-detected names, and
# (d) route integrity + `/api/...` client-target vs server-route cross-check.
SMOKE = python3 tools/api_smoke.py

smoke:
	$(SMOKE)

# Static checks only — no running app required. Includes the web_server.py ->
# main.py bridge-slot guard (PF-architecture-6) and the write-route/client
# cross-check (PF-bug-7).
smoke-static:
	$(SMOKE) --static-only

install:
	# Install Python package
	install -d $(DESTDIR)$(PYTHON_SITE)/pulseforge
	install -d $(DESTDIR)$(PYTHON_SITE)/pulseforge/backend
	install -d $(DESTDIR)$(PYTHON_SITE)/pulseforge/qml
	install -d $(DESTDIR)$(PYTHON_SITE)/pulseforge/qml/components
	install -d $(DESTDIR)$(PYTHON_SITE)/pulseforge/web
	install -d $(DESTDIR)$(PYTHON_SITE)/pulseforge/models
	install -m644 $(PKG_DIR)/__init__.py $(DESTDIR)$(PYTHON_SITE)/pulseforge/
	install -m644 $(PKG_DIR)/main.py $(DESTDIR)$(PYTHON_SITE)/pulseforge/
	install -m644 $(PKG_DIR)/launch.py $(DESTDIR)$(PYTHON_SITE)/pulseforge/
	install -m644 $(PKG_DIR)/ui_host.py $(DESTDIR)$(PYTHON_SITE)/pulseforge/
	install -m644 $(PKG_DIR)/Icon.png $(DESTDIR)$(PYTHON_SITE)/pulseforge/
	install -m644 $(BACKEND_DIR)/*.py $(DESTDIR)$(PYTHON_SITE)/pulseforge/backend/
	install -m644 $(QML_DIR)/*.qml $(DESTDIR)$(PYTHON_SITE)/pulseforge/qml/
	install -m644 $(QML_DIR)/*.png $(DESTDIR)$(PYTHON_SITE)/pulseforge/qml/
	install -m644 $(QML_CMP)/*.qml $(DESTDIR)$(PYTHON_SITE)/pulseforge/qml/components/
	install -m644 $(QML_CMP)/qmldir $(DESTDIR)$(PYTHON_SITE)/pulseforge/qml/components/
	install -m644 $(QML_DIR)/__init__.py $(DESTDIR)$(PYTHON_SITE)/pulseforge/qml/
	install -m644 $(QML_CMP)/__init__.py $(DESTDIR)$(PYTHON_SITE)/pulseforge/qml/components/
	# Web panel: css/js/img live in subdirectories, so copy the tree recursively
	# (`install $(PKG_DIR)/web/*` aborts on the directory arguments).
	cp -r $(PKG_DIR)/web/. $(DESTDIR)$(PYTHON_SITE)/pulseforge/web/
	install -m644 $(PKG_DIR)/models/*.onnx $(DESTDIR)$(PYTHON_SITE)/pulseforge/models/

	# Install executable wrapper (launches the default host UI, not retired QML)
	install -d $(DESTDIR)$(PREFIX)/bin
	@echo '#!/bin/bash' > $(DESTDIR)$(PREFIX)/bin/pulseforge
	@echo 'exec python3 -u -m pulseforge.launch "$$@"' >> $(DESTDIR)$(PREFIX)/bin/pulseforge
	@chmod +x $(DESTDIR)$(PREFIX)/bin/pulseforge

	# Install icon
	install -d $(DESTDIR)$(PREFIX)/share/icons/hicolor/256x256/apps
	install -d $(DESTDIR)$(PREFIX)/share/icons/hicolor/512x512/apps
	install -m644 $(ICON) $(DESTDIR)$(PREFIX)/share/icons/hicolor/256x256/apps/pulseforge.png
	@python3 -c "from PIL import Image; img=Image.open('$(ICON)'); img=img.resize((512,512),Image.LANCZOS); img.save('$(DESTDIR)$(PREFIX)/share/icons/hicolor/512x512/apps/pulseforge.png')"
	gtk-update-icon-cache $(DESTDIR)$(PREFIX)/share/icons/hicolor/ 2>/dev/null || true

	# Install .desktop file
	install -d $(DESTDIR)$(PREFIX)/share/applications
	@echo '[Desktop Entry]' > $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'Name=PulseForge' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'Comment=Virtual audio mixer with DSP mic processing for PipeWire' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'Exec=pulseforge' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'Icon=pulseforge' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'Terminal=false' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'Type=Application' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'Categories=AudioVideo;Audio;Mixer;' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'Keywords=audio;mixer;pipewire;sound;microphone;' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'StartupNotify=true' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	@echo 'StartupWMClass=pulseforge' >> $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	update-desktop-database $(DESTDIR)$(PREFIX)/share/applications/ 2>/dev/null || true

	@echo "PulseForge installed to $(DESTDIR)$(PREFIX)"

uninstall:
	rm -rf $(DESTDIR)$(PYTHON_SITE)/pulseforge
	rm -f $(DESTDIR)$(PREFIX)/bin/pulseforge
	rm -f $(DESTDIR)$(PREFIX)/share/icons/hicolor/*/apps/pulseforge.png
	rm -f $(DESTDIR)$(PREFIX)/share/applications/$(DESKTOP)
	gtk-update-icon-cache $(DESTDIR)$(PREFIX)/share/icons/hicolor/ 2>/dev/null || true
	update-desktop-database $(DESTDIR)$(PREFIX)/share/applications/ 2>/dev/null || true
	@echo "PulseForge uninstalled"

# ─────────────────────────────────────────────────────────────────────────────
# Quality gate — Wave 0 safety net. See docs/QUALITY-GATE.md.
#
#   make gate    <- THE merge criterion. Runs without audio hardware, a
#                   running app, or network access. Every branch must pass it.
#
#   make dev-install   one-time setup of the dev toolchain
#   make lint-broad    advisory: full rule-set report for triage
#   make typecheck     advisory: mypy (not yet a gate)
#   make format        advisory: ruff format (not enforced by the gate)
# ─────────────────────────────────────────────────────────────────────────────

VENV ?= .venv
PY   ?= $(VENV)/bin/python
RUFF ?= $(VENV)/bin/ruff
MYPY ?= $(VENV)/bin/mypy

# Broad advisory rule set for triage only — never used by the gate.
BROAD_RULES = E,W,F,I,UP,B,S,BLE,PLW,RUF,SIM,TRY,PIE

.PHONY: venv web-deps dev-install gate ruff-gate api-smoke api-smoke-static \
        test web-lint qml-lint lint lint-broad typecheck format

## venv: create the dev virtualenv (inherits system numpy/PySide6)
venv:
	python3 -m venv --system-site-packages $(VENV)
	$(VENV)/bin/pip install --upgrade pip
	$(VENV)/bin/pip install -e '.[dev]'

## web-deps: install the JS lint toolchain (eslint)
web-deps:
	npm install --no-audit --no-fund

dev-install: venv web-deps
	@echo "dev toolchain ready — run 'make gate'"

# ── the gate ────────────────────────────────────────────────────────────────
## gate: blocking check — ruff + bridge smoke + pytest + eslint + qmllint
gate: ruff-gate smoke-static test web-lint qml-lint
	@echo ""
	@echo "  gate passed"

## ruff-gate: correctness-only lint (zero baseline -> any hit is a regression)
ruff-gate:
	$(RUFF) check .

# Aliases for the smoke targets defined near the top of this file.
api-smoke: smoke
api-smoke-static: smoke-static

## test: pytest (legacy bridge + native tests)
test:
	$(PY) -m pytest -q

## web-lint: eslint over the web control panel
web-lint:
	@npx --no-install eslint "pulseforge/web/**/*.js"

## qml-lint: qmllint over every QML file (skips if qmllint is not installed)
qml-lint:
	@if command -v qmllint >/dev/null 2>&1; then \
		fail=0; \
		for f in $$(find pulseforge/qml -name '*.qml'); do \
			qmllint "$$f" || fail=1; \
		done; \
		if [ $$fail -eq 0 ]; then echo "qmllint: all QML clean"; else exit 1; fi; \
	else \
		echo "qmllint not installed — skipping"; \
	fi

# ── advisory (never blocks) ─────────────────────────────────────────────────
## lint-broad: full rule-set report for Wave 1 triage
lint-broad:
	-$(RUFF) check . --isolated --select $(BROAD_RULES) --statistics

## typecheck: mypy advisory (untyped codebase; not yet a gate)
typecheck:
	-$(MYPY) pulseforge

## format: apply ruff formatting (advisory)
format:
	$(RUFF) format .

## lint: alias for ruff-gate
lint: ruff-gate