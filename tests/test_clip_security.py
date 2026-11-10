"""Focused regression tests for the clip-path + scalar-param hardening fixes.

Covers:
  PF-hardening-2  — /api/clip/load and export?mode=overwrite contain the target
                    to the configured sound/publish folder (traversal, symlink
                    escape and absolute paths outside are rejected).
  PF-hardening-15 — malformed numeric query params raise ``_BadRequest`` instead
  PF-bug-9          of a 500 that echoes ``str(e)``.
  PF-hardening-5  — ``_edit_revs`` is a bounded LRU on client-supplied ids.

Headless: no PipeWire, no app, no ffmpeg (``load_sound_file`` is stubbed).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pulseforge.backend.soundboard import SoundboardBackend
from pulseforge.backend.web_server import WebServer, _BadRequest


class _Bridge:
    """Minimal bridge stub: routes only need ``_soundboard`` + publish slots."""

    def __init__(self, sb):
        self._soundboard = sb
        self.published = []

    def publishClip(self, name, overwrite):
        self.published.append((name, overwrite))
        return ""

    def getLastPublishConflict(self):
        return {}


def _backend(tmp_path) -> SoundboardBackend:
    sb = SoundboardBackend(tmp_path / "config")
    sb.sound_folder = str(tmp_path / "sounds")
    sb.get_sound_folder()  # create it on disk
    return sb


# ── PF-hardening-2: path containment ────────────────────────────────────────

def test_allowed_source_path_containment(tmp_path):
    sb = _backend(tmp_path)
    sounds = Path(sb.get_sound_folder())

    inside = sounds / "ok.wav"
    inside.write_bytes(b"RIFF")  # extension/content are not this check's job
    assert sb.is_allowed_source_path(str(inside)) is True

    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")
    assert sb.is_allowed_source_path(str(outside)) is False

    # `..` traversal that escapes the folder resolves outside → rejected.
    assert sb.is_allowed_source_path(str(sounds / ".." / "outside.wav")) is False

    # A symlink inside the folder pointing out is a traversal escape.
    link = sounds / "escape.wav"
    os.symlink(outside, link)
    assert sb.is_allowed_source_path(str(link)) is False

    assert sb.is_allowed_source_path("") is False


def test_clip_load_route_rejects_path_outside_sound_folder(tmp_path):
    sb = _backend(tmp_path)
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")
    loaded = []
    sb.load_sound_file = lambda p: loaded.append(p) or True
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    result = server._route_api(
        "POST", "/api/clip/load", {"path": str(outside)}, None, bridge)

    assert result == {"available": False}
    assert loaded == []  # the loader was never reached for an outside path


def test_clip_load_route_allows_path_inside_sound_folder(tmp_path):
    sb = _backend(tmp_path)
    inside = Path(sb.get_sound_folder()) / "ok.wav"
    inside.write_bytes(b"RIFF")
    loaded = []
    sb.load_sound_file = lambda p: loaded.append(p) or False
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    result = server._route_api(
        "POST", "/api/clip/load", {"path": str(inside)}, None, bridge)

    assert loaded == [str(inside)]  # contained path did reach the loader
    assert result == {"available": False}  # stub loader returned False


def test_export_overwrite_refuses_source_outside_sound_folder(tmp_path):
    sb = _backend(tmp_path)
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")
    sb.get_multi_clip_info = lambda: {"available": False}
    sb.get_current_source = lambda: str(outside)
    overwrote = []
    sb.overwrite_source_file = lambda: overwrote.append(True) or True
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    server._route_api(
        "POST", "/api/clip/export", {"mode": "overwrite"}, None, bridge)

    # Never wrote over the attacker-named path; fell through to a publish.
    assert overwrote == []
    assert bridge.published == [("", True)]


def test_clip_load_route_rejects_id_path_outside_sound_folder(tmp_path):
    # Breach A: `?id=<abs path>` reaches load_sound_file via
    # _resolve_clip_ref -> open_session. It must be contained too.
    sb = _backend(tmp_path)
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")
    loaded = []
    sb.load_sound_file = lambda p: loaded.append(p) or True
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    result = server._route_api(
        "POST", "/api/clip/load", {"id": str(outside)}, None, bridge)

    assert result == {"available": False}
    assert loaded == []  # never registered/decoded an outside path


def test_open_session_refuses_source_outside_sound_folder(tmp_path):
    # Session restore (open_session) is the other path into load_sound_file.
    sb = _backend(tmp_path)
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")
    entry = sb.session_store.save_user_single(str(outside), "outside")
    assert entry and entry.get("id")

    loaded = []
    sb.load_sound_file = lambda p: loaded.append(p) or True
    sb.open_session(entry["id"])

    assert loaded == []


def test_set_sound_folder_refuses_root_missing_and_non_dir(tmp_path):
    # Breach B: the containment anchor must not be repointed at a root, a
    # missing path, or a non-directory.
    sb = _backend(tmp_path)
    current = sb.get_sound_folder()

    assert sb.set_sound_folder("/") == current
    assert sb.set_sound_folder(str(tmp_path / "does-not-exist")) == current
    a_file = tmp_path / "a-file.txt"
    a_file.write_text("x")
    assert sb.set_sound_folder(str(a_file)) == current
    assert sb.get_sound_folder() == current

    # Anchor intact: an outside audio file is still rejected.
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"RIFF")
    assert sb.is_allowed_source_path(str(outside)) is False


def test_settings_sound_folder_route_refuses_root(tmp_path):
    sb = _backend(tmp_path)
    current = sb.get_sound_folder()
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    server._route_api(
        "POST", "/api/settings/sound-folder", {"path": "/"}, None, bridge)

    assert sb.get_sound_folder() == current


# ── PF-hardening-15 / PF-bug-9: numeric param validation ────────────────────

def test_converted_routes_return_400_not_500(tmp_path):
    """The real handler wrapper maps _BadRequest to 400 (not a 500 str(e))."""
    sb = _backend(tmp_path)
    bridge = _Bridge(sb)
    server = WebServer(bridge)
    Handler = server._make_handler()

    class _Fake:
        def __init__(self):
            self.sent = []

        def _send_json(self, status, data):
            self.sent.append((status, data))

    def response(path, params):
        fake = _Fake()
        Handler._handle_api(fake, "POST", path, params, None)
        return fake.sent

    # mix/trim: start was a leftover raw float() before this pass.
    assert response("/api/soundboard/mix/trim", {"start": "abc"}) == [
        (400, {"error": "invalid parameter: start"})]

    # clip/gain: gain was a leftover raw float().
    assert response("/api/clip/gain", {"kind": "clip", "gain": "abc"}) == [
        (400, {"error": "invalid parameter: gain"})]

    # mix/channel: level was a leftover raw float().
    assert response("/api/soundboard/mix/channel",
                    {"channel": "game", "level": "abc"}) == [
        (400, {"error": "invalid parameter: level"})]


def test_int_param_parses_and_defaults():
    assert WebServer._int_param({"page": "5"}, "page", 0) == 5
    assert WebServer._int_param({}, "page", 3) == 3
    assert WebServer._int_param({"page": ""}, "page", 7) == 7
    # alias fallback: node_id, then id
    assert WebServer._int_param({"node_id": "7", "id": "9"},
                                "node_id", -1, "id") == 7
    assert WebServer._int_param({"id": "9"}, "node_id", -1, "id") == 9
    assert WebServer._int_param({}, "node_id", -1, "id") == -1


def test_float_param_parses_and_defaults():
    assert WebServer._float_param({"volume": "0.5"}, "volume", 1.0) == 0.5
    assert WebServer._float_param({}, "volume", 1.0) == 1.0
    assert WebServer._float_param({"value": "2"}, "volume", 1.0, "value") == 2.0


@pytest.mark.parametrize("bad", ["abc", "1.2.3", "  ", "nan?"])
def test_int_param_rejects_bad_value(bad):
    with pytest.raises(_BadRequest) as exc:
        WebServer._int_param({"page": bad}, "page", 0)
    assert exc.value.param == "page"
    assert "page" in str(exc.value)


@pytest.mark.parametrize("bad", ["abc", "1,2", "x"])
def test_float_param_rejects_bad_value(bad):
    with pytest.raises(_BadRequest) as exc:
        WebServer._float_param({"volume": bad}, "volume", 1.0)
    assert exc.value.param == "volume"


def test_bad_request_message_is_safe():
    # The 400 body names only the parameter — no raw parse exception.
    with pytest.raises(_BadRequest) as exc:
        WebServer._int_param({"page": "not-a-number"}, "page", 0)
    assert str(exc.value) == "invalid parameter: page"


# ── PF-hardening-5: bounded revision map ────────────────────────────────────

def test_edit_revs_bounded_under_fresh_client_ids(tmp_path):
    sb = _backend(tmp_path)
    bridge = _Bridge(sb)
    server = WebServer(bridge)

    for i in range(server._edit_revs_max + 40):
        doc = json.dumps({"subject": {"kind": "clip", "id": "s%d" % i},
                          "rev": 0})
        res = server._edit_subject(
            "POST", "/api/edit/state", {"doc": doc}, None, bridge)
        assert res.get("ok") is True

    assert len(server._edit_revs) <= server._edit_revs_max
