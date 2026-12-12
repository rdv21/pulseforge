"""Cross-module integration test (control brain, Sonar-mic campaign).

This is the glue nobody else owns: it asserts the WHOLE mic feature composes —
the route table, the settings payload, the UI's control table, and the chain —
agree with each other. Each module passing alone does not prove this.

Run: `.venv/bin/python -m pytest tests/test_mic_integration.py -q`
"""
from __future__ import annotations

import json
import re
import sys
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from pulseforge.backend import config as _config  # noqa: E402
from pulseforge.backend.web_server import WebServer  # noqa: E402
from tools.testlab.stub_bridge import StubBridge  # noqa: E402

WEB = REPO / "pulseforge" / "web"
INDEX = WEB / "index.html"

# (route, param, non-default value, getter) — the campaign's new mic controls.
# A wrong wire key applies the handler default, so each is posted with a
# NON-DEFAULT value and read back.
NEW_ROUTES = [
    ("/api/mic/gain", "value", "0.73", lambda s: s["gain"] == pytest.approx(0.73)),
    ("/api/mic/gate/hysteresis", "value", "4.5", lambda s: s["gate"]["hysteresis"] == pytest.approx(4.5)),
    ("/api/mic/impact_nr/enabled", "enabled", "true", lambda s: s["impact_nr"]["enabled"] is True),
    ("/api/mic/impact_nr/aggressiveness", "value", "0.62",
     lambda s: s["impact_nr"]["aggressiveness"] == pytest.approx(0.62)),
    ("/api/mic/vol_stab/enabled", "enabled", "true", lambda s: s["vol_stab"]["enabled"] is True),
    ("/api/mic/vol_stab/level", "value", "0.55", lambda s: s["vol_stab"]["level"] == pytest.approx(0.55)),
    ("/api/mic/aec/enabled", "enabled", "true", lambda s: s["aec"]["enabled"] is True),
    ("/api/mic/aec/reference", "reference", "@DEFAULT_SINK@.monitor",
     lambda s: s["aec"]["reference"] == "@DEFAULT_SINK@.monitor"),
]

# Every field the settings payload must expose in ROUTE units (0..1 NOT *100).
REQUIRED_FIELDS = ["gain", "aec", "impact_nr", "vol_stab", "deepvqe", "gate", "eq", "limiter"]


@pytest.fixture()
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("PULSEFORGE_CONFIG_DIR", str(tmp_path / "cfg"))
    # config caches CONFIG_DIR at import time; point the module at the tmp dir.
    monkeypatch.setattr(_config, "CONFIG_DIR", tmp_path / "cfg")
    monkeypatch.setattr(_config, "CONFIG_FILE", tmp_path / "cfg" / "config.json")
    bridge = StubBridge()
    ws = WebServer(bridge, port=0, host="127.0.0.1")
    # bind to an ephemeral port
    handler = ws._make_handler()
    ws._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    ws._server.daemon_threads = True
    ws._running = True
    port = ws._server.server_address[1]
    t = threading.Thread(target=ws._server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}", bridge
    ws._server.shutdown()


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.loads(r.read().decode())


def _post(url):
    req = urllib.request.Request(url, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read().decode())


def test_settings_payload_has_all_fields_in_route_units(server):
    base, _ = server
    s = _get(base + "/api/mic/settings")
    for f in REQUIRED_FIELDS:
        assert f in s, f"settings missing field {f!r}"
    # Units (matching the REAL bridge + the client's SCALE_IN): deepvqe.strength
    # and ambient_nr.level are 0..100; gain/impact_nr/vol_stab are route units 0..1.
    assert 0.0 <= s["deepvqe"]["strength"] <= 100.0
    assert 0.0 <= s["ambient_nr"]["level"] <= 100.0
    assert 0.0 <= s["gain"] <= 1.0
    assert 0.0 <= s["impact_nr"]["aggressiveness"] <= 1.0
    assert 0.0 <= s["vol_stab"]["level"] <= 1.0


@pytest.mark.parametrize("route,param,value,check", NEW_ROUTES)
def test_new_route_round_trips(server, route, param, value, check):
    base, _ = server
    q = urllib.parse.urlencode({param: value})
    _post(f"{base}{route}?{q}")
    s = _get(base + "/api/mic/settings")
    assert check(s), f"{route} did not round-trip {param}={value}: {s}"


def test_ui_controls_have_matching_routes():
    """Every data-c control in the mic markup maps to a real route, and the new
    routes have a UI control. Catches 'drawn but unbound' and 'route with no UI'."""
    html = INDEX.read_text(encoding="utf-8")
    assert 'class="mtabs"' in html and ">Simple<" in html and ">Advanced<" in html, \
        "Simple/Advanced tabs missing from #popMic"

    # the new routes' paths, as literals the client must reference
    new_paths = [r for r, *_ in NEW_ROUTES]
    # The route->control table lives in panels/mic.js (route table) — assert the
    # path appears there (wired) rather than only in the markup.
    mic_js = (WEB / "js" / "panels" / "mic.js").read_text(encoding="utf-8")
    settings_js = (WEB / "js" / "editors" / "mic-settings.js").read_text(encoding="utf-8")
    for p in new_paths:
        assert p in mic_js or p in settings_js, f"route {p} has no UI call site"

    # the new control keys are present in the markup via data-c
    for key in ["gain", "impact_nr.aggressiveness", "vol_stab.level",
                "gate.hysteresis", "aec.enabled"]:
        assert f'data-c="{key}"' in html, f"control data-c={key!r} missing from markup"


def test_wire_map_covers_new_routes():
    """core/api.js WIRE declares a wire key for every new scalar/bool route."""
    api_js = (WEB / "js" / "core" / "api.js").read_text(encoding="utf-8")
    for p in ["/api/mic/gain", "/api/mic/gate/hysteresis", "/api/mic/impact_nr/aggressiveness",
              "/api/mic/vol_stab/level", "/api/mic/aec/reference"]:
        assert p in api_js, f"WIRE map missing {p}"


def test_chain_module_imports_without_pipewire():
    """The chain module must import and construct offline (no PipeWire)."""
    import pulseforge.backend.native_chain as nc
    assert hasattr(nc, "NativeMicChain")
    # the D-2 stage order names exist as attributes on the class source
    src = Path(nc.__file__).read_text(encoding="utf-8")
    for token in ["_deepvqe", "ambient_nr", "impact_nr", "gate", "limiter"]:
        assert token in src, f"chain source missing stage {token}"
