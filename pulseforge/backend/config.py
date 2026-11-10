"""Config management for PulseForge."""
import copy
import json
import logging
import os
import shutil
import tempfile
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# Serialises every config-file reader/writer in this process. save_config is
# called from ThreadingHTTPServer worker threads (web_server), the Qt bridge
# timers/slots (main) and the host Qt thread (ui_host); without it, concurrent
# read-modify-write cycles (and the atomic replace below) can interleave and
# lose updates or leave a torn file. Reentrant so load_config can regenerate
# defaults via save_config while holding it.
_CONFIG_LOCK = threading.RLock()

CONFIG_DIR = Path.home() / ".config" / "pulseforge"
CONFIG_FILE = CONFIG_DIR / "config.json"
ROUTING_FILE = CONFIG_DIR / "app-routing.json"
EQ_PRESETS_DIR = CONFIG_DIR / "eq-presets"

DEFAULT_CONFIG = {
    "devices": {
        "output": None,   # sink node name
        "input": None,    # source node name
        "aux_input": None,  # external source routed into the Aux channel
        "stream": None,   # stream destination sink node name
    },
    "groups": {
        "master": {"output_volume": 1.0, "stream_volume": 1.0, "stream_enabled": False, "mute": False, "solo": False},
        "chat":   {"output_volume": 1.0, "stream_volume": 1.0, "stream_enabled": True,  "muted": False, "solo": False},
        "game":   {"output_volume": 1.0, "stream_volume": 1.0, "stream_enabled": True,  "muted": False, "solo": False},
        "media":  {"output_volume": 1.0, "stream_volume": 1.0, "stream_enabled": False, "muted": False, "solo": False},
        "aux":    {"output_volume": 1.0, "stream_volume": 1.0, "stream_enabled": False, "muted": False, "solo": False},
    },
    "mic": {
        "volume": 1.0,
        "muted": False,
        "monitor": False,
        "processing_enabled": True,
        "gate":      {"threshold": -50.0, "enabled": True, "attack": 25.0, "hold": 300.0, "release": 200.0, "range": -25.0, "auto_threshold": False, "offset": 12.0},
        "eq":        {"enabled": True, "bands": []},  # populated from preset
        "deepvqe":   {"enabled": False, "strength": 0.7},  # AI denoiser (ONNX)
        "hpf":       {"enabled": True, "freq": 90.0},  # high-pass (rumble/plosives)
        "ambient_nr": {"enabled": True, "level": 0.4},  # adaptive spectral NR
        "mbcomp":    {"enabled": True},  # multiband compressor
        "limiter":   {"enabled": True, "ceiling": -1.0},  # output limiter
        "compressor": {"threshold": -20.0, "amount": 3.0, "enabled": True, "attack": 3.0, "release": 250.0, "makeup": 0.0},
    },
    "stream": {
        "volume": 1.0,
        "muted": False,
        "mono_check": False,
    },
    # Window behaviour (Settings > Window). `remember` restores the last
    # user-resized geometry (the launch size is otherwise the fixed wing-closed
    # content size); `ontop` keeps the window above others; `start_minimized`
    # launches to the tray. `geometry` is written by the host when remember is on.
    "window": {
        "remember": False,
        "ontop": True,
        "start_minimized": False,
        "geometry": None,
        # UI scale percent (Settings > Window). Scales the WHOLE UI: QML
        # WebEngineView.zoomFactor = scale/100 on all four views, and every OS
        # window size is multiplied by the same factor (the host is the ONE
        # place that multiplies; the page stays scale-agnostic).
        "scale": 100,
    },
    # Appearance / UI preferences (accent, finish, theme, wing width, tab).
    # These used to live ONLY in WebEngine localStorage, which the WebEngine
    # profile never flushed to disk on the app's os._exit(0) shutdown path, so
    # the accent colour reset to cyan on every restart. The durable copy lives
    # here (config.json) and is mirrored to/from localStorage by the UI.
    "ui": {
        "accent": "cyan",
        "accentCustom": "",
        "finish": "flat",
        "theme": "dark",
        "wing": 292,
        "tab": None,
    },
    "sample_rate": 48000,
}

DEFAULT_ROUTING = {
    # app name (as reported by PipeWire) -> group name
    # empty = all new apps go to "aux"
}


def ensure_dirs():
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    EQ_PRESETS_DIR.mkdir(parents=True, exist_ok=True)


def _atomic_write_json(path, data):
    """Serialise *data* to *path* atomically.

    Writes to a temp file in the same directory and ``os.replace``s it over the
    destination, so a reader (or a crash / concurrent writer) can never observe
    a truncated or half-written file: it sees either the old file or the new
    one, never a mix. See PF-hardening-3 / PF-architecture-7.
    """
    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(tmp_fd, "w") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _preserve_corrupt_config(exc):
    """Keep a copy of an unreadable config.json and say so loudly.

    The old load path silently swallowed parse failures and rewrote the file
    with defaults, discarding every user setting with no trace. Now the
    unreadable file is preserved as ``config.json.corrupt`` and logged, and the
    caller returns in-memory defaults *without* clobbering config.json.
    """
    backup = CONFIG_FILE.with_name(CONFIG_FILE.name + ".corrupt")
    try:
        shutil.copyfile(CONFIG_FILE, backup)
        logger.warning(
            "config.json could not be parsed (%s); preserved a copy at %s "
            "and continuing with in-memory defaults", exc, backup,
        )
    except OSError as backup_exc:
        logger.warning(
            "config.json could not be parsed (%s) and could not be backed up "
            "(%s); continuing with in-memory defaults", exc, backup_exc,
        )


def load_config():
    ensure_dirs()
    with _CONFIG_LOCK:
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE) as f:
                    cfg = json.load(f)
                # merge with defaults for any missing keys
                return _deep_merge(DEFAULT_CONFIG, cfg)
            except (json.JSONDecodeError, IOError) as exc:
                _preserve_corrupt_config(exc)
                # Do NOT overwrite the unreadable file with defaults here — an
                # explicit save (e.g. a user settings change) will repair it.
                cfg = _deep_merge(DEFAULT_CONFIG, {})
                _auto_detect_devices(cfg)
                return cfg
        # First run — auto-detect hardware
        cfg = _deep_merge(DEFAULT_CONFIG, {})
        _auto_detect_devices(cfg)
        save_config(cfg)
        return cfg


def save_config(config):
    ensure_dirs()
    with _CONFIG_LOCK:
        _atomic_write_json(CONFIG_FILE, config)


def load_routing():
    ensure_dirs()
    if ROUTING_FILE.exists():
        try:
            with open(ROUTING_FILE) as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            pass
    return dict(DEFAULT_ROUTING)


def save_routing(routing):
    ensure_dirs()
    with _CONFIG_LOCK:
        _atomic_write_json(ROUTING_FILE, routing)


def list_eq_presets():
    ensure_dirs()
    presets = []
    for p in EQ_PRESETS_DIR.glob("*.json"):
        presets.append(p.stem)
    return sorted(presets)


def load_eq_preset(name):
    path = EQ_PRESETS_DIR / f"{name}.json"
    if path.exists():
        with open(path) as f:
            return json.load(f)
    return None


def save_eq_preset(name, bands):
    ensure_dirs()
    path = EQ_PRESETS_DIR / f"{name}.json"
    with open(path, "w") as f:
        json.dump({"bands": bands}, f, indent=2)


def _deep_merge(base, override):
    # Deep-copy the base so nested dicts from DEFAULT_CONFIG are never aliased
    # into the returned/live config: in-place writes through a merged config
    # (e.g. cfg.setdefault("window", {})) must not leak back into the module
    # defaults. See PF-hardening-13.
    result = copy.deepcopy(base)
    for k, v in override.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def _auto_detect_devices(cfg):
    """Auto-detect hardware input/output devices on first run.

    Sets sensible defaults without requiring user interaction.
    """
    import subprocess, re

    # Detect default output sink
    try:
        r = subprocess.run(
            ["pactl", "list", "short", "sinks"],
            capture_output=True, text=True, timeout=5
        )
        default_sink = None
        best_sink = None
        for line in r.stdout.strip().split("\n"):
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            name = parts[1]
            if "pulseforge" in name:
                continue
            # Prefer hardware sinks (alsa)
            if "alsa_output" in name:
                if best_sink is None:
                    best_sink = name
                # Prefer HDMI or analog stereo as default
                if "hdmi-stereo" in name or "analog-stereo" in name:
                    best_sink = name
                    break
        if best_sink:
            cfg["devices"]["output"] = best_sink
            print(f"  Auto-detect: output → {best_sink}")
    except Exception:
        pass

    # Detect input source (any hardware mic)
    try:
        r = subprocess.run(
            ["pactl", "list", "short", "sources"],
            capture_output=True, text=True, timeout=5
        )
        best_input = None
        for line in r.stdout.strip().split("\n"):
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            name = parts[1]
            if ".monitor" in name or "pulseforge" in name:
                continue
            if "alsa_input" in name:
                if best_input is None:
                    best_input = name
                # Prefer USB mics (Scarlett, Blue Yeti, etc)
                if "usb-" in name and "Mic" in name:
                    best_input = name
                    break
        if best_input:
            cfg["devices"]["input"] = best_input
            print(f"  Auto-detect: input → {best_input}")
    except Exception:
        pass

    # Stream device defaults to the same output
    cfg.setdefault("devices", {})["stream"] = cfg["devices"].get("output")
