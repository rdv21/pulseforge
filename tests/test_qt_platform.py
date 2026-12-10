"""Qt platform selection must survive non-shell entry points.

`pulseforge.sh` picks wayland/xcb for the shell path. The pip console script, a
.desktop Exec line and an installed venv launcher all call
`pulseforge.launch` directly, inheriting Qt's own guess — which picks wayland on
an X11-only desktop and aborts:

    Failed to create wl_display (No such file or directory)
    qt.qpa.plugin: Could not load the Qt platform plugin "wayland"

Verified on Linux Mint 22.3 (Cinnamon on Xorg, no WAYLAND_DISPLAY).
"""
from __future__ import annotations

import os
import tempfile

import pytest

from pulseforge.launch import _ensure_qt_platform


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("QT_QPA_PLATFORM", "WAYLAND_DISPLAY", "DISPLAY", "XDG_RUNTIME_DIR"):
        monkeypatch.delenv(var, raising=False)


def _runtime_with(tmp_path, names):
    for n in names:
        (tmp_path / n).write_text("")
    return str(tmp_path)


def test_x11_only_desktop_selects_xcb(tmp_path, monkeypatch):
    """The Mint case: DISPLAY set, no wayland socket -> xcb, not wayland."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", _runtime_with(tmp_path, []))
    monkeypatch.setenv("DISPLAY", ":0")
    _ensure_qt_platform()
    assert os.environ["QT_QPA_PLATFORM"] == "xcb"


def test_live_wayland_socket_selects_wayland(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", _runtime_with(tmp_path, ["wayland-0"]))
    monkeypatch.setenv("DISPLAY", ":0")
    _ensure_qt_platform()
    assert os.environ["QT_QPA_PLATFORM"] == "wayland"
    assert os.environ["WAYLAND_DISPLAY"] == "wayland-0"


def test_inherited_wayland_display_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", _runtime_with(tmp_path, ["wayland-1"]))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    _ensure_qt_platform()
    assert os.environ["QT_QPA_PLATFORM"] == "wayland"


def test_stale_wayland_display_is_ignored(tmp_path, monkeypatch):
    """A socket name that no longer exists must not be trusted."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", _runtime_with(tmp_path, ["wayland-5"]))
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-9")
    monkeypatch.setenv("DISPLAY", ":0")
    _ensure_qt_platform()
    # Falls through to the live socket, not the stale name.
    assert os.environ["QT_QPA_PLATFORM"] == "wayland"
    assert os.environ["WAYLAND_DISPLAY"] == "wayland-5"


def test_explicit_choice_is_never_overridden(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", _runtime_with(tmp_path, ["wayland-0"]))
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _ensure_qt_platform()
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"


def test_lock_files_are_not_used_as_sockets(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", _runtime_with(tmp_path, ["wayland-0.lock"]))
    monkeypatch.setenv("DISPLAY", ":0")
    _ensure_qt_platform()
    assert os.environ["QT_QPA_PLATFORM"] == "xcb"
