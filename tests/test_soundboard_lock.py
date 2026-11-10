"""Focused regression tests for the soundboard lock + trim/volume route fixes.

Covers:
  PF-hardening-4 — SoundboardBackend serialises shared-state mutation behind a
                   single RLock: concurrent tab mutation stays consistent
                   (`pages` and `tab_names` never diverge / never raise).
  PF-bug-3        — /api/soundboard/clip/trim raises (no faked `{"status":"ok"}`)
                   when the soundboard backend is absent.
  PF-bug-4        — /api/soundboard/clip/trim does NOT write the single-clip trim
                   when a different subject (`kind=mix`) is targeted.
  PF-bug-8        — /api/soundboard/master-volume treats `1` as 1% (0.01), not
                   a fraction of 1.0 (100%).

Headless: no PipeWire, no app, no ffmpeg.
"""
from __future__ import annotations

import json
import threading

import numpy as np
import pytest

from pulseforge.backend.soundboard import (
    SAMPLE_RATE,
    MultiChannelClip,
    SoundboardBackend,
    TabLimitReached,
)
from pulseforge.backend.web_server import WebServer


def _backend(tmp_path) -> SoundboardBackend:
    return SoundboardBackend(tmp_path / "config")


class _Bridge:
    """Bridge stub: exposes ``_soundboard`` and the master-volume slots.

    ``setClipTrim`` is a HARMLESS NO-OP recorder (it does not dereference
    ``_soundboard``), so the PF-bug-3 tests discriminate: on the unfixed base
    the route reaches it and returns a faked ``{"status":"ok"}``, while the fix
    raises before any call.
    """

    def __init__(self, sb):
        self._soundboard = sb
        self.master_volume = None
        self.trim_calls: list = []

    def setClipTrim(self, start, end):  # QML-slot parity path (record only)
        self.trim_calls.append((start, end))
        if self._soundboard is not None:
            self._soundboard.set_clip_trim(start, end)

    def setSoundboardMasterVolume(self, v):
        self.master_volume = v
        if self._soundboard is not None:
            self._soundboard.set_master_volume(v)

    def getSoundboardMasterVolume(self):
        if self._soundboard is not None:
            return self._soundboard.get_master_volume()
        return self.master_volume

    def getSoundboardTabNames(self):
        return self._soundboard.get_tab_names()

    def getSoundboardTabCount(self):
        return self._soundboard.get_tab_count()


# ── PF-hardening-4: lock makes concurrent tab mutation consistent ────────────

def test_concurrent_tab_mutation_stays_consistent(tmp_path):
    sb = _backend(tmp_path)
    errors: list = []
    stop = threading.Event()

    def mutator(n):
        try:
            for i in range(15):
                try:
                    sb.add_tab()
                except TabLimitReached:
                    # Backend cap (PF-hardening-6) — the board filled up; keep
                    # exercising rename/move so the lock is still contended.
                    pass
                idx = sb.get_tab_count() - 1
                sb.rename_tab(idx, "T%d-%d" % (n, i))
                if sb.get_tab_count() > sb.MIN_TABS + 1:
                    # Move the last page to the front, then back.
                    sb.move_tab(sb.get_tab_count() - 1, 0)
        except Exception as e:  # pragma: no cover - failure path
            errors.append(e)

    def reader():
        last = 0
        try:
            while not stop.is_set():
                names = sb.get_tab_names()
                counts = sb.get_tab_clip_counts()
                count = sb.get_tab_count()
                # Only add_tab() runs, so the tab count never decreases.
                assert count >= last
                last = count
                assert len(names) >= sb.MIN_TABS
                assert len(counts) >= sb.MIN_TABS
                # The index-parallel arrays must never diverge. Taking the lock
                # gives an atomic view of both.
                with sb._lock:
                    assert len(sb.pages) == len(sb.tab_names)
        except Exception as e:  # pragma: no cover - failure path
            errors.append(e)

    readers = [threading.Thread(target=reader) for _ in range(3)]
    mutators = [threading.Thread(target=mutator, args=(n,)) for n in range(6)]
    for t in readers + mutators:
        t.start()
    for t in mutators:
        t.join()
    stop.set()
    for t in readers:
        t.join()

    assert errors == []
    # The board filled to the backend cap and never grew past it
    # (PF-hardening-6); the point here is the lock, so the exact fill point is
    # MAX_TABS rather than start + every attempted add.
    assert sb.get_tab_count() == SoundboardBackend.MAX_TABS
    assert len(sb.get_tab_names()) == sb.get_tab_count()

    # And the persisted config survives a reload (write never interleaved).
    reloaded = SoundboardBackend(sb._config_dir.parent)
    assert reloaded.get_tab_count() == sb.get_tab_count()
    assert reloaded.get_tab_names() == sb.get_tab_names()


# ── PF-hardening-4 sweep: normalize_mix must take the lock ──────────────────

class _CountingLock:
    """RLock proxy that counts context-manager entries."""

    def __init__(self):
        self._lock = threading.RLock()
        self.enters = 0

    def __enter__(self):
        self.enters += 1
        self._lock.acquire()
        return self

    def __exit__(self, *exc):
        self._lock.release()
        return False


def test_normalize_mix_takes_the_lock_no_clip(tmp_path):
    sb = _backend(tmp_path)
    lock = _CountingLock()
    sb._lock = lock
    sb._multi_clip = None
    assert sb.normalize_mix() == 1.0
    assert lock.enters >= 1  # was 0 on the unfixed base


def test_normalize_mix_takes_the_lock_with_clip(tmp_path):
    sb = _backend(tmp_path)
    samples = np.zeros((100, 2), dtype=np.float32)
    clip = MultiChannelClip(
        buffers={"game": samples}, start_time=0.0,
        duration=len(samples) / SAMPLE_RATE, sample_rate=SAMPLE_RATE)
    clip.trim_start = 0.0
    clip.trim_end = clip.duration
    sb._multi_clip = clip
    lock = _CountingLock()
    sb._lock = lock
    sb.normalize_mix()
    assert lock.enters >= 1  # was 0 on the unfixed base


# ── PF-bug-3: absent backend is a truthful failure ──────────────────────────
#
# Discriminating pair: the bridge's setClipTrim is a harmless no-op, so on the
# UNFIXED base the route falls through to `{"status":"ok"}` with the no-op write
# (no exception → these tests fail); on the fix the route raises before any
# write (→ pass, and the recorded no-op call list stays empty).

def test_clip_trim_absent_backend_raises(tmp_path):
    bridge = _Bridge(None)
    server = WebServer(bridge)
    with pytest.raises(Exception):
        server._route_api(
            "POST", "/api/soundboard/clip/trim",
            {"kind": "clip", "start": "0", "end": "1"}, None, bridge)
    # The fix refuses BEFORE dispatching to the bridge (base reached it).
    assert bridge.trim_calls == []


def test_clip_trim_absent_backend_raises_without_kind(tmp_path):
    bridge = _Bridge(None)
    server = WebServer(bridge)
    with pytest.raises(Exception):
        server._route_api(
            "POST", "/api/soundboard/clip/trim",
            {"start": "0", "end": "1"}, None, bridge)
    assert bridge.trim_calls == []


def test_clip_trim_absent_backend_guard_precedes_branch(tmp_path):
    """Directly pin the route guard rather than an incidental AttributeError.

    With a no-op bridge and a backend-less bridge, the ONLY thing that can make
    this route raise is the PF-bug-3 `if sb is None: raise` guard.
    """
    bridge = _Bridge(None)
    server = WebServer(bridge)
    try:
        result = server._route_api(
            "POST", "/api/soundboard/clip/trim",
            {"kind": "mix", "start": "0", "end": "1"}, None, bridge)
    except Exception as exc:
        assert "backend unavailable" in str(exc).lower()
    else:  # pragma: no cover - this is the base (unfixed) behaviour
        pytest.fail("route returned %r instead of raising" % (result,))
    assert bridge.trim_calls == []


# ── PF-bug-4: no cross-subject write ────────────────────────────────────────

def test_clip_trim_mix_subject_does_not_touch_single_clip(tmp_path):
    sb = _backend(tmp_path)
    calls: list = []
    sb.set_clip_trim = lambda s, e: calls.append(("clip", s, e))
    sb.set_multi_clip_trim = lambda s, e: calls.append(("mix", s, e))
    sb.get_multi_clip_info = lambda: {"trim_start": 0.0, "trim_end": 2.0,
                                      "trimmed_duration": 2.0}
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    result = server._route_api(
        "POST", "/api/soundboard/clip/trim",
        {"kind": "mix", "start": "0", "end": "2"}, None, bridge)

    assert result["status"] == "ok"
    assert calls == [("mix", 0.0, 2.0)]  # never a clip write


def test_clip_trim_clip_subject_writes_only_single_clip(tmp_path):
    sb = _backend(tmp_path)
    calls: list = []
    sb.set_clip_trim = lambda s, e: calls.append(("clip", s, e))
    sb.set_multi_clip_trim = lambda s, e: calls.append(("mix", s, e))
    sb.get_current_clip = lambda: None
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    server._route_api(
        "POST", "/api/soundboard/clip/trim",
        {"kind": "clip", "start": "0", "end": "1"}, None, bridge)

    assert calls == [("clip", 0.0, 1.0)]


def test_clip_trim_legacy_no_subject_writes_single_clip(tmp_path):
    sb = _backend(tmp_path)
    calls: list = []
    sb.set_clip_trim = lambda s, e: calls.append(("clip", s, e))
    sb.set_multi_clip_trim = lambda s, e: calls.append(("mix", s, e))
    sb.get_current_clip = lambda: None
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    server._route_api(
        "POST", "/api/soundboard/clip/trim",
        {"start": "0", "end": "1"}, None, bridge)

    assert calls == [("clip", 0.0, 1.0)]


def test_clip_trim_unknown_subject_no_write(tmp_path):
    sb = _backend(tmp_path)
    calls: list = []
    sb.set_clip_trim = lambda s, e: calls.append(("clip", s, e))
    sb.set_multi_clip_trim = lambda s, e: calls.append(("mix", s, e))
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    result = server._route_api(
        "POST", "/api/soundboard/clip/trim",
        {"kind": "bogus", "start": "0", "end": "1"}, None, bridge)

    assert result == {"ok": False, "error": "unknown subject"}
    assert calls == []


# ── PF-bug-8: master volume percent boundary ────────────────────────────────

@pytest.mark.parametrize("wire,expected", [
    ("1", 0.01),      # 1% — the regression
    ("50", 0.5),
    ("100", 1.0),
    ("0", 0.0),
    ("150", 1.0),     # clamped
])
def test_master_volume_percent_wire_unit(tmp_path, wire, expected):
    sb = _backend(tmp_path)
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    result = server._route_api(
        "POST", "/api/soundboard/master-volume",
        {"value": wire}, None, bridge)

    assert result["status"] == "ok"
    assert abs(bridge.master_volume - expected) < 1e-9
    assert abs(sb.get_master_volume() - expected) < 1e-9


def test_master_volume_default_is_full(tmp_path):
    sb = _backend(tmp_path)
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    server._route_api(
        "POST", "/api/soundboard/master-volume", {}, None, bridge)

    assert abs(bridge.master_volume - 1.0) < 1e-9


# ── PF-bug-6 / paired change: output + main-mix broadcasts ──────────────────

class _FakeClient:
    """Minimal WebSocket client stub capturing broadcast frames."""

    def __init__(self):
        self.messages: list = []

    def send_text(self, message):
        self.messages.append(message)
        return True  # alive


def _nudges(client):
    return [json.loads(m) for m in client.messages
            if json.loads(m).get("type") == "soundboard-out"]


def test_output_write_broadcasts_soundboard_out(tmp_path):
    sb = _backend(tmp_path)
    bridge = _Bridge(sb)
    server = WebServer(bridge)
    client = _FakeClient()
    server._ws_clients.add(client)

    result = server._route_api(
        "POST", "/api/soundboard/output",
        {"target": "pulseforge_aux"}, None, bridge)

    assert result["status"] == "ok"
    nudges = _nudges(client)
    assert len(nudges) == 1
    assert nudges[0]["target"] == "pulseforge_aux"
    assert nudges[0]["main_mix"] is True


def test_main_mix_write_broadcasts_soundboard_out(tmp_path):
    sb = _backend(tmp_path)
    bridge = _Bridge(sb)
    server = WebServer(bridge)
    client = _FakeClient()
    server._ws_clients.add(client)

    result = server._route_api(
        "POST", "/api/soundboard/main-mix",
        {"enabled": "false"}, None, bridge)

    assert result["status"] == "ok"
    nudges = _nudges(client)
    assert len(nudges) == 1
    assert nudges[0]["main_mix"] is False
    assert nudges[0]["target"] == "pulseforge_stream"


def test_output_write_no_clients_does_not_crash(tmp_path):
    sb = _backend(tmp_path)
    bridge = _Bridge(sb)
    server = WebServer(bridge)  # no clients registered

    result = server._route_api(
        "POST", "/api/soundboard/output",
        {"target": "pulseforge_aux"}, None, bridge)

    assert result["status"] == "ok"
