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

# Serialises every config-file write in this process so concurrent writers
# cannot leave a torn file. save_config is called from ThreadingHTTPServer
# worker threads (web_server), the Qt bridge timers/slots (main) and the host
# Qt thread (ui_host). Reentrant so load_config can regenerate defaults via
# save_config while holding it, and so update_config can hold it across a full
# read-modify-write cycle.
#
# A lock alone cannot prevent lost updates for callers that reload from disk
# and mutate a *private* copy (load -> mutate -> save): the update written by
# another writer in between is clobbered. To close that window the module keeps
# ONE shared in-memory config/routing object (below): load_config()/load_routing()
# return the cached object every time, so concurrent writers mutate the same
# dict and only the values they actually changed are written back. Callers that
# still pull-then-change should prefer update_config()/update_routing(), which
# hold this lock across load -> mutate -> save.
_CONFIG_LOCK = threading.RLock()

# The process-wide config/routing objects. `None` means "not loaded yet".
_CONFIG_CACHE = None
_ROUTING_CACHE = None

# Process-wide cache of a LAN token minted when it could not be persisted.
# Server and ui_host both call ensure_web_token(); without this they could each
# mint a DIFFERENT random token when config.json is unwritable, so the LAN panel
# would 401 on every request. One source of truth (PF-hardening-1 verify nit 4).
_GENERATED_WEB_TOKEN = None

# Config-dir isolation (PulseForge Sonar-mic-chain campaign).
#
# The default location is ``~/.config/pulseforge`` — the SAME directory the
# user's live installed app reads. A second instance launched from a separate
# checkout (e.g. the ``pulseforge-sonar`` build copy) must NOT read or write the
# live app's config, or a probe/experiment would silently mutate the user's real
# settings. Setting ``PULSEFORGE_CONFIG_DIR`` relocates the whole config tree
# (config.json, app-routing.json, eq-presets) for that process only.
#
# It is an explicit env var with no effect when unset, so the installed app and
# every existing test keep the exact behaviour they had before.
_cfg_dir_env = os.environ.get("PULSEFORGE_CONFIG_DIR", "").strip()
CONFIG_DIR = Path(_cfg_dir_env).expanduser() if _cfg_dir_env else Path.home() / ".config" / "pulseforge"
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
        # Capture pre-gain (linear 0..1) — Sonar's chatmix_gain analogue, the
        # FIRST DSP stage after the sanitizer (CAMPAIGN §3, D-2).
        "gain": 1.0,
        # Gate: threshold −60…−10 dB (default −60 per Sonar); `offset` is the
        # auto-mode margin above the tracked noise floor (Sonar value 3.0, was
        # 12.0); `hysteresis` is the close-below-open margin in dB (D-7).
        "gate":      {"threshold": -60.0, "enabled": False, "attack": 25.0, "hold": 300.0, "release": 200.0, "range": -25.0, "auto_threshold": False, "offset": 3.0, "hysteresis": 3.0},
        "eq":        {"enabled": True, "bands": []},  # populated from preset (up to 10 bands w/ type)
        "deepvqe":   {"enabled": True, "strength": 0.9, "tail_preserve": 0.5},  # AI denoiser (ONNX); ON by default; tail_preserve keeps end-of-sentence body
        "aec":       {"enabled": False, "reference": ""},  # opt-in echo canceller (Sonar default: off), "" = no reference
        "hpf":       {"enabled": True, "freq": 80.0},  # high-pass (rumble/plosives)
        "ambient_nr": {"enabled": False, "level": 0.35},  # spectral NR (Sonar default OFF; DeepVQE supersedes it anyway)
        "impact_nr": {"enabled": False, "aggressiveness": 0.0},  # transient/impulse suppressor (Sonar default OFF)
        "vol_stab":  {"enabled": False, "level": 0.0},  # volume stabilizer (Sonar default OFF)
        "mbcomp":    {"enabled": False},  # multiband compressor — OFF on mic (D-3; Sonar render territory)
        "limiter":   {"enabled": True, "ceiling": -1.0},  # output limiter (kept as safety, D-4)
        "compressor": {"enabled": False, "threshold": -20.0, "amount": 3.0, "attack": 5.0, "release": 180.0, "makeup": 0.0},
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
    # Web control panel (PF-hardening-1 / DECISIONS D-1). The panel binds
    # loopback by default; exposing it on the LAN is an EXPLICIT opt-in that
    # then REQUIRES a bearer token on every HTTP route and the WebSocket
    # handshake, and replaces the old wildcard CORS with an allow-list.
    #   allow_lan:       LAN exposure. Default off — never implicit.
    #   bind_host:       interface to bind when allow_lan is on (ignored
    #                    otherwise; default 0.0.0.0 = every NIC).
    #   token:           shared secret for LAN mode. When left empty and
    #                    allow_lan is on, one is generated, persisted here and
    #                    printed once at startup.
    #   allowed_origins: extra CORS origins accepted in LAN mode. Loopback
    #                    origins are always accepted; `*` is never sent.
    "web": {
        "allow_lan": False,
        "bind_host": "0.0.0.0",
        "token": "",
        "allowed_origins": [],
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


def _fsync_dir(directory):
    """fsync *directory* so an ``os.replace`` rename survives power loss."""
    try:
        dfd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def _atomic_write_json(path, data, mode=None):
    """Serialise *data* to *path* atomically.

    Writes to a temp file in the same directory and ``os.replace``s it over the
    destination, so a reader (or a crash / concurrent writer) can never observe
    a truncated or half-written file: it sees either the old file or the new
    one, never a mix. The destination's mode is preserved (a fresh file gets the
    usual umask-respecting 0666 default), and the directory is fsynced after the
    rename for durability. See PF-hardening-3 / PF-architecture-7.

    When *mode* is given it OVERRIDES the preserved/default mode — used for the
    secret-bearing ``config.json`` (0644 -> 0600) so a LAN auth token is never
    world-readable (PF-hardening-1 verify nit 2).
    """
    try:
        prev_mode = os.stat(path).st_mode & 0o777
    except OSError:
        prev_mode = None
    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(tmp_fd, "w") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        elif prev_mode is not None:
            os.chmod(tmp_name, prev_mode)
        else:
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(tmp_name, 0o666 & ~umask)
        os.replace(tmp_name, path)
        _fsync_dir(path.parent)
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
    """Return the process-wide config object (loaded and cached once).

    The SAME dict is returned on every call, so all writers in this process
    mutate one owner object rather than reloading private copies. That, plus the
    lock held across ``update_config``, means a concurrent update to an
    unrelated key is never clobbered.
    """
    global _CONFIG_CACHE
    with _CONFIG_LOCK:
        if _CONFIG_CACHE is not None:
            return _CONFIG_CACHE
        ensure_dirs()
        if CONFIG_FILE.exists():
            try:
                with open(CONFIG_FILE) as f:
                    cfg = json.load(f)
                # merge with defaults for any missing keys
                _CONFIG_CACHE = _deep_merge(DEFAULT_CONFIG, cfg)
                return _CONFIG_CACHE
            except (json.JSONDecodeError, IOError) as exc:
                _preserve_corrupt_config(exc)
                # Do NOT overwrite the unreadable file with defaults here — an
                # explicit save (e.g. a user settings change) will repair it.
                cfg = _deep_merge(DEFAULT_CONFIG, {})
                _auto_detect_devices(cfg)
                _CONFIG_CACHE = cfg
                return _CONFIG_CACHE
        # First run — auto-detect hardware
        cfg = _deep_merge(DEFAULT_CONFIG, {})
        _auto_detect_devices(cfg)
        _CONFIG_CACHE = cfg
        save_config(cfg)
        return _CONFIG_CACHE


def save_config(config=None):
    """Persist *config* (defaults to the shared config object) atomically.

    Adopts the persisted object as the shared one so a later ``load_config``
    returns exactly what was last written.
    """
    global _CONFIG_CACHE
    ensure_dirs()
    with _CONFIG_LOCK:
        if config is None:
            config = _CONFIG_CACHE if _CONFIG_CACHE is not None else load_config()
        _atomic_write_json(CONFIG_FILE, config, mode=0o600)
        _CONFIG_CACHE = config


def update_config(mutator):
    """Run ``mutator(cfg)`` on the shared config under the lock, then save.

    Holds ``_CONFIG_LOCK`` across the whole load -> mutate -> save cycle, so it
    is the safe pattern for a pull-then-change caller (e.g. the host's geometry
    save) that must not clobber a concurrent update to an unrelated key.
    Returns whatever ``mutator`` returns.
    """
    with _CONFIG_LOCK:
        cfg = load_config()
        result = mutator(cfg)
        save_config(cfg)
        return result


def load_routing():
    """Return the process-wide routing object (loaded and cached once)."""
    global _ROUTING_CACHE
    with _CONFIG_LOCK:
        if _ROUTING_CACHE is not None:
            return _ROUTING_CACHE
        ensure_dirs()
        if ROUTING_FILE.exists():
            try:
                with open(ROUTING_FILE) as f:
                    _ROUTING_CACHE = json.load(f)
                    return _ROUTING_CACHE
            except (json.JSONDecodeError, IOError):
                pass
        _ROUTING_CACHE = dict(DEFAULT_ROUTING)
        return _ROUTING_CACHE


def save_routing(routing=None):
    global _ROUTING_CACHE
    ensure_dirs()
    with _CONFIG_LOCK:
        if routing is None:
            routing = _ROUTING_CACHE if _ROUTING_CACHE is not None else load_routing()
        _atomic_write_json(ROUTING_FILE, routing, mode=0o600)
        _ROUTING_CACHE = routing


def update_routing(mutator):
    """Locked load -> mutate -> save for routing (see ``update_config``)."""
    with _CONFIG_LOCK:
        routing = load_routing()
        result = mutator(routing)
        save_routing(routing)
        return result


# ─── Web control-panel binding + auth (PF-hardening-1 / DECISIONS D-1) ────────
# Loopback is the only implicit bind target. Anything else must be asked for
# via `web.allow_lan`, and LAN mode always carries a token.
LOCALHOST_BIND_HOST = "127.0.0.1"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def is_loopback_host(host) -> bool:
    """True when *host* names the local machine (and so needs no auth)."""
    return str(host or "").strip().lower() in _LOOPBACK_HOSTS


def resolve_web_settings(cfg=None) -> dict:
    """Resolve the EFFECTIVE web-server bind + auth settings from config.

    LAN exposure is opt-in: unless ``web.allow_lan`` is true the bind host is
    forced to loopback, so a config can never expose the panel implicitly.
    Returns ``{host, allow_lan, token, allowed_origins}``.

    Passing *cfg* inspects that mapping; omitting it reads the shared config.
    """
    if cfg is None:
        cfg = load_config()
    web = cfg.get("web") or {}
    allow_lan = bool(web.get("allow_lan", False))
    bind_host = str(web.get("bind_host") or DEFAULT_CONFIG["web"]["bind_host"]).strip()
    if not bind_host:
        bind_host = DEFAULT_CONFIG["web"]["bind_host"]
    host = bind_host if allow_lan else LOCALHOST_BIND_HOST
    token = str(web.get("token") or "").strip()
    origins = [
        str(o).strip()
        for o in (web.get("allowed_origins") or [])
        if str(o).strip()
    ]
    return {
        "host": host,
        "allow_lan": allow_lan,
        "token": token,
        "allowed_origins": origins,
    }


def generate_web_token() -> str:
    """A fresh, URL-safe random token for LAN auth."""
    import secrets

    return secrets.token_urlsafe(32)


def ensure_web_token(cfg=None) -> str:
    """Return the LAN auth token, generating + persisting one if needed.

    No-op (returns ``""``) while LAN mode is off — the default localhost panel
    has no login, so we never invent a token the user did not ask for. Once LAN
    mode is on and no token is set, a random one is written to ``web.token`` so
    it stays stable across restarts (and is printed once at startup).
    """
    settings = resolve_web_settings(cfg)
    if not settings["allow_lan"]:
        return settings["token"]
    if settings["token"]:
        return settings["token"]

    global _GENERATED_WEB_TOKEN
    if _GENERATED_WEB_TOKEN:
        return _GENERATED_WEB_TOKEN

    token = generate_web_token()
    _GENERATED_WEB_TOKEN = token

    def _set(c):
        c.setdefault("web", {})["token"] = token

    try:
        update_config(_set)
    except Exception:
        # Persisting failed — still return the SAME cached token on every call
        # so the server and ui_host always agree (and this run is authenticated);
        # the operator can set web.token explicitly.
        logger.warning("could not persist generated web.token; using it in-memory")
    return token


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
