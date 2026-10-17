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
import signal
import sys

# Add project to path
script_dir = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(script_dir))

DEFAULT_WEB_PORT = 8765
_HOST_ARGV = ("--host", "--web-host", "--ui-host", "--webengine-host")
_QML_ARGV = ("--qml", "--qml-ui", "--legacy-qml")
_TRUTHY = ("1", "true", "yes", "on")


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


def _run_qml():
    from pulseforge.main import main as qml_main
    qml_main()


def _run_host(argv):
    """Bring the backend up, then run the QtWebEngine host against it."""
    from pulseforge.main import PulseForgeBridge
    from pulseforge.backend.web_server import WebServer
    from pulseforge.ui_host import main as host_main

    web_port = _pop_web_port(argv)
    bridge = PulseForgeBridge()
    bridge.start()
    web_server = WebServer(bridge, port=web_port)
    web_server.start()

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
        return host_main(argv)
    finally:
        cleanup()


def main():
    if _select_ui(sys.argv) == "qml":
        _run_qml()
        return
    sys.exit(_run_host(sys.argv[1:]))


if __name__ == "__main__":
    main()
