"""Focused regression tests for the web control-API exposure fix.

Covers PF-hardening-1 / DECISIONS D-1:

  (a) default bind is loopback and needs NO token (no regression);
  (b) LAN mode rejects a request with a missing / wrong token and accepts the
      right one (header, query string, and the WebSocket handshake);
  (c) CORS is an allow-list, never the ``*`` wildcard.

Handler level with a stub bridge and a real ``ThreadingHTTPServer`` on an
ephemeral loopback port. No PipeWire, no app, no audio.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from pulseforge.backend import config
from pulseforge.backend.web_server import WebServer


class _Bridge:
    """Bare stub — the auth/CORS/static paths never touch the bridge."""


@pytest.fixture
def cfg_paths(tmp_path, monkeypatch):
    """Redirect every config path into a per-test tmp dir and reset the cache."""
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(config, "ROUTING_FILE", tmp_path / "app-routing.json")
    monkeypatch.setattr(config, "EQ_PRESETS_DIR", tmp_path / "eq-presets")
    monkeypatch.setattr(config, "_CONFIG_CACHE", None)
    monkeypatch.setattr(config, "_ROUTING_CACHE", None)
    monkeypatch.setattr(config, "_auto_detect_devices", lambda cfg: None)
    return tmp_path


@pytest.fixture
def serve():
    """Start a WebServer's handler on an ephemeral loopback port."""
    started = []

    def _start(server):
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server._make_handler())
        httpd.daemon_threads = True
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        started.append(httpd)
        return httpd.server_address[1]

    yield _start
    for httpd in started:
        httpd.shutdown()
        httpd.server_close()


def _request(port, path, headers=None):
    req = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (port, path), headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _enable_lan(bind_host=None):
    def _mutate(cfg):
        web = cfg.setdefault("web", {})
        web["allow_lan"] = True
        if bind_host:
            web["bind_host"] = bind_host
    config.update_config(_mutate)


# ── (a) default: loopback bind, no auth, no token ───────────────────────────

def test_resolve_web_settings_defaults_to_loopback(cfg_paths):
    settings = config.resolve_web_settings()
    assert settings["host"] == "127.0.0.1"
    assert settings["allow_lan"] is False
    assert settings["token"] == ""


def test_default_server_binds_loopback_without_auth(cfg_paths, serve):
    server = WebServer(_Bridge())
    assert server._host == "127.0.0.1"
    assert server._auth_required is False
    assert server._token == ""

    port = serve(server)
    status, headers, body = _request(port, "/")
    assert status == 200, "default panel must load with no token"
    assert b"<" in body  # real HTML served


def test_resolve_web_settings_forces_loopback_even_if_bind_host_set(cfg_paths):
    # An explicit non-loopback bind_host is ignored unless allow_lan is on.
    config.update_config(
        lambda c: c.setdefault("web", {}).update({"bind_host": "0.0.0.0"}))
    settings = config.resolve_web_settings()
    assert settings["host"] == "127.0.0.1"
    assert settings["allow_lan"] is False


# ── LAN opt-in resolves the requested bind ──────────────────────────────────

def test_resolve_web_settings_lan_opt_in(cfg_paths):
    _enable_lan("0.0.0.0")
    settings = config.resolve_web_settings()
    assert settings["allow_lan"] is True
    assert settings["host"] == "0.0.0.0"


def test_generated_token_is_persisted_and_stable(cfg_paths):
    _enable_lan()
    first = config.ensure_web_token()
    second = config.ensure_web_token()
    assert first and first == second
    saved = json.loads(config.CONFIG_FILE.read_text())
    assert saved["web"]["token"] == first

    # Disabling LAN leaves the token in config but auth is off (no login).
    config.update_config(lambda c: c["web"].update({"allow_lan": False}))
    assert config.ensure_web_token() == first


# ── (b) LAN mode: token required on every route + the WS handshake ──────────

def test_lan_mode_requires_token_on_every_route(cfg_paths, serve):
    _enable_lan()
    server = WebServer(_Bridge())
    assert server._auth_required is True
    assert server._token  # generated + persisted
    port = serve(server)

    # Missing token → 401.
    status, _, _ = _request(port, "/")
    assert status == 401
    # Wrong token → 401.
    status, _, _ = _request(port, "/", {"Authorization": "Bearer wrong"})
    assert status == 401
    status, _, _ = _request(port, "/?token=wrong")
    assert status == 401
    # API route without a token → 401 (checked before routing).
    status, _, _ = _request(port, "/api/status")
    assert status == 401
    # Correct token (Bearer header and ?token=) → served.
    status, _, _ = _request(port, "/", {"Authorization": "Bearer " + server._token})
    assert status == 200
    status, _, _ = _request(port, "/?token=" + server._token)
    assert status == 200
    # A non-ASCII token must be rejected, not raise (constant-time compare).
    assert server._token_ok("wr\u00f6ng") is False


def test_lan_mode_static_subresources_use_session_cookie(cfg_paths, serve):
    server = WebServer(_Bridge(), host="0.0.0.0", token="secret")
    port = serve(server)

    # Initial navigation with ?token= plants a same-site cookie ...
    status, headers, _ = _request(port, "/?token=secret")
    assert status == 200
    set_cookie = headers.get("Set-Cookie", "")
    assert "pf_token=secret" in set_cookie
    assert "SameSite=Strict" in set_cookie
    assert "HttpOnly" in set_cookie

    # ... which then authenticates token-less subresource requests (a <script>
    # tag cannot carry a Bearer header).
    status, _, body = _request(port, "/js/core/api.js", {"Cookie": "pf_token=secret"})
    assert status == 200
    assert b"PF.api" in body

    # A wrong cookie is still rejected.
    status, _, _ = _request(port, "/js/core/api.js", {"Cookie": "pf_token=nope"})
    assert status == 401


def test_lan_mode_rejects_unauthenticated_websocket_handshake(cfg_paths, serve):
    _enable_lan()
    server = WebServer(_Bridge())
    port = serve(server)

    ws_headers = {"Upgrade": "websocket", "Connection": "Upgrade",
                  "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ=="}
    status, _, _ = _request(port, "/ws", ws_headers)
    assert status == 401


# ── (c) CORS allow-list, never the wildcard ─────────────────────────────────

def test_cors_allowlist_replaces_wildcard(cfg_paths):
    server = WebServer(_Bridge())
    assert server._cors_origin("http://127.0.0.1:9999") == "http://127.0.0.1:9999"
    assert server._cors_origin("http://localhost:8765") == "http://localhost:8765"
    assert server._cors_origin("http://evil.example") is None
    assert server._cors_origin("") is None


def test_cors_header_is_origin_specific_not_wildcard(cfg_paths, serve):
    server = WebServer(_Bridge())
    port = serve(server)

    status, headers, _ = _request(
        port, "/", {"Origin": "http://127.0.0.1:1234"})
    assert status == 200
    assert headers.get("Access-Control-Allow-Origin") == "http://127.0.0.1:1234"
    assert headers.get("Access-Control-Allow-Origin") != "*"

    status, headers, _ = _request(port, "/", {"Origin": "http://evil.example"})
    assert "Access-Control-Allow-Origin" not in headers


def test_lan_configured_origin_allowed_unknown_origin_denied(cfg_paths, serve):
    server = WebServer(_Bridge(), host="0.0.0.0", token="secret",
                       allowed_origins=["http://lan.example:8765"])
    port = serve(server)

    # Configured LAN origin is allowed and echoed.
    status, headers, _ = _request(
        port, "/?token=secret", {"Origin": "http://lan.example:8765"})
    assert status == 200
    assert headers.get("Access-Control-Allow-Origin") == "http://lan.example:8765"
    # Loopback stays allowed regardless of LAN config.
    assert server._cors_origin("http://127.0.0.1:8765") == "http://127.0.0.1:8765"
    # Anything else: no wildcard, no header.
    status, headers, _ = _request(
        port, "/?token=secret", {"Origin": "http://evil.example"})
    assert status == 200
    assert "Access-Control-Allow-Origin" not in headers
