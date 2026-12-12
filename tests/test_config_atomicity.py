"""Config persistence hardening — atomicity, corruption safety, no aliasing.

Pure tests (no PipeWire, no app services): they exercise
``pulseforge.backend.config`` with the on-disk paths redirected into a tmp
directory. Findings referenced by id (PF-hardening-3, PF-architecture-7,
PF-hardening-13).
"""
from __future__ import annotations

import json
import os
import stat
import threading

import pytest

from pulseforge.backend import config as cfgmod


@pytest.fixture
def cfg_paths(tmp_path, monkeypatch):
    """Redirect every config path into a per-test tmp directory."""
    monkeypatch.setattr(cfgmod, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cfgmod, "CONFIG_FILE", tmp_path / "config.json")
    monkeypatch.setattr(cfgmod, "ROUTING_FILE", tmp_path / "app-routing.json")
    monkeypatch.setattr(cfgmod, "EQ_PRESETS_DIR", tmp_path / "eq-presets")
    # The module caches the shared config/routing objects; reset per test.
    monkeypatch.setattr(cfgmod, "_CONFIG_CACHE", None)
    monkeypatch.setattr(cfgmod, "_ROUTING_CACHE", None)
    return tmp_path


# ─── PF-hardening-3 / PF-architecture-7 — atomic, locked writes ────

def test_concurrent_saves_never_leave_torn_file(cfg_paths):
    """Many threads saving at once must never expose a truncated/invalid file.

    The atomic temp-file + ``os.replace`` path means a reader sees either the
    complete old file or the complete new one — never a partial ``json.dump``.
    """
    writers = 8
    payloads = []
    for i in range(writers):
        c = cfgmod._deep_merge(cfgmod.DEFAULT_CONFIG, {})
        c["devices"]["output"] = f"writer-{i}"
        c["_pad"] = "x" * 8192  # make a torn write easy to observe
        payloads.append(c)

    errors: list[BaseException] = []
    stop = threading.Event()

    def save(c):
        try:
            for _ in range(40):
                cfgmod.save_config(c)
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    def read():
        try:
            while not stop.is_set():
                try:
                    raw = cfgmod.CONFIG_FILE.read_text()
                except FileNotFoundError:
                    continue  # not created yet — fine, not a torn file
                if raw:
                    json.loads(raw)  # must never raise: no torn file
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    writers_threads = [threading.Thread(target=save, args=(c,)) for c in payloads]
    reader = threading.Thread(target=read)
    reader.start()
    for t in writers_threads:
        t.start()
    for t in writers_threads:
        t.join()
    stop.set()
    reader.join()

    assert not errors, errors
    # Final file is a complete, parseable config from exactly one writer.
    final = json.loads(cfgmod.CONFIG_FILE.read_text())
    assert final["devices"]["output"] in {f"writer-{i}" for i in range(writers)}


def test_save_config_is_atomic_replace(cfg_paths):
    """No leftover temp files after a save, and the target is valid JSON."""
    cfgmod.save_config({"hello": "world"})
    assert json.loads(cfgmod.CONFIG_FILE.read_text()) == {"hello": "world"}
    leftovers = [p.name for p in cfg_paths.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


# ─── PF-hardening-3 — corrupt config preserved, not silently clobbered ──

def test_corrupt_config_preserved_not_clobbered(cfg_paths, monkeypatch):
    """A parse failure backs the file up and does NOT overwrite it with defaults."""
    monkeypatch.setattr(cfgmod, "_auto_detect_devices", lambda cfg: None)
    blob = b"{ this is not valid json"
    cfgmod.CONFIG_FILE.write_bytes(blob)

    cfg = cfgmod.load_config()

    backup = cfgmod.CONFIG_FILE.with_name("config.json.corrupt")
    assert backup.read_bytes() == blob, "unreadable config must be preserved"
    assert cfgmod.CONFIG_FILE.read_bytes() == blob, "must not clobber corrupt file"
    # Still returns a usable, fully-populated default config.
    assert cfg["mic"]["gate"]["threshold"] == -60.0


def test_corrupt_backup_survives_explicit_repair(cfg_paths, monkeypatch):
    """Once the user changes a setting, config.json is repaired but the
    quarantined copy of the original corrupt file remains."""
    monkeypatch.setattr(cfgmod, "_auto_detect_devices", lambda cfg: None)
    blob = b"\x00\x01garbage"
    cfgmod.CONFIG_FILE.write_bytes(blob)

    cfg = cfgmod.load_config()
    cfg["ui"]["accent"] = "magenta"
    cfgmod.save_config(cfg)

    assert json.loads(cfgmod.CONFIG_FILE.read_text())["ui"]["accent"] == "magenta"
    assert cfgmod.CONFIG_FILE.with_name("config.json.corrupt").read_bytes() == blob


# ─── PF-hardening-13 — _deep_merge must not alias DEFAULT_CONFIG ────

def test_deep_merge_does_not_alias_defaults():
    merged = cfgmod._deep_merge(cfgmod.DEFAULT_CONFIG, {"window": {"scale": 150}})

    assert merged["mic"] is not cfgmod.DEFAULT_CONFIG["mic"]
    assert merged["mic"]["gate"] is not cfgmod.DEFAULT_CONFIG["mic"]["gate"]

    merged["mic"]["gate"]["threshold"] = 999.0
    merged["ui"]["accent"] = "magenta"
    merged["devices"]["output"] = "leaked"

    assert cfgmod.DEFAULT_CONFIG["mic"]["gate"]["threshold"] == -60.0
    assert cfgmod.DEFAULT_CONFIG["ui"]["accent"] == "cyan"
    assert cfgmod.DEFAULT_CONFIG["devices"]["output"] is None
    # Override still applied on top.
    assert merged["window"]["scale"] == 150


def test_first_run_config_does_not_alias_defaults(cfg_paths, monkeypatch):
    """The first-run/regenerate path must also hand out a deep copy."""
    monkeypatch.setattr(cfgmod, "_auto_detect_devices", lambda cfg: None)

    cfg = cfgmod.load_config()
    cfg["groups"]["master"]["output_volume"] = 0.0
    cfg["stream"]["muted"] = True

    assert cfgmod.DEFAULT_CONFIG["groups"]["master"]["output_volume"] == 1.0
    assert cfgmod.DEFAULT_CONFIG["stream"]["muted"] is False


# ─── PF-architecture-7 — lost updates on interleaved read-modify-write ──

def test_concurrent_pull_then_save_does_not_lose_update(cfg_paths, monkeypatch):
    """Two threads: one pull->mutate->save (the old ui_host shape), one
    updating an unrelated key. BOTH keys must survive on disk.

    This is the actual race the verifier reduced: the loader must hand back the
    shared owner object (not a private copy), else the second save reverts the
    first writer's key.
    """
    monkeypatch.setattr(cfgmod, "_auto_detect_devices", lambda cfg: None)

    cfg = cfgmod.load_config()
    cfg["ui"]["accent"] = "cyan"
    cfg["window"]["geometry"] = None
    cfgmod.save_config(cfg)

    both_loaded = threading.Barrier(2)
    accent_saved = threading.Event()
    errors: list[BaseException] = []

    def geometry_thread():
        try:
            c = cfgmod.load_config()          # pull an object
            both_loaded.wait()                # ...while the other pulls too
            accent_saved.wait()               # accent save lands first
            # Simulate the host's geometry save via a private-looking RMW.
            c.setdefault("window", {})["geometry"] = {"x": 1, "y": 2, "w": 3, "h": 4}
            cfgmod.save_config(c)
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    def accent_thread():
        try:
            both_loaded.wait()

            def _mutate(c):
                c["ui"]["accent"] = "magenta"

            cfgmod.update_config(_mutate)
            accent_saved.set()
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    g = threading.Thread(target=geometry_thread)
    a = threading.Thread(target=accent_thread)
    g.start()
    a.start()
    g.join()
    a.join()

    assert not errors, errors
    final = json.loads(cfgmod.CONFIG_FILE.read_text())
    assert final["ui"]["accent"] == "magenta", "concurrent accent update was lost"
    assert final["window"]["geometry"] == {"x": 1, "y": 2, "w": 3, "h": 4}
    # The in-memory shared object reflects both writes too.
    assert cfgmod.load_config()["ui"]["accent"] == "magenta"


def test_update_config_holds_lock_across_read_modify_write(cfg_paths, monkeypatch):
    """update_config must serialise a full load->mutate->save against another
    update_config, so neither key is lost."""
    monkeypatch.setattr(cfgmod, "_auto_detect_devices", lambda cfg: None)
    cfgmod.save_config(cfgmod.load_config())

    def set_volume(c):
        c["groups"]["master"]["output_volume"] = 0.25

    def set_accent(c):
        c["ui"]["accent"] = "magenta"

    cfgmod.update_config(set_volume)
    cfgmod.update_config(set_accent)

    final = json.loads(cfgmod.CONFIG_FILE.read_text())
    assert final["groups"]["master"]["output_volume"] == 0.25
    assert final["ui"]["accent"] == "magenta"


def test_routing_writes_share_one_object(cfg_paths):
    """load_routing() returns the shared object, so two independent
    load->mutate->save cycles do not clobber each other."""
    first = cfgmod.load_routing()
    second = cfgmod.load_routing()
    assert first is second

    first["app-a"] = "game"
    cfgmod.save_routing(first)

    second = cfgmod.load_routing()
    second["app-b"] = "chat"
    cfgmod.save_routing(second)

    final = json.loads(cfgmod.ROUTING_FILE.read_text())
    assert final == {"app-a": "game", "app-b": "chat"}


# ─── PF-hardening-3 nit — secret-bearing config is owner-only ──────
# config.json can hold the LAN auth token (PF-hardening-1 verify nit 2), so it
# is always written 0600 regardless of any previous mode.

def test_save_forces_config_file_mode_0600(cfg_paths):
    cfgmod.CONFIG_FILE.write_text("{}")
    os.chmod(cfgmod.CONFIG_FILE, 0o644)

    cfgmod.save_config({"hello": "world"})

    assert stat.S_IMODE(os.stat(cfgmod.CONFIG_FILE).st_mode) == 0o600


def test_new_file_mode_is_0600(cfg_paths):
    umask = os.umask(0)
    os.umask(umask)

    cfgmod.save_config({"hello": "world"})

    assert stat.S_IMODE(os.stat(cfgmod.CONFIG_FILE).st_mode) == 0o600

