#!/usr/bin/env python3
"""PulseForge QtWebEngine desktop host (P4-HOST).

Serves the new single-HTML/JS UI (``pulseforge/web/``) in a real, always-on-top
OS window and gives pop-outs **real OS windows** of their own.  This is the
re-created host described in SPEC §5 / §11.7 and BUILD-CONTRACTS P4.

Design (mirrors the Phase-0 spike that proved this box can do it —
``pf-redesign/spike/{run.py,spike3.py,spike_multi.py}``):

* **QtWebEngineQuick** (PySide6 6.12) — no browser, no bundler.
* **One root QML object.**  QML allows a single root per file, so a pop-out is a
  *nested* child ``Window`` (a second top-level ``Window`` in the same file is a
  syntax error and yields zero ``rootObjects``).  Proven in ``spike_multi.py``.
* **File-based QML.**  The QML is generated from an inline template to a temp
  file and loaded with ``engine.load(path)``.  PySide6 cannot copy Python
  callables into QML (``_pythonToCppCopy: Cannot convert (function) to C++``),
  so we never bridge callables; the two sides talk through QML properties.
* **Telemetry via ``document.title``.**  Because ``runJavaScript(script, cb)``
  is unusable (callback = callable bridge), the page's JS probe publishes its
  state into ``document.title``; QML's ``WebEngineView.title`` mirrors it and
  Python reads it synchronously.  This does not touch the OS title bar (the
  ``Window.title`` property is separate and stays static).
* **Control channel.**  A tiny loopback HTTP API (default ``127.0.0.1:8790``)
  lets the parent open/close a pop-out at runtime:
  ``GET /status`` · ``GET /popout/open?route=clip|mic|sb`` · ``GET /popout/close?route=``
  · ``GET /quit``.  Requests land on a queue drained on the Qt thread.

Environment (pure Wayland, as required): ``QTWEBENGINE_DISABLE_SANDBOX=1``,
``QT_QPA_PLATFORM=wayland``, ``DISPLAY`` unset — exactly what ``spike/run.py``
does.

Usage::

    python3 -m pulseforge.ui_host [--url URL] [--mode=gpu|nogpu]
                                  [--control-port N] [--no-ontop]
                                  [--seconds N] [--open-popouts clip,mic,sb]
                                  [--no-telemetry]

``--url`` defaults to the running web server (``http://127.0.0.1:8765/``); for a
render proof that does not depend on the backend, point it at a static copy of
``pulseforge/web/`` (e.g. ``python3 -m http.server 8791 -d <copy>``).
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

LOG_PREFIX = "[p4-host]"
DEFAULT_URL = "http://127.0.0.1:8765/"
DEFAULT_CONTROL_PORT = 8790
# How long the loopback HTTP worker waits for the Qt thread to answer an
# ``open_file`` command (Spec §10A: bounded 120 s; the worker NEVER touches Qt).
DIALOG_TIMEOUT = 120.0
# Fallback audio filter, kept in sync with SoundboardBackend.SUPPORTED_FILE_EXTS.
_DEFAULT_FILE_EXTS = (".mp3", ".wav", ".ogg", ".flac", ".opus")


def supported_file_exts():
    """The app's supported audio extensions (source of truth: the soundboard)."""
    try:
        from .backend.soundboard import SoundboardBackend
        exts = tuple(SoundboardBackend.SUPPORTED_FILE_EXTS)
        if exts:
            return exts
    except Exception:
        pass
    return _DEFAULT_FILE_EXTS
# The main window spawns at the GUARANTEED wing-closed content size. Wings ALWAYS
# boot closed (SPEC §11.5 — open/closed is never persisted, only the wing WIDTH),
# so the launch geometry is a known constant rather than something to detect.
# This is the page's own contentSize() with the wing closed, derived from the
# locked CSS geometry in web/css/tokens.css:
#   w = --main-w (864) + --railw (72) + 2*--gutter (0 in standalone)     = 936
#   h = titlebar (~52) + --main-h (486) + 2*--gutter (0)               = 538
# Spawning here means the OS window never appears at a wrong/default size and
# never shrinks on launch; the page only resizes on an actual wing toggle.
# Keep in lockstep with PF.shell.window.contentSize() (web/js/shell/window.js).
DEFAULT_WIDTH, DEFAULT_HEIGHT = 936, 538
POPOUT_GEOMETRY = {  # name -> (width, height, dx, dy)  (dx/dy are offsets from main)
    # The Soundboard and Clip Editor are ONE tabbed window (owner 2026-10-18:
    # "just the tab with soundboard as they are the same featureset"). The "clip"
    # route is still a valid CONTROL/JS target, but it resolves to the SAME
    # window as "sb", loaded on the Clip Editor tab — see HostWindows._open().
    # Height 800 = the Clip Editor's measured natural content (655 px of .pb
    # content + header + the 44 px tab strip + 2*18 px gutter = 788) with a
    # little slack, so the whole editor (rack, mix waveform, gain row,
    # transport, name/Export, Overwrite/Discard) fits without clipping. sb and
    # clip are the SAME window, so both carry the taller height.
    "clip": (900, 800, 90, 60),
    # mic is the tallest surface: its Advanced tab measures ~688 px of content
    # (header + tabs + swset + Ambient/Multiband/Gate-auto/Limiter + Gate-FULL +
    # Compressor-FULL), + 2*18 px gutter = ~724. 740 gives a little slack so the
    # whole Advanced pane shows without scrolling.
    "mic": (600, 740, 420, 140),
    # sb (Soundboard pop-out) is the widest surface: board + PAGES rail
    # (190 px) side by side, per SOUNDBOARD-POPOUT-SPEC §2 (owner-approved
    # 900 x 680, i.e. "a little bigger" than the 864 x 486 main window).
    # Clip and sb are the SAME window now: the taller of the two governs, so sb
    # also uses 900x800 (the soundboard simply has more breathing room).
    "sb": (900, 800, 90, 60),
}
# Qt::WindowStaysOnTopHint — asserted against QWindow.flags() as a bit.
ONTOP_FLAG = 0x00040000
# Qt::FramelessWindowHint — likewise.
FRAMELESS_FLAG = 0x00000800


def log(msg: str) -> None:
    """stdout with a clear prefix (never console.log / never alert)."""
    print(f"{LOG_PREFIX} {msg}", flush=True)


def icon_path() -> str:
    """Path to the PulseForge logo used for the OS window + system-tray icon.

    The master is ``pulseforge/Icon.png`` (2048x2048). Prefer it; fall back to
    the byte-identical copy that ships in ``pulseforge/qml/`` and then to the
    repo-root ``Icon.png`` so a packaging reshuffle never yields a blank icon.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = (
        os.path.join(here, "Icon.png"),
        os.path.join(here, "qml", "pulseforge-icon.png"),
        os.path.join(os.path.dirname(here), "Icon.png"),
    )
    for cand in candidates:
        if os.path.exists(cand):
            return cand
    return candidates[0]


def _http_get_json(host: str, port: int, path: str, timeout: float = 1.5):
    """Best-effort GET returning parsed JSON, or ``None`` on any failure."""
    import urllib.request

    url = f"http://{host}:{port}{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except Exception:
        return None


def _show_main(controller) -> None:
    """Show, raise and focus the main PulseForge window.

    Shared by the tray-icon click, the tray menu's Show action and the control
    API's ``/show`` (used by the single-instance guard when a second launch is
    requested). Wayland forbids a client positioning itself, but raise/activate
    is a legitimate compositor request, so the window still comes to front.
    """
    win = None
    try:
        win, _view = controller._find("main")
    except Exception:
        win = None
    if win is None:
        win = getattr(controller, "root", None)
    if win is None:
        return
    try:
        win.setProperty("visible", True)
    except Exception:
        pass
    for meth in ("raise_", "requestActivate"):
        try:
            getattr(win, meth)()
        except Exception:
            pass


# ─── environment ──────────────────────────────────────────────────────────────

def prepare_env(mode: str) -> None:
    """Pick a Qt platform that exists here, before Qt loads.

    This used to force Wayland unconditionally:

        os.environ.setdefault("QT_QPA_PLATFORM", "wayland")
        os.environ.pop("DISPLAY", None)   # pure Wayland

    which is correct on a Wayland session but fatal on an X11-only desktop:
    deleting DISPLAY leaves Qt with no way to reach the X server, so startup
    dies with 'qt.qpa.xcb: could not connect to display' / 'Could not load the
    Qt platform plugin "xcb"'. Verified on Linux Mint 22.3, whose Cinnamon
    session is Xorg (no WAYLAND_DISPLAY at all).

    Respect an explicit QT_QPA_PLATFORM; otherwise prefer a live Wayland
    socket and fall back to X11 rather than destroying DISPLAY.
    """
    os.environ["QTWEBENGINE_DISABLE_SANDBOX"] = "1"
    if not os.environ.get("QT_QPA_PLATFORM"):
        runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        wayland_ok = False
        wl = os.environ.get("WAYLAND_DISPLAY", "")
        if wl and os.path.exists(os.path.join(runtime, wl)):
            wayland_ok = True
        else:
            try:
                for entry in sorted(os.listdir(runtime)):
                    if entry.startswith("wayland-") and not entry.endswith(".lock"):
                        os.environ["WAYLAND_DISPLAY"] = entry
                        wayland_ok = True
                        break
            except OSError:
                pass
        os.environ["QT_QPA_PLATFORM"] = "wayland" if wayland_ok else "xcb"
    if mode == "nogpu":
        os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = "--disable-gpu --disable-gpu-compositing"


# ─── page telemetry probe (publishes into document.title) ─────────────────────

PROBE = r"""
(function(){
  if (window.__pfHostProbe) return;
  window.__pfHostProbe = 1;
  var f = 0, last = performance.now(), fps = 0;
  function pub(){
    var h = location.hash || '-';
    var popId = (h === '#clip') ? 'popClip' : (h === '#mic' ? 'popMic'
      : (h === '#sb' ? 'popSb' : null));
    var mw = document.getElementById('main') ? document.getElementById('main').offsetWidth : -1;
    var wg = document.getElementById('wing');
    var de = document.documentElement;
    document.title = 'PFHOST|fps=' + fps.toFixed(1)
      + '|app=' + (document.getElementById('app') ? '1' : '0')
      + '|kids=' + (document.body ? document.body.children.length : -1)
      + '|rs=' + document.readyState
      + '|hash=' + h
      + '|mw=' + mw
      + '|wing=' + (wg && wg.classList.contains('open') ? '1' : '0')
      + '|ac=' + (de.getAttribute('data-accent') || '-')
      + '|ach=' + (de.getAttribute('data-accent-hex') || '-')
      + '|ls=' + (function(){ try { return encodeURIComponent((localStorage.getItem('pf-ui')||'null')).slice(0,80); } catch(e){ return 'ERR'; } })()
      + '|pop=' + (popId ? (document.getElementById(popId) ? '1' : '0') : '0');
  }
  function loop(t){
    f++;
    if (t - last >= 1000){ fps = (f * 1000) / (t - last); f = 0; last = t; pub(); }
    requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);
  pub();
})();
"""


# ─── QML template ─────────────────────────────────────────────────────────────
# ONE root object.  Pop-outs are nested child Windows (SPEC §11.7).

QML_TEMPLATE = r"""
import QtQuick
import QtQuick.Window
import QtWebEngine
import QtWebChannel

Window {
    id: mainWin
    objectName: "mainWin"
    visible: __MAIN_VISIBLE__
    width: __MAIN_W__
    height: __MAIN_H__
    title: "PulseForge"
    flags: Qt.Window | Qt.FramelessWindowHint
    color: "transparent"
    property bool loaded: false
    property string loadError: ""

    /* ── NO WINDOW-WIDTH ANIMATION (deliberate, measured) ─────────────────
       Animating `width` here LOOKS stuttery on Wayland, and the cause is the
       platform, not the curve: an xdg-shell toplevel must ACK a configure from
       the compositor on every size change, so a client-driven width animation
       only commits ~10 times across a 300ms sweep (~25Hz) while the page itself
       renders a clean 60fps. Measured A/B: animating the width gave 10 chunky
       commits per transition, and removing the wing's CSS transition changed
       nothing (still 10) — proving the window edge, not layout, is the limit.

       So the window now resizes in ONE instant commit and the wing's own CSS
       transition (.3s, 60fps, compositor-cheap) provides all the visible motion.
       Nothing steps, because there is only one step. */

    /* JS -> host bridge: the page's window controls (minimize/close->tray,
       drag-to-move, edge-resize, content-driven resize). Registered from Python
       in ui_host.run() under the name `bridge`. */
    WebChannel { id: mainChannel; objectName: "mainChannel" }

    /* PERSISTENT WebEngine profile. The Qt default profile is OFF-THE-RECORD,
       and the QML `WebEngineProfile` ALSO defaults to off-the-record — a
       `storageName` alone does NOT make it persistent (verified: storageName set
       still reports offTheRecord==true, so localStorage is kept in memory only
       and NO UI preference survives a restart). You must set `offTheRecord:
       false` EXPLICITLY. Then Qt stores it under
       ~/.local/share/<app>/QtWebEngine/<storageName>. All four views share it so
       the pop-out windows see the same saved state. */
    WebEngineProfile { id: pf; objectName: "pfProfile"; storageName: "pulseforge"; offTheRecord: false }

    WebEngineView {
        id: mainView
        objectName: "mainView"
        anchors.fill: parent
        backgroundColor: "transparent"
        profile: pf
        webChannel: mainChannel
        zoomFactor: __ZOOM__
        url: "__MAIN_URL__"
        onLoadingChanged: function(req) {
            if (req.status === WebEngineView.LoadSucceededStatus) {
                mainWin.loaded = true
                if (__TELEMETRY__) runJavaScript(__PROBE__)
            } else if (req.status === WebEngineView.LoadFailedStatus) {
                mainWin.loadError = req.errorString
            }
        }
        onRenderProcessTerminated: function(st, code) { mainWin.loadError = "crash " + st + " " + code }
    }

    /* ── pop-out: Clip Editor (real OS window, nested child) ── */
    Window {
        id: clipWin
        objectName: "clipWin"
        visible: __CLIP_VISIBLE__
        width: __CLIP_W__
        height: __CLIP_H__
        x: mainWin.x + __CLIP_DX__
        y: mainWin.y + __CLIP_DY__
        title: "PulseForge — Clip Editor"
        /* frameless + transparent, like mainWin: the page draws the rounded
           frame (its own border + shadow over a transparent --gutter), so the
           OS gives no decoration and the corners read against the desktop. */
        flags: Qt.Window | Qt.FramelessWindowHint__ONTOP_FLAG__
        color: "transparent"
        property bool loaded: false
        property string loadError: ""

        /* its own channel: the page's ✕ asks the host to close THIS window,
           and the header drag asks it to move it (startSystemMove) */
        WebChannel { id: clipChannel; objectName: "clipChannel" }

        WebEngineView {
            id: clipView
            objectName: "clipView"
            anchors.fill: parent
            webChannel: clipChannel
            profile: pf
            backgroundColor: "transparent"
            zoomFactor: __ZOOM__
            url: "__CLIP_URL__"
            onLoadingChanged: function(req) {
                if (req.status === WebEngineView.LoadSucceededStatus) {
                    clipWin.loaded = true
                    if (__TELEMETRY__) runJavaScript(__PROBE__)
                } else if (req.status === WebEngineView.LoadFailedStatus) {
                    clipWin.loadError = req.errorString
                }
            }
            onRenderProcessTerminated: function(st, code) { clipWin.loadError = "crash " + st + " " + code }
        }
    }

    /* ── pop-out: Mic Settings (real OS window, nested child) ── */
    Window {
        id: micWin
        objectName: "micWin"
        visible: __MIC_VISIBLE__
        width: __MIC_W__
        height: __MIC_H__
        x: mainWin.x + __MIC_DX__
        y: mainWin.y + __MIC_DY__
        title: "PulseForge — Mic Settings"
        /* frameless + transparent, like mainWin (see the Clip Editor above) */
        flags: Qt.Window | Qt.FramelessWindowHint__ONTOP_FLAG__
        color: "transparent"
        property bool loaded: false
        property string loadError: ""

        /* its own channel: the page's ✕ asks the host to close THIS window,
           and the header drag asks it to move it (startSystemMove) */
        WebChannel { id: micChannel; objectName: "micChannel" }

        WebEngineView {
            id: micView
            objectName: "micView"
            anchors.fill: parent
            webChannel: micChannel
            profile: pf
            backgroundColor: "transparent"
            zoomFactor: __ZOOM__
            url: "__MIC_URL__"
            onLoadingChanged: function(req) {
                if (req.status === WebEngineView.LoadSucceededStatus) {
                    micWin.loaded = true
                    if (__TELEMETRY__) runJavaScript(__PROBE__)
                } else if (req.status === WebEngineView.LoadFailedStatus) {
                    micWin.loadError = req.errorString
                }
            }
            onRenderProcessTerminated: function(st, code) { micWin.loadError = "crash " + st + " " + code }
        }
    }

    /* ── pop-out: Soundboard (real OS window, nested child) ── */
    Window {
        id: sbWin
        objectName: "sbWin"
        visible: __SB_VISIBLE__
        width: __SB_W__
        height: __SB_H__
        x: mainWin.x + __SB_DX__
        y: mainWin.y + __SB_DY__
        title: "PulseForge — Soundboard"
        /* frameless + transparent, like mainWin (see the Clip Editor above) */
        flags: Qt.Window | Qt.FramelessWindowHint__ONTOP_FLAG__
        color: "transparent"
        property bool loaded: false
        property string loadError: ""

        /* its own channel: the page's ✕ asks the host to close THIS window,
           and the header drag asks it to move it (startSystemMove) */
        WebChannel { id: sbChannel; objectName: "sbChannel" }

        WebEngineView {
            id: sbView
            objectName: "sbView"
            anchors.fill: parent
            webChannel: sbChannel
            profile: pf
            backgroundColor: "transparent"
            zoomFactor: __ZOOM__
            url: "__SB_URL__"
            onLoadingChanged: function(req) {
                if (req.status === WebEngineView.LoadSucceededStatus) {
                    sbWin.loaded = true
                    if (__TELEMETRY__) runJavaScript(__PROBE__)
                } else if (req.status === WebEngineView.LoadFailedStatus) {
                    sbWin.loadError = req.errorString
                }
            }
            onRenderProcessTerminated: function(st, code) { sbWin.loadError = "crash " + st + " " + code }
        }
    }
}
"""


def _window_cfg() -> dict:
    """Read the persisted Settings > Window block (best-effort).

    Returns {remember, ontop, start_minimized, geometry, scale}. On any failure
    the defaults keep the pre-existing launch behaviour (fixed wing-closed size,
    on top, 100%), so a missing config can never break the host."""
    try:
        from .backend import config as _cfg
        w = (_cfg.load_config().get("window") or {})
    except Exception:
        w = {}
    try:
        _scale = int(w.get("scale", 100))
    except (TypeError, ValueError):
        _scale = 100
    return {
        "remember": bool(w.get("remember", False)),
        "ontop": bool(w.get("ontop", True)),
        "start_minimized": bool(w.get("start_minimized", False)),
        "geometry": w.get("geometry") or None,
        "scale": _scale,
    }


def _web_auth_token() -> str:
    """The LAN auth token the web server expects, or ``""``.

    Loopback/no-LAN mode returns ``""`` (no login), so the default host URL is
    unchanged. LAN mode returns the persisted token, which ``build_qml`` puts
    on every view's URL as ``?token=`` so the page can authenticate.
    """
    try:
        from .backend import config as _cfg
        return _cfg.ensure_web_token()
    except Exception:
        return ""


def build_qml(args, win_cfg=None) -> str:
    base = args.url.split("#", 1)[0]
    # In LAN mode the panel requires a token on the very first (static) request,
    # so carry it on the URL. No token -> URL is byte-identical to before.
    _token = _web_auth_token()
    if _token:
        base += ("&" if "?" in base else "?") + "token=" + quote(_token, safe="")
    open_at_start = {p.strip() for p in (args.open_popouts or "").split(",") if p.strip()}

    def page_url(query, fragment):
        sep = "&" if "?" in base else "?"
        return base + sep + query + "#" + fragment

    wc = win_cfg or {}
    # UI scale: the host is the ONE multiplication owner. Every OS-window size
    # (the initial main window and each POPOUT_GEOMETRY) is the content CSS px
    # size scaled by factor; zoomFactor scales the page uniformly to match.
    try:
        _scale = int(wc.get("scale", 100))
    except (TypeError, ValueError):
        _scale = 100
    _factor = _scale / 100.0
    _zoom = repr(_factor)
    # `ontop`: the config value wins unless the operator passed --no-ontop.
    _ontop = (not args.no_ontop) and bool(wc.get("ontop", True))
    # `remember`: restore the last user-resized geometry; otherwise the fixed
    # wing-closed content size is the launch size.
    _mw, _mh = args.width, args.height
    geo = wc.get("geometry")
    if wc.get("remember") and isinstance(geo, dict):
        try:
            _mw = int(geo.get("w") or _mw)
            _mh = int(geo.get("h") or _mh)
        except Exception:
            pass
    # `start_minimized`: launch hidden (the tray icon shows it).
    _main_visible = "false" if wc.get("start_minimized") else "true"

    def geom(name):
        w, h, dx, dy = POPOUT_GEOMETRY[name]
        return (round(w * _factor), round(h * _factor), dx, dy)

    cw, ch, cdx, cdy = geom("clip")
    mw, mh, mdx, mdy = geom("mic")
    sw, sh, sdx, sdy = geom("sb")
    # Main URL: always standalone. When `remember` is on, also pass the saved
    # wing-closed geometry so the page seeds its base size without any /api read
    # at rest (the pixel harness serves static files only).
    _main_url = base + ("&standalone=1" if "?" in base else "?standalone=1")
    if wc.get("remember"):
        _main_url += "&remember=1"
        if isinstance(geo, dict):
            if geo.get("w"):
                _main_url += "&rw=%d" % int(geo.get("w"))
            if geo.get("h"):
                _main_url += "&rh=%d" % int(geo.get("h"))
    qml = (QML_TEMPLATE
           .replace("__MAIN_W__", str(round(_mw * _factor)))
           .replace("__MAIN_H__", str(round(_mh * _factor)))
           .replace("__MAIN_VISIBLE__", _main_visible)
           .replace("__ZOOM__", _zoom)
           .replace("__ONTOP_FLAG__", "" if not _ontop else " | Qt.WindowStaysOnTopHint")
           .replace("__TELEMETRY__", "true" if args.telemetry else "false")
           .replace("__PROBE__", json.dumps(PROBE))
           .replace("__MAIN_URL__", _main_url)
           .replace("__CLIP_URL__", page_url("popout=1", "clip"))
           .replace("__MIC_URL__", page_url("popout=1", "mic"))
           .replace("__SB_URL__", page_url("popout=1", "sb"))
           .replace("__CLIP_VISIBLE__", "true" if "clip" in open_at_start else "false")
           .replace("__MIC_VISIBLE__", "true" if "mic" in open_at_start else "false")
           .replace("__SB_VISIBLE__", "true" if "sb" in open_at_start else "false")
           .replace("__CLIP_W__", str(cw)).replace("__CLIP_H__", str(ch))
           .replace("__CLIP_DX__", str(cdx)).replace("__CLIP_DY__", str(cdy))
           .replace("__MIC_W__", str(mw)).replace("__MIC_H__", str(mh))
           .replace("__MIC_DX__", str(mdx)).replace("__MIC_DY__", str(mdy))
           .replace("__SB_W__", str(sw)).replace("__SB_H__", str(sh))
           .replace("__SB_DX__", str(sdx)).replace("__SB_DY__", str(sdy)))
    return qml


# ─── control channel (loopback HTTP, drained on the Qt thread) ────────────────

class HostState:
    """Thread-safe command queue + last telemetry snapshot."""

    def __init__(self) -> None:
        self.q: "queue.Queue[tuple[str, dict]]" = queue.Queue()
        self._lock = threading.Lock()
        self._snapshot: dict = {"ready": False}
        self.t0 = time.time()
        # Set by run() once the tray/window exist: a callable that raises and
        # shows the main window. Lets the control API (/show) and the tray
        # menu share one implementation.
        self.on_show = None
        # Set by run() once the controller exists: a callable that runs the
        # native open-file dialog ON THE QT THREAD. The control API worker
        # never calls Qt directly; it posts 'open_file' with a request record
        # and blocks on that record's bounded Event.
        self.on_open_file = None

    def command(self, kind: str, **kw) -> None:
        self.q.put((kind, kw))

    def drain(self) -> list:
        out = []
        while True:
            try:
                out.append(self.q.get_nowait())
            except queue.Empty:
                break
        return out

    def set_snapshot(self, snap: dict) -> None:
        with self._lock:
            self._snapshot = snap

    def get_snapshot(self) -> dict:
        with self._lock:
            return dict(self._snapshot)


def start_control_server(state: HostState, port: int):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # keep stdout clean; we log ourselves
            return

        def _send(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            qs = parse_qs(parsed.query)
            if path == "/status":
                self._send(state.get_snapshot())
            elif path == "/popout/open":
                route = (qs.get("route") or [""])[0]
                if route not in POPOUT_GEOMETRY:
                    self._send({"ok": False, "error": "route must be clip|mic|sb"}, 400)
                    return
                state.command("open", route=route)
                self._send({"ok": True, "route": route})
            elif path == "/popout/close":
                route = (qs.get("route") or [""])[0]
                if route not in POPOUT_GEOMETRY:
                    self._send({"ok": False, "error": "route must be clip|mic|sb"}, 400)
                    return
                state.command("close", route=route)
                self._send({"ok": True, "route": route})
            elif path == "/wing":
                on = (qs.get("open") or ["1"])[0].lower() not in ("0", "false", "no")
                state.command("wing", on=on)
                self._send({"ok": True, "open": on})
            elif path == "/window":
                kw = {}
                for k in ("ontop", "remember", "start_minimized"):
                    if k in qs:
                        kw[k] = (qs.get(k) or ["1"])[0].lower() not in ("0", "false", "no")
                if "scale" in qs:
                    kw["scale"] = (qs.get("scale") or ["100"])[0]
                state.command("window", **kw)
                self._send({"ok": True, "window": kw})
            elif path == "/show":
                state.command("show")
                self._send({"ok": True})
            elif path == "/open-file":
                # Native QFileDialog on the Qt thread (Spec §10A). Build a
                # request record, post it, and block the HTTP worker ONLY on
                # the bounded Event — never on Qt. The Qt thread fills in the
                # result and sets the event when the dialog closes.
                import uuid
                rec = {"event": threading.Event(), "result": {}, "req_id": uuid.uuid4().hex}
                state.command("open_file", req=rec)
                if not rec["event"].wait(DIALOG_TIMEOUT):
                    self._send({"ok": False, "available": True, "error": "timeout"})
                    return
                self._send(rec["result"] or {"ok": False, "available": True,
                                             "error": "no result"})
            elif path == "/quit":
                state.command("quit")
                self._send({"ok": True})
            else:
                self._send({"ok": False, "error": "unknown endpoint"}, 404)

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, name="pf-host-control", daemon=True).start()
    return srv


# ─── JS <-> host bridge (QWebChannel) ────────────────────────────────────────
# Qt edge bits for QWindow.startSystemResize.
EDGE_TOP, EDGE_LEFT, EDGE_RIGHT, EDGE_BOTTOM = 1, 2, 4, 8


def make_bridge_class():
    """Build the HostBridge QObject class (needs Qt imports done first)."""
    from PySide6.QtCore import QObject, QMetaObject, Q_ARG, Qt, Slot

    class HostBridge(QObject):
        """Bound to the main WebEngineView's QWebChannel as `bridge`.

        The page calls these for the frameless window's affordances, and for
        opening/closing the pop-out OS windows. Every method is tolerant: an
        absent window is a logged no-op, never a raise.
        """

        def __init__(self, window, app, state=None, scale=1.0):
            super().__init__()
            self._win = window
            self._app = app
            self._state = state          # HostState: enqueue open/close commands
            self._scale = scale          # current UI scale factor (host owns it)
            self.calls = []

        def set_scale(self, factor):
            """Update the factor HostBridge.resize multiplies page CSS px by."""
            try:
                self._scale = float(factor)
            except (TypeError, ValueError):
                pass

        def _note(self, name, *a):
            self.calls.append((name,) + tuple(a))
            log(f"bridge.{name}{' ' + str(a) if a else ''}")

        @Slot(int, int)
        def resize(self, w, h):
            """The page reports CSS px; the host multiplies by the CURRENT scale
            (the ONE multiplication owner) before sizing the OS window."""
            self._note("resize", int(w), int(h))
            if self._win is not None:
                s = getattr(self, "_scale", 1.0) or 1.0
                self._win.setProperty("width", int(round(int(w) * s)))
                self._win.setProperty("height", int(round(int(h) * s)))

        @Slot(int, int)
        def resizeAnimated(self, w, h):
            """Kept as a COMPATIBLE ALIAS for the instant resize.

            This slot used to animate the window width. Measurement showed that
            is inherently stuttery on Wayland (~10 chunky commits across a 300ms
            sweep, because each size change needs a compositor configure/ack),
            so the window now takes ONE instant commit and the wing's own CSS
            transition supplies the motion. The slot stays so an older cached
            page calling it still works — it simply behaves like `resize`.
            """
            self._note("resizeAnimated->resize", int(w), int(h))
            if self._win is not None:
                s = getattr(self, "_scale", 1.0) or 1.0
                self._win.setProperty("width", int(round(int(w) * s)))
                self._win.setProperty("height", int(round(int(h) * s)))

        @Slot()
        def move(self):
            self._note("move")
            try:
                QMetaObject.invokeMethod(self._win, "startSystemMove", Qt.DirectConnection)
            except Exception as exc:
                log(f"WARN: startSystemMove failed: {exc}")

        @Slot(int)
        def resizeBegin(self, edges):
            self._note("resizeBegin", int(edges))
            try:
                QMetaObject.invokeMethod(self._win, "startSystemResize", Qt.DirectConnection,
                                         Q_ARG(int, int(edges)))
            except Exception as exc:
                log(f"WARN: startSystemResize failed: {exc}")

        @Slot()
        def hide(self):
            self._note("hide")
            if self._win is not None:
                self._win.setProperty("visible", False)

        @Slot()
        def quit(self):
            self._note("quit")
            if self._app is not None:
                self._app.quit()

        # ── pop-out OS windows ──────────────────────────────────────────────
        # The page asks the host to raise the real Clip/Mic/Soundboard window.
        # Chromium cannot create a second top-level OS window, so this MUST go through
        # the host (the same commands the :8790 control API enqueues). Without
        # these the in-page editors only ever showed themselves inline.
        @Slot(str)
        def openPopout(self, route):
            r = str(route or "").strip().lower()
            self._note("openPopout", r)
            if r not in POPOUT_GEOMETRY:
                log(f"WARN: openPopout unknown route {route!r}")
                return
            if self._state is not None:
                self._state.command("open", route=r)

        @Slot(str)
        def closePopout(self, route):
            r = str(route or "").strip().lower()
            self._note("closePopout", r)
            if r not in POPOUT_GEOMETRY:
                log(f"WARN: closePopout unknown route {route!r}")
                return
            if self._state is not None:
                self._state.command("close", route=r)

    return HostBridge


def make_popout_bridge_class():
    """Build the PopoutBridge QObject class (a pop-out window's own channel).

    Each pop-out WebEngineView gets its own QWebChannel (`clipChannel` /
    `micChannel` / `sbChannel`). The page there holds ONLY its editor, so the one thing it
    needs is to shut its own OS window when the editor's ✕ is used — otherwise
    the ✕ hides the editor and leaves a blank window on screen.
    """
    from PySide6.QtCore import QObject, QMetaObject, Slot, Qt

    class PopoutBridge(QObject):
        def __init__(self, window, name):
            super().__init__()
            self._win = window
            self._name = name
            self.calls = []

        @Slot()
        def close(self):
            self.calls.append(("close",))
            log(f"bridge.close pop-out '{self._name}'")
            if self._win is not None:
                self._win.setProperty("visible", False)

        @Slot()
        def move(self):
            """The pop-out is frameless, so its header drag must ask the
            compositor to move the OS window (same as mainWin's titlebar)."""
            self.calls.append(("move",))
            log(f"bridge.move pop-out '{self._name}'")
            try:
                QMetaObject.invokeMethod(self._win, "startSystemMove", Qt.DirectConnection)
            except Exception as exc:
                log(f"WARN: pop-out startSystemMove failed: {exc}")

    return PopoutBridge


def make_tray_class():
    from PySide6.QtWidgets import QSystemTrayIcon
    return QSystemTrayIcon


# ─── Qt side ──────────────────────────────────────────────────────────────────

def parse_title(title) -> dict:
    if not title or not isinstance(title, str) or not title.startswith("PFHOST|"):
        return {}
    d = dict(kv.split("=", 1) for kv in title.split("|")[1:] if "=" in kv)
    d["_raw"] = title
    return d


def _as_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def run(args, on_app_ready=None) -> int:
    """Run the desktop host.

    `on_app_ready` is invoked once, immediately after the QApplication exists
    (i.e. when an event dispatcher is live and Qt timers can actually arm). The
    launch path creates the backend bridge BEFORE this call, so the bridge hands
    us its `start_timers` here; a QTimer started before a QApplication exists
    never fires (verified in isolation).
    """
    prepare_env(args.mode)

    base = args.url.split("#", 1)[0]
    win_cfg = _window_cfg()
    qml = build_qml(args, win_cfg)

    tmpdir = tempfile.mkdtemp(prefix="pf-host-")
    qml_path = os.path.join(tmpdir, "host.qml")
    with open(qml_path, "w", encoding="utf-8") as fh:
        fh.write(qml)

    state = HostState()
    srv = None
    if args.control_port:
        srv = start_control_server(state, args.control_port)
        log(f"control API on http://127.0.0.1:{args.control_port}")

    # Import Qt only after the environment is finalised.
    from PySide6.QtCore import QObject, QTimer, QUrl, QMetaObject, Q_ARG, Qt as QtNS
    from PySide6.QtGui import QGuiApplication, QIcon, QPixmap, QColor, QAction
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon, QMenu
    from PySide6.QtWebEngineQuick import QtWebEngineQuick
    from PySide6.QtQml import QQmlApplicationEngine

    QtWebEngineQuick.initialize()
    # QApplication (a QGuiApplication subclass): QMenu/QSystemTrayIcon need the
    # widgets app — a bare QGuiApplication ABORTS on QMenu construction.
    app = QApplication([sys.argv[0]])
    app.setApplicationName("pulseforge")
    app.setApplicationDisplayName("PulseForge")
    # Real app/window icon (taskbar, alt-tab). Without this Qt shows a generic
    # placeholder for the window; the tray below used to draw a flat colour
    # instead of the logo.
    try:
        app.setWindowIcon(QIcon(icon_path()))
    except Exception as exc:
        log(f"WARN: setWindowIcon failed: {exc}")
    # A DEDICATED Wayland app_id (instead of the inherited "python3", which the
    # compositor's Remember-Window-Positions script keys on and shares with every
    # other python app). A distinct identity lets KWin target this window alone,
    # so a stale size saved while a wing was open can never be replayed onto the
    # next launch. See the rememberwindowpositions exemption in kwinrulesrc.
    try:
        app.setDesktopFileName("pulseforge")
    except Exception:
        pass
    # Closing the window only hides it (minimize-to-tray): do not quit on close.
    app.setQuitOnLastWindowClosed(False)

    # A QApplication now exists, so Qt timers can arm. Hand control back to the
    # caller (the bridge arms its six timers here).
    if on_app_ready is not None:
        try:
            on_app_ready()
        except Exception as exc:
            log(f"WARN: on_app_ready failed: {exc}")

    engine = QQmlApplicationEngine()
    engine.load(QUrl.fromLocalFile(qml_path))
    roots = engine.rootObjects()
    if not roots:
        log(f"FATAL: QML failed to instantiate ({qml_path})")
        return 3
    root = roots[0]

    windows = []
    for name, view_name in (("main", "mainView"), ("clip", "clipView"),
                            ("mic", "micView"), ("sb", "sbView")):
        win = root if name == "main" else root.findChild(QObject, name + "Win")
        view = root.findChild(QObject, view_name)
        if win is None or view is None:
            log(f"WARN: window/view for '{name}' not found")
            continue
        windows.append((name, win, view))

    def _register_bridge(chan_name, obj_name, obj):
        chan = root.findChild(QObject, chan_name)
        if chan is None:
            log(f"WARN: {chan_name} not found; <{obj_name}> will be inert")
            return
        ok = QMetaObject.invokeMethod(chan, "registerObject", QtNS.DirectConnection,
                                      Q_ARG(str, obj_name), Q_ARG(QObject, obj))
        log(f"webchannel {obj_name} on {chan_name} registered={bool(ok)}")

    # ── JS<->host bridge on the MAIN window's QWebChannel ──
    HostBridge = make_bridge_class()
    _start_scale = int(win_cfg.get("scale", 100)) / 100.0
    bridge = HostBridge(root, app, state, scale=_start_scale)
    _register_bridge("mainChannel", "bridge", bridge)

    # ── one bridge per pop-out, so its own ✕ closes its OS window ──
    # CRITICAL: QWebChannel does NOT take ownership of the registered QObject.
    # Registering a temporary (e.g. a bare `PopoutBridge(...)` call) lets Python
    # garbage-collect it the moment it goes out of scope; the next client
    # handshake then walks a freed QMetaObject and SEGFAULTS the whole host
    # (crash was in QMetaObjectPublisher::classInfoForObject). Keep a strong
    # reference for the process lifetime — exactly why the main `bridge` above
    # is bound to a local rather than passed inline.
    PopoutBridge = make_popout_bridge_class()
    popout_bridges = []
    for _pname in ("clip", "mic", "sb"):
        _win = None
        for _n, _w, _v in windows:
            if _n == _pname:
                _win = _w
                break
        if _win is None:
            continue
        _pb = PopoutBridge(_win, _pname)
        popout_bridges.append(_pb)          # keep alive
        _register_bridge(_pname + "Channel", "bridge", _pb)

    # ── system tray: the home for Minimize/Restore and Quit ──
    tray = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        # The tray icon used to be a flat #9CD4F7 square (owner: the tray showed
        # "a blue square instead of the logo"). Use the real PulseForge logo.
        tray_icon = QIcon(icon_path())
        if tray_icon.isNull():
            pm = QPixmap(16, 16); pm.fill(QColor("#9CD4F7"))
            tray_icon = QIcon(pm)
        tray = QSystemTrayIcon(tray_icon, app)
        tray.setToolTip("PulseForge")
        menu = QMenu()
        act_show = menu.addAction("Show PulseForge")
        act_show.triggered.connect(lambda: _show_main(controller))
        state.on_show = lambda: _show_main(controller)
        state.on_open_file = lambda req=None: controller.show_open_file(req)
        menu.addSeparator()
        act_quit = menu.addAction("Quit PulseForge")
        act_quit.triggered.connect(app.quit)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: _show_main(controller)
            if reason == QSystemTrayIcon.Trigger else None)
        tray.show()
        log("system tray icon up")
    else:
        log("WARN: no system tray available; close/minimize will just hide")

    # NOTE (Wayland): a client cannot position its own window — xdg-shell has no
    # move/place request, so setting Window.x/y here is ignored and KWin places
    # the window itself (observed: primary screen top-left). Log the layout for
    # diagnostics only; do not try to "centre" (it cannot work on this backend).
    for _s in app.screens():
        _g = _s.geometry()
        log(f"screen {_s.name()} {_g.width()}x{_g.height()} @ {_g.x()},{_g.y()}"
            + (" [primary]" if _s is app.primaryScreen() else ""))

    controller = _Controller(root, windows, state, args, base, QTimer, QGuiApplication,
                             bridge=bridge, scale=int(win_cfg.get("scale", 100)))
    controller.start()

    log(f"host up: url={base} mode={args.mode} frameless=True main_ontop=False "
        f"telemetry={args.telemetry} popouts_open={args.open_popouts or '-'}")

    if args.seconds:
        QTimer.singleShot(int(args.seconds * 1000), app.quit)

    try:
        app.exec()
    finally:
        controller.stop()
        if srv is not None:
            srv.shutdown()
        log("host stopped")
    return 0


class _Controller:
    """Drives QML from Python via properties only (no callable bridging)."""

    def __init__(self, root, windows, state, args, base, QTimer, QGuiApplication,
                 bridge=None, scale=100):
        self.root = root
        self.windows = windows
        self.state = state
        self.args = args
        self.base = base
        self._QGuiApplication = QGuiApplication
        self._QTimer = QTimer
        self._bridge = bridge          # HostBridge (own the scale factor for resize)
        try:
            self._factor = int(scale) / 100.0
        except (TypeError, ValueError):
            self._factor = 1.0
        self._view_scale = int(scale)  # last applied zoom (avoid QML re-binds)
        self.t0 = time.time()
        self.fps_samples = {name: [] for name, _, _ in windows}
        self.last_error = None
        # Remember-geometry: seeded from config; a live toggle updates it. When
        # True, _publish() writes the main window's wing-closed size to config.
        try:
            from .backend import config as _cfg
            _w = (_cfg.load_config().get("window") or {})
            self._remember_geom = bool(_w.get("remember", False))
        except Exception:
            self._remember_geom = False
        self._last_saved_geo = None
        # Re-entrancy guard: QFileDialog runs its own nested event loop, so the
        # 150 ms _cmd_timer keeps firing _drain while the dialog is open. Set
        # this so _drain returns immediately instead of re-entering the dialog.
        self._dialog_open = False
        self._cmd_timer = self._QTimer(self.root)
        self._cmd_timer.setInterval(150)
        self._cmd_timer.timeout.connect(self._drain)
        self._snap_timer = self._QTimer(self.root)
        self._snap_timer.setInterval(500)
        self._snap_timer.timeout.connect(self._publish)

    def start(self):
        self._cmd_timer.start()
        self._snap_timer.start()
        self._publish()

    def stop(self):
        self._cmd_timer.stop()
        self._snap_timer.stop()

    # ── commands ──
    def _drain(self):
        if self._dialog_open:
            # A modal open-file dialog is running its own nested loop; do not
            # re-enter (the timer keeps firing during that nested loop).
            return
        for kind, kw in self.state.drain():
            try:
                if kind == "show":
                    fn = self.state.on_show
                    if callable(fn):
                        fn()
                elif kind == "open_file":
                    fn = self.state.on_open_file
                    if callable(fn):
                        fn(kw.get("req"))
                elif kind == "open":
                    self._open(kw.get("route"))
                elif kind == "close":
                    self._close(kw.get("route"))
                elif kind == "wing":
                    self._set_wing(bool(kw.get("on", True)))
                elif kind == "window":
                    self._set_window(kw)
                    if "scale" in kw:
                        self._set_scale(kw.get("scale"))
                elif kind == "quit":
                    log("quit requested via control API")
                    self._QGuiApplication.instance().quit()
            except Exception as exc:  # never let a bad command kill the host
                self.last_error = f"{kind}: {exc}"
                log(f"WARN: control command {kind} failed: {exc}")

    def show_open_file(self, req=None):
        """Run the native open-file dialog on the Qt thread (Spec §10A).

        Called from ``_drain`` with the request record the control-API worker
        posted. Raises the main window first (a tray-hidden host must show the
        dialog), runs ``QFileDialog.getOpenFileName`` with parent ``None`` (as
        ``main.py`` does) in its own nested loop, then records the outcome in
        ``req['result']`` and sets ``req['event']`` so the worker unblocks.
        Guarded by ``_dialog_open`` so the 150 ms ``_cmd_timer`` cannot re-enter.
        Never raises out: the event is always set.
        """
        available = True
        try:
            from PySide6.QtWidgets import QFileDialog
        except Exception as exc:
            log(f"WARN: open_file: QFileDialog unavailable: {exc}")
            if req is not None:
                req["result"] = {"ok": False, "available": False,
                                 "error": "host unavailable"}
            return
        exts = supported_file_exts()
        pattern = " ".join("*" + e for e in exts)
        filt = f"Audio Files ({pattern})" if pattern else "Audio Files (*)"
        self._dialog_open = True
        try:
            _show_main(self)          # tray-hidden host must show the dialog
            log("open_file: invoking QFileDialog.getOpenFileName")
            path, _sel = QFileDialog.getOpenFileName(
                None, "Open Audio File", "", filt)
        except Exception as exc:
            log(f"WARN: open_file dialog failed: {exc}")
            path = ""
            _sel = ""
        finally:
            self._dialog_open = False
        cancelled = not path
        log(f"open_file: dialog closed cancelled={cancelled} path={path or '-'}")
        if req is not None:
            req["result"] = {"ok": True, "available": available,
                             "path": path or "", "cancelled": cancelled}
        try:
            if req is not None:
                req["event"].set()
        except Exception:
            pass
    def _find(self, name):
        for n, win, view in self.windows:
            if n == name:
                return win, view
        return None, None

    def _set_window(self, kw):
        """Apply a live window-setting change (Settings > Window).

        `ontop` rewrites the main window's WindowStaysOnTopHint flag; `remember`
        toggles whether the host PERSISTS the geometry it reports; `start_minimized`
        is a launch-time behavior and only takes effect on the next start (it is
        recorded in config by the web route). Best-effort: an absent window is a
        logged no-op, never a raise."""
        win, _view = self._find("main")
        if win is None:
            return
        try:
            from PySide6.QtCore import Qt
            if "ontop" in kw:
                on = bool(kw.get("ontop"))
                flags = win.flags()
                if on:
                    flags = flags | Qt.WindowStaysOnTopHint
                else:
                    flags = flags & ~Qt.WindowStaysOnTopHint
                win.setFlags(flags)
                win.setProperty("visible", True)
                log(f"window ontop -> {on}")
            if "remember" in kw:
                self._remember_geom = bool(kw.get("remember"))
                log(f"window remember -> {self._remember_geom}")
        except Exception as exc:
            log(f"WARN: window apply failed: {exc}")

    def _set_scale(self, scale):
        """Apply a live UI-scale change (Settings > Window).

        Coerces to the nearest allowed percent, then (a) sets `zoomFactor` on
        ALL FOUR WebEngineViews and (b) resizes each OS window by the new
        factor relative to its DESIGN content size (the base content px, not
        the current scaled size), so repeated changes never compound. The
        HostBridge's resize multiplier is updated too. The page is never told
        the scale: the host is the ONE multiplication owner."""
        try:
            pct = self._coerce_scale(scale)
        except Exception:
            pct = 100
        factor = pct / 100.0
        # Page: uniform zoom on every view.
        if pct != self._view_scale:
            for _n, _win, view in self.windows:
                try:
                    view.setProperty("zoomFactor", factor)
                except Exception as exc:
                    log(f"WARN: zoomFactor set failed for {_n}: {exc}")
            self._view_scale = pct
        # Bridge: page CSS px * factor.
        if self._bridge is not None:
            try:
                self._bridge.set_scale(factor)
            except Exception:
                pass
        # OS windows. The MAIN window is CONTENT-DRIVEN: at scale 100 it is
        # wider than the wing-closed design size whenever the wing is open, and
        # only the PAGE knows that (its `contentSize()` reads the live DOM). So
        # the host must NOT force the design size onto it — doing that snapped
        # the window back to the wing-closed size and cut the wing off (the
        # reported bug). Instead ask the page to re-assert its content size; the
        # bridge (already set to the new factor above) multiplies it, so the
        # result is `content_css_px * factor` with the wing included. The
        # hosted page is a first-class part of the sizing contract, not a
        # second owner — it never reads/applies the scale itself.
        _, main_view = self._find("main")
        page_resized = False
        if main_view is not None:
            from PySide6.QtCore import QMetaObject, Q_ARG, Qt
            js = ("(function(){try{var w=window.PF&&PF.shell&&PF.shell.window;"
                  "if(!w||typeof w.requestResize!=='function'){return 'no-win';}"
                  "w.requestResize(true);return 'ok';}catch(e){return 'ERR:'+e.message;}})()")
            try:
                QMetaObject.invokeMethod(main_view, "runJavaScript", Qt.DirectConnection,
                                         Q_ARG(str, js))
                page_resized = True
            except Exception as exc:
                log(f"WARN: main resize via page failed: {exc}")
        # Pop-outs have NO wing (they are not `standalone`), so their size is the
        # DESIGN size * factor. The main window falls back to the same math only
        # if the page could not be asked (e.g. before it finished loading).
        base_geo = {"main": (self.args.width, self.args.height)}
        for name, (w0, h0, _dx, _dy) in POPOUT_GEOMETRY.items():
            base_geo[name] = (w0, h0)
        for name, win, _view in self.windows:
            if win is None:
                continue
            if name == "main" and page_resized:
                continue
            w0, h0 = base_geo.get(name, (None, None))
            if w0 is None:
                continue
            try:
                win.setProperty("width", int(round(w0 * factor)))
                win.setProperty("height", int(round(h0 * factor)))
            except Exception as exc:
                log(f"WARN: resize for {name} failed: {exc}")
        self._factor = factor
        log(f"window scale -> {pct}% (factor {factor})")

    @staticmethod
    def _coerce_scale(v):
        """Coerce to the nearest allowed scale percent (same set as the route)."""
        allowed = (100, 125, 150, 175, 200)
        try:
            n = float(v)
        except (TypeError, ValueError):
            return 100
        return min(allowed, key=lambda a: (abs(a - n), a))

    def _set_wing(self, on):
        """Open/close the wing pane in the live page (drives the window resize)."""
        _, view = self._find("main")
        if view is None:
            self.last_error = "no main view for wing"
            return
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt
        js = ("(function(){var P=window.PF||{};var r=P.shell&&P.shell.rail;"
              "if(!r){return 'no-rail';}"
              "if(%s){r.open('sb');return 'open';}"
              "if(r.isOpen&&r.isOpen()){r.toggle((r.current&&r.current())||'sb');}"
              "return 'close';})()" % ("true" if on else "false"))
        try:
            QMetaObject.invokeMethod(view, "runJavaScript", Qt.DirectConnection, Q_ARG(str, js))
            log(f"wing {'open' if on else 'close'} requested")
        except Exception as exc:
            self.last_error = f"wing js: {exc}"
            log(f"WARN: wing js failed: {exc}")

    # The Soundboard and Clip Editor share ONE OS window with a tab strip
    # (owner 2026-10-18). Both control routes raise the SAME window; the route
    # only selects which tab is shown. "mic" keeps its own window (a different
    # featureset, unaffected by this rework).
    _TABBED = ("clip", "sb")

    def _set_tab(self, view, tab):
        """Select the Soundboard/Clip tab in the live merged window, no reload."""
        from PySide6.QtCore import QMetaObject, Q_ARG, Qt
        js = ("(function(){try{"
              "var h=document.documentElement;"
              "h.setAttribute('data-pfview','%s');"
              "if(location.hash!=='#%s'){location.hash='%s';}"
              "var t=document.querySelectorAll('.pftab[data-tab]');"
              "for(var i=0;i<t.length;i++){var on=t[i].getAttribute('data-tab')==='%s';"
              "t[i].classList.toggle('on',on);t[i].setAttribute('aria-selected',on?'true':'false');}"
              "var C=window.PF&&PF.editors&&PF.editors.clip;"
              "var S=window.PF&&PF.soundboardPopout;"
              "if('%s'==='clip'){if(C&&C.open)C.open();else if(C&&C.show)C.show();}else{if(S&&S.mount)S.mount();}"
              "return 'ok';}catch(e){return 'ERR:'+e.message;}})()"
              % (tab, tab, tab, tab, tab))
        try:
            QMetaObject.invokeMethod(view, "runJavaScript", Qt.DirectConnection, Q_ARG(str, js))
            log(f"tab '{tab}' selected in the merged window")
        except Exception as exc:
            self.last_error = f"tab js: {exc}"
            log(f"WARN: tab js failed: {exc}")

    def _open(self, route):
        target = "sb" if route in self._TABBED else route
        win, view = self._find(target)
        if win is None:
            self.last_error = f"no window for route {route!r}"
            return
        already = False
        try:
            already = bool(win.property("visible")) and bool(win.property("loaded"))
        except Exception:
            already = False
        if already:
            # One window: switch the tab instead of reloading it.
            self._set_tab(view, "clip" if route == "clip" else "sb")
        else:
            # First open (or after a reload): load on the requested tab.
            load_tab = ("clip" if route == "clip" else "sb") if route in self._TABBED else route
            view.setProperty("url", self.base + "?popout=1#" + load_tab)
            win.setProperty("visible", True)
        log(f"pop-out '{route}' opened")

    def _close(self, route):
        target = "sb" if route in self._TABBED else route
        win, _ = self._find(target)
        if win is None:
            return
        win.setProperty("visible", False)
        log(f"pop-out '{route}' closed")

    # ── telemetry ──
    def _publish(self):
        snap = {
            "ready": True,
            "elapsed_s": round(time.time() - self.t0, 1),
            "base_url": self.base,
            "control_port": self.args.control_port,
            "ontop_requested": not self.args.no_ontop,
            "telemetry": bool(self.args.telemetry),
            "last_error": self.last_error,
            "windows": {},
            "os_top_level_windows": [],
        }
        for name, win, view in self.windows:
            st = parse_title(view.property("title"))
            fps = _as_float(st.get("fps"))
            if fps is not None and fps > 0:
                self.fps_samples[name].append(fps)
                del self.fps_samples[name][:-30]
            samples = self.fps_samples[name]
            try:
                _geo = {
                    "x": int(win.property("x")), "y": int(win.property("y")),
                    "w": int(win.property("width")), "h": int(win.property("height")),
                    "frameless": bool(int(win.flags()) & FRAMELESS_FLAG),
                }
            except Exception:
                _geo = {}
            snap["windows"][name] = {
                "ontop": bool(int(win.flags()) & ONTOP_FLAG),
                "visible": bool(win.property("visible")),
                "geometry": _geo,
                "loaded": bool(win.property("loaded")),
                "load_error": win.property("loadError") or None,
                "title_state": st.get("_raw"),
                "fps": fps,
                "hash": st.get("hash"),
                "dom_app": st.get("app"),
                "dom_kids": st.get("kids"),
                "dom_main_w": st.get("mw"),
                "dom_wing": st.get("wing"),
                "dom_pop": st.get("pop"),
                "ready_state": st.get("rs"),
                "fps_samples": samples[-10:],
                "fps_median": (sorted(samples)[len(samples) // 2] if samples else None),
            }
        try:
            for w in self._QGuiApplication.topLevelWindows():
                snap["os_top_level_windows"].append({
                    "title": w.title(),
                    "ontop": bool(int(w.flags()) & ONTOP_FLAG),
                    "visible": bool(w.isVisible()),
                })
        except Exception as exc:
            snap["os_top_level_windows_error"] = str(exc)
        snap["os_top_level_count"] = len(snap["os_top_level_windows"])
        try:
            self._maybe_save_geometry()
        except Exception:
            pass
        self.state.set_snapshot(snap)

    def _maybe_save_geometry(self):
        """When Settings > Window 'remember' is on, persist the main window's
        geometry (debounced: only when it changes)."""
        if not getattr(self, "_remember_geom", False):
            return
        win, _ = self._find("main")
        if win is None:
            return
        try:
            geo = {"x": int(win.property("x")), "y": int(win.property("y")),
                   "w": int(win.property("width")), "h": int(win.property("height"))}
        except Exception:
            return
        if geo == self._last_saved_geo:
            return
        self._last_saved_geo = geo
        try:
            from .backend import config as _cfg
        except Exception:
            return

        def _mutate(cfg):
            w = cfg.get("window")
            if not isinstance(w, dict) or not w.get("remember"):
                return False
            w["geometry"] = geo
            return True

        try:
            # update_config holds the config lock across load -> mutate -> save,
            # so this geometry write cannot clobber a concurrent accent/volume/
            # window-setting write performed by an HTTP handler thread.
            _cfg.update_config(_mutate)
        except Exception:
            pass


# ─── CLI ──────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pulseforge.ui_host", description=__doc__.split("\n")[0])
    p.add_argument("--url", default=DEFAULT_URL, help=f"UI URL (default {DEFAULT_URL})")
    p.add_argument("--mode", choices=("gpu", "nogpu"), default="gpu")
    p.add_argument("--control-port", type=int, default=DEFAULT_CONTROL_PORT,
                   help="loopback control API port (0 disables)")
    p.add_argument("--no-ontop", action="store_true", help="do not set WindowStaysOnTopHint")
    p.add_argument("--seconds", type=float, default=0.0, help="auto-exit after N seconds (0 = run)")
    p.add_argument("--open-popouts", default="", help="comma list opened at start: clip,mic,sb")
    p.add_argument("--no-telemetry", dest="telemetry", action="store_false",
                   help="do not inject the document.title probe")
    p.add_argument("--width", type=int, default=DEFAULT_WIDTH)
    p.add_argument("--height", type=int, default=DEFAULT_HEIGHT)
    return p


def main(argv=None, on_app_ready=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return run(args, on_app_ready=on_app_ready)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
