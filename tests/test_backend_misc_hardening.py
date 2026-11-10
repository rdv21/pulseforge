"""Focused backend hardening tests (batch 4).

Pure in-memory checks — no PipeWire, no app, no network. Findings referenced by
id: PF-hardening-6/8/10/11/12, PF-bug-13/15.
"""
from __future__ import annotations

import struct
import threading

import pytest

from pulseforge.backend import web_server
from pulseforge.backend.native_chain import NativeMicChain
from pulseforge.backend.soundboard import SoundboardBackend, TabLimitReached


# ─── PF-hardening-6 / PF-bug-15 — backend tab cap ──────────────────

def test_add_tab_enforces_backend_cap(tmp_path):
    sb = SoundboardBackend(tmp_path)
    while sb.get_tab_count() < SoundboardBackend.MAX_TABS:
        sb.add_tab()
    assert sb.get_tab_count() == SoundboardBackend.MAX_TABS == 16
    with pytest.raises(TabLimitReached):
        sb.add_tab()
    # The refusal must not have grown the board.
    assert sb.get_tab_count() == SoundboardBackend.MAX_TABS


def test_cap_refusal_and_delete_reopens_capacity(tmp_path):
    # Filling to the cap then refusing is fine; deleting (a non-active tab)
    # frees a slot so add_tab works again — the cap never strands a board.
    sb = SoundboardBackend(tmp_path)
    while sb.get_tab_count() < SoundboardBackend.MAX_TABS:
        sb.add_tab()
    with pytest.raises(TabLimitReached):
        sb.add_tab()
    assert sb.delete_tab(1) is True          # index 0 is the active tab
    assert sb.get_tab_count() == SoundboardBackend.MAX_TABS - 1
    assert sb.add_tab() == SoundboardBackend.MAX_TABS - 1


# ─── PF-hardening-11 — WebSocket frame size cap ────────────────────

class _FakeSock:
    def __init__(self, data: bytes):
        self._data = bytearray(data)
        self.sent = b""

    def recv(self, n: int) -> bytes:
        if not self._data:
            return b""
        chunk = bytes(self._data[:n])
        del self._data[:n]
        return chunk

    def sendall(self, data: bytes) -> None:
        self.sent += data


def test_ws_recv_rejects_oversized_frame():
    declared = web_server.WS_MAX_PAYLOAD + 1
    header = bytes([0x81, 127]) + struct.pack(">Q", declared)
    conn = web_server.WebSocketConnection(_FakeSock(header))
    assert conn._recv_frame() is None
    assert conn._closed is True


def test_ws_recv_accepts_normal_frame():
    payload = b'{"cmd":"ping"}'
    frame = bytes([0x81, len(payload)]) + payload
    conn = web_server.WebSocketConnection(_FakeSock(frame))
    assert conn._recv_frame() == payload.decode("utf-8")
    assert conn._closed is False


def test_ws_recv_accepts_frame_at_the_cap():
    payload = b"x" * web_server.WS_MAX_PAYLOAD
    # 64-bit length form so the boundary value itself is exercised.
    frame = bytes([0x81, 127]) + struct.pack(">Q", len(payload)) + payload
    conn = web_server.WebSocketConnection(_FakeSock(frame))
    assert conn._recv_frame() == payload.decode("utf-8")


# ─── PF-bug-10 — one host-control port resolution (no hardcoded 8790) ─

class _HostBridge:
    def __init__(self, port=None, cfg=None):
        if port is not None:
            self._host_control_port = port
        self._config = cfg or {}


def test_host_control_base_prefers_bridge_port():
    server = web_server.WebServer(_HostBridge(port=9123))
    assert server._host_control_base() == "http://127.0.0.1:9123"


def test_host_control_base_falls_back_to_config_then_default():
    server = web_server.WebServer(_HostBridge(cfg={"host": {"control_port": 9001}}))
    assert server._host_control_base() == "http://127.0.0.1:9001"
    default = web_server.WebServer(_HostBridge())
    assert default._host_control_base() == "http://127.0.0.1:8790"


def test_host_control_base_empty_when_host_disabled():
    server = web_server.WebServer(_HostBridge(port=-1))
    assert server._host_control_base() == ""


def test_apply_window_settings_uses_resolved_port(monkeypatch):
    """A non-default control port must actually be dialled (PF-bug-10)."""
    seen = []

    import urllib.request as urlreq

    def fake_urlopen(url, timeout=None):
        seen.append(url)

        class _Resp:
            def read(self):
                return b"ok"

        return _Resp()

    monkeypatch.setattr(urlreq, "urlopen", fake_urlopen)
    server = web_server.WebServer(_HostBridge(port=9123))
    server._apply_window_settings({"ontop": True, "remember": False, "scale": 150})
    assert seen and seen[0].startswith("http://127.0.0.1:9123/window?")


# ─── PF-hardening-12 — get_peak_vu is a pure read ──────────────────

def _bare_chain() -> NativeMicChain:
    """A NativeMicChain with only the VU fields set (no onnxruntime, no PW)."""
    chain = NativeMicChain.__new__(NativeMicChain)
    chain._peak_lock = threading.Lock()
    chain._peak = 0.5
    chain._peak_display = 0.25
    return chain


def test_get_peak_vu_does_not_mutate_on_read():
    chain = _bare_chain()
    first = chain.get_peak_vu()
    second = chain.get_peak_vu()
    assert first == second
    assert chain._peak_display == 0.25
    assert chain._peak == 0.5


def test_get_peak_vu_reflects_last_display_value():
    chain = _bare_chain()
    chain._peak_display = 0.0
    assert chain.get_peak_vu() == 0.0
    chain._peak_display = 1.0
    assert chain.get_peak_vu() == pytest.approx(1.0)
