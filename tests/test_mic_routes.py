"""Route round-trip tests for the Sonar-mic-chain NEW routes (CAMPAIGN §4).

The route layer (``pulseforge/backend/web_server.py``) is exercised over real
HTTP against the REAL ``WebServer`` dispatching to the campaign's stub bridge
(``tools/testlab/stub_bridge.py``), which persists to the isolated config dir
(``PULSEFORGE_CONFIG_DIR``). This is the G3 route round-trip gate:

  * every NEW/changed route answers 200 on a POST;
  * a POST then a GET **round-trips the value** — we read it back and assert it
    changed, because a 200 alone proves nothing (CAMPAIGN rule §1.6);
  * at least one value that DIFFERS FROM THE DEFAULT is used per route, so a
    wrong wire key (which silently applies the handler's default) is caught —
    e.g. posting `value=0.73` and reading back 0.73, not the 0.4 default;
  * ``/api/mic/settings`` exposes every new field in ROUTE units (no 0..1 field
    pre-scaled by 100 — the SCALE_IN pitfall in ``sonar-mic-analysis/pf/ui.md``).

No PipeWire, no app, no audio.
"""
from __future__ import annotations

import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from pulseforge.backend import config
from pulseforge.backend.web_server import WebServer

# The stub bridge is campaign scaffolding; import it defensively so this test
# file still collects if the lab is ever moved (it must not, per the campaign).
try:
    from tools.testlab.stub_bridge import StubBridge
except Exception:  # pragma: no cover - only if scaffolding is missing
    StubBridge = None

pytestmark = pytest.mark.skipif(
    StubBridge is None, reason="tools/testlab/stub_bridge.py not available")


@pytest.fixture
def cfg_paths(tmp_path, monkeypatch):
    """Redirect every config path into a per-test tmp dir and reset the cache.

    Mirrors ``tests/test_web_auth.py`` so the lab's ``persist()`` never reads or
    writes the user's real config.
    """
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "ROUTING_FILE", tmp_path / "app-routing.json")
    monkeypatch.setattr(config, "EQ_PRESETS_DIR", tmp_path / "eq-presets")
    monkeypatch.setattr(config, "_CONFIG_CACHE", None)
    monkeypatch.setattr(config, "_ROUTING_CACHE", None)
    monkeypatch.setattr(config, "_GENERATED_WEB_TOKEN", None)
    monkeypatch.setattr(config, "_auto_detect_devices", lambda cfg: None)
    return tmp_path


@pytest.fixture
def lab(cfg_paths):
    """Boot the REAL WebServer + stub bridge on an ephemeral loopback port."""
    bridge = StubBridge()
    server = WebServer(bridge)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server._make_handler())
    httpd.daemon_threads = True
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield {"port": httpd.server_address[1], "bridge": bridge, "server": server}
    finally:
        httpd.shutdown()
        httpd.server_close()


def _request(port, path, method="GET"):
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path),
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _post(port, path, **params):
    """POST with params on the QUERY STRING only (CAMPAIGN rule §1.7)."""
    qs = urllib.parse.urlencode({k: v for k, v in params.items()})
    return _request(port, path + ("?" + qs if qs else ""), method="POST")


def _get_json(port, path):
    import json
    status, body = _request(port, path)
    assert status == 200, "GET %s -> %d (%r)" % (path, status, body[:200])
    return json.loads(body)


def _post_then_settings(port, path, **params):
    """POST a param, then read /api/mic/settings back (route units)."""
    status, body = _post(port, path, **params)
    assert status == 200, "POST %s -> %d (%r)" % (path, status, body[:200])
    return _get_json(port, "/api/mic/settings")


# ── every NEW route answers 200 ─────────────────────────────────────────────

NEW_POST_ROUTES = [
    ("/api/mic/gain", {"value": "0.5"}),
    ("/api/mic/aec/enabled", {"enabled": "true"}),
    ("/api/mic/aec/reference", {"reference": "pf.speaker.monitor"}),
    ("/api/mic/impact_nr/enabled", {"enabled": "true"}),
    ("/api/mic/impact_nr/aggressiveness", {"value": "0.6"}),
    ("/api/mic/vol_stab/enabled", {"enabled": "true"}),
    ("/api/mic/vol_stab/level", {"value": "0.7"}),
    ("/api/mic/gate/hysteresis", {"value": "4.5"}),
    ("/api/mic/eq/band", {"idx": "2", "freq": "1500", "gain": "-3.5",
                         "q": "1.5", "type": "HighShelf"}),
]


@pytest.mark.parametrize("path,params", NEW_POST_ROUTES)
def test_new_route_returns_200(lab, path, params):
    status, body = _post(lab["port"], path, **params)
    assert status == 200, "%s -> %d (%r)" % (path, status, body[:200])


def test_aec_status_get(lab):
    status, body = _request(lab["port"], "/api/mic/aec/status")
    assert status == 200, body[:200]
    import json
    data = json.loads(body)
    assert "enabled" in data and "reference" in data


# ── POST then GET round-trips the value (non-default) ───────────────────────

def test_gain_round_trips_non_default(lab):
    # Default gain is 1.0; write 0.73 and read it back.
    settings = _post_then_settings(lab["port"], "/api/mic/gain", value="0.73")
    assert settings["gain"] == pytest.approx(0.73), \
        "wrong wire key (default applied) or value not persisted"


def test_aec_enabled_round_trips(lab):
    # Default enabled is False; write True.
    settings = _post_then_settings(lab["port"], "/api/mic/aec/enabled",
                                   enabled="true")
    assert settings["aec"]["enabled"] is True


def test_aec_reference_round_trips(lab):
    # Default reference is ""; write a monitor source name.
    settings = _post_then_settings(lab["port"], "/api/mic/aec/reference",
                                   reference="@DEFAULT_SINK@.monitor")
    assert settings["aec"]["reference"] == "@DEFAULT_SINK@.monitor"


def test_impact_nr_enabled_round_trips(lab):
    # Default enabled is False; write True.
    settings = _post_then_settings(lab["port"], "/api/mic/impact_nr/enabled",
                                   enabled="true")
    assert settings["impact_nr"]["enabled"] is True


def test_impact_nr_aggressiveness_round_trips_non_default(lab):
    # Default aggressiveness is 0.0; write 0.62 — catches a wrong wire key.
    settings = _post_then_settings(
        lab["port"], "/api/mic/impact_nr/aggressiveness", value="0.62")
    assert settings["impact_nr"]["aggressiveness"] == pytest.approx(0.62)


def test_vol_stab_enabled_round_trips(lab):
    # Default enabled is False; write True.
    settings = _post_then_settings(lab["port"], "/api/mic/vol_stab/enabled",
                                   enabled="true")
    assert settings["vol_stab"]["enabled"] is True


def test_vol_stab_level_round_trips_non_default(lab):
    # Default level is 0.0; write 0.55 — catches a wrong wire key.
    settings = _post_then_settings(lab["port"], "/api/mic/vol_stab/level",
                                   value="0.55")
    assert settings["vol_stab"]["level"] == pytest.approx(0.55)


def test_gate_hysteresis_round_trips_non_default(lab):
    # Default hysteresis is 3.0 (D-7, was absent/12 for offset); write 4.5.
    settings = _post_then_settings(lab["port"], "/api/mic/gate/hysteresis",
                                   value="4.5")
    assert settings["gate"]["hysteresis"] == pytest.approx(4.5)


def test_eq_band_type_round_trips_non_default(lab):
    # EXTENDED /api/mic/eq/band: type rides the query string. Post a
    # non-default filter type and read the band back via /api/mic/eq/bands.
    status, body = _post(lab["port"], "/api/mic/eq/band", idx="1",
                         freq="120", gain="-2.0", q="0.8", type="Notch")
    assert status == 200, body[:200]
    bands = _get_json(lab["port"], "/api/mic/eq/bands")["bands"]
    assert len(bands) >= 2
    band = bands[1]
    assert band["freq"] == pytest.approx(120)
    assert band["gain"] == pytest.approx(-2.0)
    assert band["q"] == pytest.approx(0.8)
    assert band["type"] == "Notch", \
        "eq/band `type` param not honored (wrong wire key / default applied)"


def test_eq_band_type_defaults_to_peakingeq(lab):
    # Omitting `type` must keep the old behavior (PeakingEQ) — existing callers
    # (mic-settings.js, QML) send no `type`.
    status, _ = _post(lab["port"], "/api/mic/eq/band", idx="0",
                      freq="1000", gain="1.0", q="1.0")
    assert status == 200
    bands = _get_json(lab["port"], "/api/mic/eq/bands")["bands"]
    assert bands[0]["type"] == "PeakingEQ"


# ── /api/mic/settings exposes every NEW field in ROUTE units ────────────────

def test_settings_has_all_new_fields_in_route_units(lab):
    d = _get_json(lab["port"], "/api/mic/settings")

    # NEW scalar/block fields must all be present.
    assert "gain" in d
    assert "aec" in d and {"enabled", "reference"} <= set(d["aec"])
    assert "impact_nr" in d and {"enabled", "aggressiveness"} <= set(d["impact_nr"])
    assert "vol_stab" in d and {"enabled", "level"} <= set(d["vol_stab"])
    assert "hysteresis" in d["gate"]

    # ROUTE units only — NEVER a 0..1 field pre-scaled by 100 (SCALE_IN pitfall).
    assert 0.0 <= d["gain"] <= 1.0, "gain must be route unit (0..1), not *100"
    assert 0.0 <= d["impact_nr"]["aggressiveness"] <= 1.0, \
        "impact_nr.aggressiveness must be route unit (0..1), not *100"
    assert 0.0 <= d["vol_stab"]["level"] <= 1.0, \
        "vol_stab.level must be route unit (0..1), not *100"

    # Thresholds are dB (negative), hysteresis a small positive dB margin.
    assert d["gate"]["hysteresis"] == pytest.approx(3.0)


def test_settings_round_trip_after_writes_reflect_route_units(lab):
    # Drive several new fields to non-default values, then confirm the settings
    # payload carries each in route units (a *100 bug would show as 62.0).
    _post(lab["port"], "/api/mic/impact_nr/aggressiveness", value="0.62")
    _post(lab["port"], "/api/mic/vol_stab/level", value="0.55")
    _post(lab["port"], "/api/mic/gain", value="0.4")
    d = _get_json(lab["port"], "/api/mic/settings")
    assert d["impact_nr"]["aggressiveness"] == pytest.approx(0.62)
    assert d["vol_stab"]["level"] == pytest.approx(0.55)
    assert d["gain"] == pytest.approx(0.4)


# ── the mic write path fires the {"type":"mic"} WS nudge ────────────────────

def test_mic_write_broadcasts_mic_nudge(lab):
    # Every POST under /api/mic/ must broadcast {"type":"mic"} so a second
    # surface (wing vs editor window) repaints; a NEW route must not lose it.
    nudges = []
    server = lab["server"]
    orig = server.broadcast_type

    def _record(kind):
        nudges.append(kind)
        return orig(kind)

    server.broadcast_type = _record  # type: ignore[assignment]
    try:
        for path, params in NEW_POST_ROUTES:
            _post(lab["port"], path, **params)
    finally:
        server.broadcast_type = orig  # type: ignore[assignment]

    assert nudges == ["mic"] * len(NEW_POST_ROUTES), \
        "every mic write must broadcast the mic nudge (got %r)" % (nudges,)
