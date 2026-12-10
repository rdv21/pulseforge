#!/usr/bin/env python3
"""PulseForge launch script.

**Default (P7 cutover, 2026-10-16): the QtWebEngine desktop host** — the ported
single-HTML/JS UI from ``pulseforge/web/`` shown in a real always-on-top OS
window by ``pulseforge.ui_host``.

The QML ``ApplicationWindow`` path (``pulseforge.main``) is **retired from the
launch path, not deleted**: it stays one env var or one flag away
(``PULSEFORGE_UI=qml`` / ``--ui=qml`` / ``--qml``), so a bad cutover is a
one-line revert — see ``pf-redesign/P7-CUTOVER-REPORT.md`` for the exact command.

Why this module exists (and not a bare ``-m pulseforge.ui_host``)
----------------------------------------------------------------
``ui_host.py`` is **view-only**: it loads ``http://127.0.0.1:8765/`` in a
WebEngine view.  It does **not** start the PipeWire graph, the virtual sinks, the
mic chain or the web server — under the old QML default all of that was started
*inside* ``pulseforge.main`` (``PulseForgeBridge`` + ``WebServer``) alongside the
QML window.  So the cutover is not a rename: the launch path must bring the
backend up **and** then hand off to the host.

Ordering constraint: the backend is started first, **without** creating a Qt
application, because ``ui_host`` creates the one permitted
``QGuiApplication`` (a second instance raises
``RuntimeError: libshiboken: ... destroy the QGuiApplication singleton``).
``PulseForgeBridge`` and its timers are constructed and started before that app
exists; the host's event loop then drives them (verified live).

Resolution order (first match wins):

1. explicit command line: ``--ui=qml`` / ``--ui qml`` / ``--qml`` → QML;
   ``--ui=host`` / ``--ui host`` / ``--host`` / ``--web-host`` / ``--ui-host``
   → host.  Consumed here (before Qt parses argv); everything else is passed
   through untouched to whichever entry point runs.
2. ``PULSEFORGE_UI`` = ``qml`` | ``host``.
3. legacy opt-in ``PULSEFORGE_UI_HOST=1`` → host.
4. default: **host**.
"""
import os
import shutil
import signal
import sys

# Add project to path
script_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(script_dir))

DEFAULT_WEB_PORT = 8765
_HOST_ARGV = ("--host", "--web-host", "--ui-host", "--webengine-host")
_QML_ARGV = ("--qml", "--qml-ui", "--legacy-qml")
_TRUTHY = ("1", "true", "yes", "on")


def _ensure_qt_platform():
    """Pick a Qt platform plugin that actually exists on this system.

    ``pulseforge.sh`` does this for the shell path, but every other entry point
    -- the ``pip`` console script, a ``.desktop`` Exec line, an installed venv
    launcher -- calls this module directly and used to inherit Qt's guess. On an
    X11-only desktop (Linux Mint ships Cinnamon on Xorg) Qt still selects
    ``wayland`` and dies at startup with:

        Failed to create wl_display (No such file or directory)
        qt.qpa.plugin: Could not load the Qt platform plugin "wayland"
        This application failed to start because no Qt platform plugin could
        be initialized.

    Verified on Linux Mint 22.3 (X11, no WAYLAND_DISPLAY). Do not override an
    explicit user choice, and never hardcode a socket name: prefer an inherited
    value, else the lowest-numbered live wayland socket, else xcb.
    """
    if os.environ.get("QT_QPA_PLATFORM"):
        return
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"

    def _live(name):
        return os.path.exists(os.path.join(runtime, name))

    wl = os.environ.get("WAYLAND_DISPLAY", "")
    if wl and _live(wl):
        os.environ["QT_QPA_PLATFORM"] = "wayland"
        return
    try:
        for entry in sorted(os.listdir(runtime)):
            if entry.startswith("wayland-") and not entry.endswith(".lock"):
                os.environ["WAYLAND_DISPLAY"] = entry
                os.environ["QT_QPA_PLATFORM"] = "wayland"
                return
    except OSError:
        pass
    # No usable Wayland socket: X11 if we have a display, else let Qt decide.
    if os.environ.get("DISPLAY"):
        os.environ["QT_QPA_PLATFORM"] = "xcb"


def _select_ui(argv):
    """Return ``"host"`` or ``"qml"`` and drop the consumed tokens from *argv*."""
    explicit = None
    remaining = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in _HOST_ARGV:
            explicit = "host"
        elif arg in _QML_ARGV:
            explicit = "qml"
        elif arg.startswith("--ui="):
            mode = arg.split("=", 1)[1].strip().lower()
            explicit = "qml" if mode == "qml" else "host"
        elif arg == "--ui" and i + 1 < len(argv):
            mode = argv[i + 1].strip().lower()
            explicit = "qml" if mode == "qml" else "host"
            i += 1
        else:
            remaining.append(arg)
        i += 1
    argv[:] = remaining

    if explicit is not None:
        return explicit

    env = os.environ.get("PULSEFORGE_UI", "").strip().lower()
    if env in ("qml", "qt", "legacy"):
        return "qml"
    if env in ("host", "web", "webengine"):
        return "host"
    if os.environ.get("PULSEFORGE_UI_HOST", "").strip().lower() in _TRUTHY:
        return "host"
    return "host"


def _pop_web_port(argv):
    """Consume ``--web-port`` (default 8765); ``ui_host`` has no such flag."""
    port = DEFAULT_WEB_PORT
    rest = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg.startswith("--web-port="):
            port = int(arg.split("=", 1)[1])
        elif arg == "--web-port" and i + 1 < len(argv):
            port = int(argv[i + 1])
            i += 1
        else:
            rest.append(arg)
        i += 1
    argv[:] = rest
    return port


def _pop_control_port(argv):
    """Peek ``--control-port`` (default 8790) WITHOUT consuming it.

    ``ui_host`` parses its own ``--control-port``, so leave the tokens in
    ``argv`` for it; we only need the value here to probe the live instance's
    control socket before starting a second backend.
    """
    default = 8790
    for i, arg in enumerate(argv):
        if arg.startswith("--control-port="):
            try:
                return int(arg.split("=", 1)[1])
            except ValueError:
                return default
        if arg == "--control-port" and i + 1 < len(argv):
            try:
                return int(argv[i + 1])
            except ValueError:
                return default
    return default


def _pop_lan_flag(argv):
    """Consume LAN opt-in flags; return (flag, host).

    Opt-in LAN exposure (PF-hardening-1 / D-1). Recognised forms:

      --allow-lan / --lan                enable, use configured web.bind_host
      --allow-lan=HOST / --lan=HOST      enable, bind HOST
      --lan-host=HOST / --lan-host HOST  enable, bind HOST

    The bare flag never consumes the following token, so ``--allow-lan qml``
    leaves ``qml`` in argv for the UI selector (verify nit 3).
    """
    allow = False
    host = None
    rest = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("--allow-lan", "--lan"):
            allow = True
        elif arg.startswith("--allow-lan=") or arg.startswith("--lan="):
            allow = True
            host = arg.split("=", 1)[1].strip() or None
        elif arg.startswith("--lan-host="):
            allow = True
            host = arg.split("=", 1)[1].strip() or None
        elif arg == "--lan-host" and i + 1 < len(argv):
            allow = True
            host = argv[i + 1]
            i += 1
        else:
            rest.append(arg)
        i += 1
    argv[:] = rest
    return allow, host


def _enable_lan(host=None):
    """Persist ``web.allow_lan`` (and optionally ``web.bind_host``)."""
    from pulseforge.backend import config as _config

    def _mutate(cfg):
        web = cfg.setdefault("web", {})
        web["allow_lan"] = True
        if host:
            web["bind_host"] = host

    try:
        _config.update_config(_mutate)
    except Exception as exc:  # never let an opt-in flag abort the launch
        print(f"[pulseforge] could not persist LAN setting: {exc}", flush=True)


def _run_qml():
    from pulseforge.main import main as qml_main
    qml_main()


def _run_host(argv):
    """Bring the backend up, then run the QtWebEngine host against it.

    **Single-instance guard.** PulseForge minimizes to the tray (it does not
    quit on window close), so clicking the pinned taskbar/launcher entry while
    it is already running used to start a WHOLE second backend: a fresh set of
    virtual channels/recorders was spun up, then ``WebServer.start`` failed to
    bind 0.0.0.0:8765 ("Address already in use") and the second process died —
    leaving the owner a "channels started again" notification and no window.
    We now probe the running host's control socket first; if it answers, we ask
    it to show/raise the existing window and exit without touching PipeWire.
    """
    from pulseforge.main import PulseForgeBridge
    from pulseforge.backend.web_server import WebServer
    from pulseforge.ui_host import main as host_main, _http_get_json
    import fcntl

    web_port = _pop_web_port(argv)
    control_port = _pop_control_port(argv)
    allow_lan, lan_host = _pop_lan_flag(argv)
    if allow_lan:
        _enable_lan(lan_host)

    # Race-safe single-instance guard. The control-socket probe below handles
    # the ordinary "already running" case; the flock closes the narrow window
    # where two launches start at once and BOTH would bring up a backend
    # (touching PipeWire) before one fails on the :8765 bind. Take an exclusive
    # lock keyed on the control port; if it is already held, another instance is
    # starting or live, so raise it and exit rather than duplicate the graph.
    lock_path = os.path.join(
        os.environ.get("XDG_RUNTIME_DIR", "/tmp"),
        f"pulseforge-host-{control_port}.lock",
    )
    lock_fh = open(lock_path, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        # Someone holds it: ask that instance to show its window, then leave.
        _http_get_json("127.0.0.1", control_port, "/show")
        print("[pulseforge] already running (lock held); raised existing window.", flush=True)
        return 0

    # Is another PulseForge host already live on the control port?
    status = _http_get_json("127.0.0.1", control_port, "/status")
    if isinstance(status, dict) and status.get("ready"):
        _http_get_json("127.0.0.1", control_port, "/show")
        print("[pulseforge] already running; raised existing window.", flush=True)
        return 0

    # ffmpeg is a system package (shelled out by name for soundboard MP3
    # publish/trim; see backend/soundboard.py). Missing it would otherwise fail
    # silently until the first publish, so surface it now, once, at startup.
    if shutil.which("ffmpeg") is None:
        print(
            "[pulseforge] WARNING: ffmpeg not found — soundboard MP3 publish/trim "
            "will be unavailable. Install it (apt: sudo apt install ffmpeg, "
            "dnf: sudo dnf install ffmpeg, pacman: sudo pacman -S ffmpeg).",
            flush=True,
        )

    bridge = PulseForgeBridge()
    bridge.start()
    web_server = WebServer(bridge, port=web_port)
    web_server.start()

    # App routing changes when apps launch/exit. The bridge computes the list on
    # its own timer and emits appsChanged; signpost every WS client so the App
    # Routing pane repaints without polling. Guarded: a missing signal must not
    # take the host down.
    try:
        bridge.appsChanged.connect(lambda: web_server.broadcast_type("apps"))
    except Exception:
        pass

    done = [False]

    def cleanup():
        if done[0]:
            return
        done[0] = True
        try:
            web_server.stop()
        except Exception:
            pass
        try:
            bridge.stop()
        except Exception:
            pass

    # systemd stop sends SIGTERM; without this the virtual sinks would leak on
    # every restart (the QML path installed the same handlers in main.py).
    def _sig(_signum, _frame):
        cleanup()
        os._exit(0)

    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)

    try:
        # The bridge was started before any QApplication existed, so its Qt
        # timers could not arm; hand it a callback that runs once ui_host has
        # created the app and an event dispatcher is live.
        return host_main(argv, on_app_ready=bridge.start_timers)
    finally:
        cleanup()


def main():
    _ensure_qt_platform()   # must run BEFORE anything imports PySide6
    if _select_ui(sys.argv) == "qml":
        _run_qml()
        return
    sys.exit(_run_host(sys.argv[1:]))


if __name__ == "__main__":
    main()
