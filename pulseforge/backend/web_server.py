"""PulseForge Web Server — HTTP + WebSocket control panel.

Runs in a daemon thread alongside the Qt UI. Serves static files,
HTTP API endpoints, and WebSocket real-time VU pushes.

No external dependencies — uses only stdlib (http.server, socket, struct,
hashlib, base64, json, threading, os, time).
"""
import json
import os
import struct
import socket
import threading
import time
import hashlib
import base64
import collections
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, urlsplit, parse_qs, quote, unquote

from . import config


class _EditConflict(Exception):
    """A stale-revision editor write (HTTP 409, EDITOR-CONTRACTS.md §1).

    Carries the CURRENT document snapshot so the client can rebase and retry
    instead of being told only that it lost the race.
    """

    def __init__(self, current_rev: int, applied: dict):
        super().__init__("stale revision")
        self.current_rev = int(current_rev)
        self.applied = applied or {}


class _MethodNotAllowed(Exception):
    """A known route reached with the wrong HTTP method (HTTP 405).

    Raised so a GET of a POST-only route is reported honestly instead of
    masquerading as the generic "Unknown endpoint" 500.
    """


class _BadRequest(Exception):
    """A client-supplied parameter failed validation (HTTP 400).

    Raised by the ``_int_param``/``_float_param`` helpers when a query value
    cannot be coerced. The handler answers 400 with a fixed, non-leaking
    message naming only the parameter — never the raw ``str(e)`` of a parse
    failure (PF-hardening-15, PF-bug-9).
    """

    def __init__(self, param: str):
        super().__init__("invalid parameter: %s" % param)
        self.param = str(param)


class _TabLimitRefused(Exception):
    """``POST /api/soundboard/tab/add`` reached the backend ``MAX_TABS`` cap.

    Raised so the route reports a structured refusal (HTTP 409) instead of the
    generic 500, while the success shape is unchanged (PF-hardening-6,
    PF-bug-15). The web/ QML panels already cap at 16 as an early hint, so no
    existing client sees this in normal use.
    """

    def __init__(self, max_tabs: int, tabs=None):
        super().__init__("tab limit reached (%d)" % max_tabs)
        self.max_tabs = int(max_tabs)
        self.tabs = tabs


class _HostTimeout(Exception):
    """The host file dialog timed out (``/api/host/open-file``, HTTP 504).

    Carries the host's exact payload (``{"ok": false, "available": true,
    "error": "timeout"}``) so the body is unchanged while the status now
    matches the frozen contract's documented 504 (PF-bug-13).
    """

    def __init__(self, payload):
        super().__init__("host dialog timed out")
        self.payload = payload or {"ok": False, "available": True, "error": "timeout"}


# ─── WebSocket protocol constants ─────────────────────────────────
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_OPCODE_TEXT = 0x1
WS_OPCODE_CLOSE = 0x8
WS_OPCODE_PING = 0x9
WS_OPCODE_PONG = 0xA
# Maximum inbound frame payload (PF-hardening-11). The panel's WebSocket is
# push-only — clients never legitimately send more than a tiny command — so a
# large declared length is a memory-exhaustion attempt: the frame would be
# buffered whole before decoding. 64 KiB is far above any real message.
WS_MAX_PAYLOAD = 64 * 1024


class WebSocketConnection:
    """Minimal WebSocket server-side connection (RFC 6455 text frames only)."""

    def __init__(self, request_socket):
        self._sock = request_socket
        self._closed = False
        self._timed_out = False
        self._send_lock = threading.Lock()

    def send_text(self, message: str):
        """Send a text frame to the client. Returns True on success."""
        if self._closed:
            return False
        try:
            data = message.encode("utf-8")
            frame = self._encode_frame(WS_OPCODE_TEXT, data)
            with self._send_lock:
                self._sock.sendall(frame)
            return True
        except (OSError, BrokenPipeError, ConnectionResetError):
            self._closed = True
            return False

    def recv_message(self, timeout: float = None) -> str | None:
        """Receive a single text message. Returns None on close/error.

        An idle read timeout is NOT a close: the clients are push-only (they never
        send), so a timeout must be retried rather than treated as EOF. When a
        timeout occurs ``self.timed_out`` is set so the caller can tell the two
        apart and keep the connection alive.
        """
        if self._closed:
            return None
        self._timed_out = False
        if timeout is not None:
            self._sock.settimeout(timeout)
        try:
            return self._recv_frame()
        except socket.timeout:
            self._timed_out = True
            return None
        except OSError:
            return None
        finally:
            self._sock.settimeout(None)

    @property
    def timed_out(self) -> bool:
        """True when the last recv_message() ended on an idle read timeout."""
        return self._timed_out

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            frame = self._encode_frame(WS_OPCODE_CLOSE, b"\x03\xe8")  # 1000 normal
            self._sock.sendall(frame)
        except OSError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass

    @property
    def is_closed(self) -> bool:
        return self._closed

    # ─── Frame encoding/decoding ───

    def _encode_frame(self, opcode: int, payload: bytes) -> bytes:
        """Encode a WebSocket frame (server→client, no mask)."""
        b0 = 0x80 | opcode  # FIN bit set
        length = len(payload)
        header = bytearray([b0])
        if length <= 125:
            header.append(length)
        elif length <= 0xFFFF:
            header.append(126)
            header.extend(struct.pack(">H", length))
        else:
            header.append(127)
            header.extend(struct.pack(">Q", length))
        return bytes(header) + payload

    def _recv_frame(self) -> str | None:
        """Read one frame from the socket. Handles text, ping, pong, close."""
        while True:
            b0 = self._recv_exact(1)
            if b0 is None:
                return None
            fin = b0[0] & 0x80
            opcode = b0[0] & 0x0F

            b1 = self._recv_exact(1)
            if b1 is None:
                return None
            masked = b1[0] & 0x80
            payload_len = b1[0] & 0x7F

            if payload_len == 126:
                ext = self._recv_exact(2)
                if ext is None:
                    return None
                payload_len = struct.unpack(">H", ext)[0]
            elif payload_len == 127:
                ext = self._recv_exact(8)
                if ext is None:
                    return None
                payload_len = struct.unpack(">Q", ext)[0]

            # PF-hardening-11: refuse an over-large declared frame BEFORE
            # buffering it. _recv_exact would accumulate the whole payload in
            # memory first, so the check has to happen here. Close the
            # connection — this client is not behaving like a push-only panel.
            if payload_len > WS_MAX_PAYLOAD:
                self._closed = True
                return None

            mask_key = b""
            if masked:
                mask_key = self._recv_exact(4)
                if mask_key is None:
                    return None

            payload = self._recv_exact(payload_len)
            if payload is None:
                return None

            if masked:
                payload = bytes(
                    payload[i] ^ mask_key[i % 4] for i in range(len(payload))
                )

            if opcode == WS_OPCODE_PING:
                pong = self._encode_frame(WS_OPCODE_PONG, payload)
                self._sock.sendall(pong)
                continue
            elif opcode == WS_OPCODE_PONG:
                continue
            elif opcode == WS_OPCODE_CLOSE:
                self._closed = True
                return None
            elif opcode == WS_OPCODE_TEXT:
                return payload.decode("utf-8")
            else:
                continue  # ignore unknown opcodes

    def _recv_exact(self, n: int) -> bytes | None:
        """Read exactly n bytes from the socket.

        A ``socket.timeout`` is PROPAGATED (it is an idle read, not EOF); any
        other OSError or a clean EOF returns None.
        """
        if n == 0:
            return b""
        buf = bytearray()
        while len(buf) < n:
            try:
                chunk = self._sock.recv(n - len(buf))
            except socket.timeout:
                raise
            except OSError:
                return None
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)


class WebServer:
    """HTTP + WebSocket server for PulseForge web control panel.

    Runs in a daemon thread. Serves static files from web/ and provides
    HTTP API endpoints that bridge to the PulseForgeBridge methods.
    """

    def __init__(self, bridge, port: int = 8765, host: str | None = None,
                 token: str | None = None, allowed_origins=None):
        self._bridge = bridge
        self._port = port

        # ─── Binding + auth (PF-hardening-1 / DECISIONS D-1) ───────────────
        # Loopback by default; LAN exposure is opt-in via `web.allow_lan`.
        # Explicit `host`/`token` arguments (tests, embedders) override config.
        # Auth is required whenever the effective bind is non-loopback OR LAN
        # mode is on, so the panel can never be exposed without a token.
        try:
            settings = config.resolve_web_settings()
        except Exception:
            settings = {"host": config.LOCALHOST_BIND_HOST, "allow_lan": False,
                        "token": "", "allowed_origins": []}
        self._host = host if host is not None else settings["host"]
        # Effective LAN exposure: config opt-in OR an explicit non-loopback
        # bind. Either way auth is required.
        self._allow_lan = bool(settings["allow_lan"]) or not self._is_loopback(self._host)
        self._auth_required = self._allow_lan
        resolved_token = token if token is not None else settings["token"]
        self._token = str(resolved_token or "")
        if self._auth_required and not self._token:
            # Generate + persist once so the token stays stable (and is printed
            # at start). One shared source of truth (config._GENERATED_WEB_TOKEN
            # on persistence failure) so ui_host's URL token always matches.
            try:
                self._token = config.ensure_web_token()
            except Exception:
                self._token = ""
            if not self._token:
                # Fail closed with a clear message rather than minting a second,
                # different token that ui_host would not share.
                print("  WebServer: WARNING: no LAN auth token available; "
                      "LAN requests will be rejected until web.token is set.")
        if allowed_origins is not None:
            self._allowed_origins = [
                str(o).strip() for o in allowed_origins if str(o).strip()
            ]
        else:
            self._allowed_origins = list(settings["allowed_origins"])

        self._running = False
        self._server: ThreadingHTTPServer | None = None
        self._ws_clients: set[WebSocketConnection] = set()
        self._ws_lock = threading.Lock()
        self._vu_thread: threading.Thread | None = None
        self._web_dir = Path(__file__).parent.parent / "web"
        # /api/status sink-count cache (sink enumeration is the ~11 ms class).
        self._sinks_cache: tuple = ()
        self._sinks_cache_at = 0.0
        # Soundboard playing-state push (SPEC §3.2): remember the last payload
        # sent so the VU loop pushes change-only (+ a slow safety re-send).
        self._last_sb_state = None
        self._sb_tick = 0

        # Full-state editor document (EDITOR-CONTRACTS.md §1): a monotonic rev
        # PER SUBJECT and a small LRU of op_id -> response for idempotent retry.
        self._edit_lock = threading.Lock()
        # Bounded LRU like _edit_ops (PF-hardening-5): subject ids come from the
        # client, so an unbounded dict would leak memory under a loop of fresh
        # ids. Least-recently-written subjects are evicted first.
        self._edit_revs = collections.OrderedDict()  # "kind:id" -> int
        self._edit_revs_max = 256
        self._edit_ops = collections.OrderedDict()
        self._edit_ops_max = 256

        # MIME types for static file serving
        self._mime_types = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".gif": "image/gif",
            ".svg": "image/svg+xml",
            ".ico": "image/x-icon",
            ".woff2": "font/woff2",
            ".woff": "font/woff",
            ".ttf": "font/ttf",
            ".vrmanifest": "application/json",
            ".map": "application/json",
        }

    @staticmethod
    def _is_loopback(host) -> bool:
        return config.is_loopback_host(host)

    @staticmethod
    def _is_localhost_origin(origin) -> bool:
        """True when a CORS *origin* names this machine (any port/scheme)."""
        try:
            host = (urlparse(origin).hostname or "").lower()
        except Exception:
            return False
        return host in ("127.0.0.1", "localhost", "::1")

    def _cors_origin(self, origin):
        """The Access-Control-Allow-Origin value for *origin*, or ``None``.

        Loopback origins are always accepted. LAN origins are accepted only in
        LAN mode AND when listed in ``web.allowed_origins``. The wildcard ``*``
        is never returned (PF-hardening-1 / D-1).
        """
        origin = (origin or "").strip()
        if not origin:
            return None
        if self._is_localhost_origin(origin):
            return origin
        if self._allow_lan and origin in self._allowed_origins:
            return origin
        return None

    def _token_ok(self, supplied) -> bool:
        """Constant-time check of a client-supplied token (true when no auth)."""
        if not self._auth_required:
            return True
        supplied = str(supplied or "")
        if not supplied or not self._token:
            return False
        import hmac

        try:
            return hmac.compare_digest(
                supplied.encode("utf-8"), self._token.encode("utf-8"))
        except Exception:
            return False

    def start(self):
        """Start the HTTP + WebSocket server in a daemon thread."""
        if self._running:
            return
        self._running = True
        handler = self._make_handler()
        try:
            self._server = ThreadingHTTPServer(
                (self._host, self._port), handler
            )
            self._server.daemon_threads = True
        except OSError as e:
            print(f"  WebServer: failed to bind {self._host}:{self._port}: {e}")
            self._running = False
            return

        self._server_thread = threading.Thread(
            target=self._server.serve_forever, daemon=True
        )
        self._server_thread.start()

        # Start VU push thread
        self._vu_thread = threading.Thread(target=self._vu_loop, daemon=True)
        self._vu_thread.start()

        print(f"  WebServer: listening on http://{self._host}:{self._port}")
        if self._auth_required:
            # Printed ONCE per run. The token is stable across restarts (it is
            # persisted in config.json), so a LAN browser can bookmark the URL.
            print("  WebServer: LAN mode — authentication required.")
            print(f"  WebServer: token = {self._token}")
            print(f"  WebServer: open http://<this-host>:{self._port}/?token=<token>")

    def stop(self):
        """Stop the server."""
        self._running = False
        if self._server:
            self._server.shutdown()
        # Close all WebSocket clients
        with self._ws_lock:
            for client in list(self._ws_clients):
                client.close()
            self._ws_clients.clear()

    # ─── WebSocket client management ───

    def _add_client(self, client: WebSocketConnection):
        with self._ws_lock:
            self._ws_clients.add(client)

    def _remove_client(self, client: WebSocketConnection):
        with self._ws_lock:
            self._ws_clients.discard(client)

    def _has_clients(self) -> bool:
        """True when at least one WebSocket client is connected (used to skip
        building the spectrum payload nobody is listening for)."""
        with self._ws_lock:
            return bool(self._ws_clients)

    def _broadcast(self, message: str):
        """Send a message to all connected WebSocket clients.

        The client set is snapshotted under ``_ws_lock`` and the lock is released
        before the (blocking) ``sendall`` calls, so one slow/back-pressured tab
        can no longer stall every other client's frames or the 30 fps VU push
        thread (PF-perf-9). Dead connections are collected then discarded under
        the lock.
        """
        with self._ws_lock:
            clients = list(self._ws_clients)
        dead = []
        for client in clients:
            if not client.send_text(message):
                dead.append(client)
        if dead:
            with self._ws_lock:
                for client in dead:
                    self._ws_clients.discard(client)

    def broadcast_type(self, kind: str):
        """Nudge every client that a state family changed.

        A tiny signpost — clients re-read the matching /api/* themselves. Used by
        the app-routing refresh (apps appear/disappear) and the mic write path, so
        a surface never has to poll to notice a change.
        """
        try:
            self._broadcast(json.dumps({"type": str(kind)}))
        except Exception:
            pass

    def _nudge_soundboard_slots(self):
        """Tell every surface a SLOT changed (bound / cleared).

        Signpost only: `{"type":"slots"}` — each surface re-reads the CURRENT
        page's slots. Fired after a successful assign or clear so a second
        surface (the pop-out while the wing binds, or vice versa) stays in sync
        instead of going stale until it is reopened.
        """
        if self._has_clients():
            self.broadcast_type("slots")

    def _nudge_soundboard_tabs(self):
        """Tell every surface the page list changed (SPEC POPOUT §3.3).

        Signpost only: `{"type":"tabs"}` — no list is pushed, each surface
        re-reads GET /api/soundboard/tabs. Fired after ANY successful tab
        mutation (add / delete / rename / move) so a second surface (the
        pop-out, or the main window) refreshes. Guarded on a connected client
        like the other pushes.
        """
        if self._has_clients():
            self.broadcast_type("tabs")

    def _nudge_soundboard_out(self, target=None, main_mix=None):
        """Tell every surface the OUTPUT bus / main-mix changed (PF-bug-6).

        Type ``"soundboard-out"`` (the client also tolerates the ``"mix"``
        alias). The inline ``{target, main_mix}`` is a convenience so a client
        can paint immediately; it may equally re-read GET
        /api/soundboard/output. Fired ONLY after a successful write, guarded on
        a connected client like the other soundboard nudges.
        """
        if not self._has_clients():
            return
        msg = {"type": "soundboard-out"}
        if target is not None:
            msg["target"] = str(target)
        if main_mix is not None:
            msg["main_mix"] = bool(main_mix)
        try:
            self._broadcast(json.dumps(msg))
        except Exception:
            pass

    def _nudge_editor(self, mode=None):
        """Tell every surface the EDITOR's current clip changed.

        Signpost only: `{"type":"editor"}` — each surface re-reads the editor
        state (`mix/info`, falling back to `clip/info`). Fired after a capture
        and after a clip/session load, so a SEPARATE pop-out page (opened from
        the wing) re-reads and shows the freshly captured / opened clip instead
        of staying on its stale state. `mode` (optional) is a hint — "cap" for a
        fresh capture (SPEC §2.2) so the receiving surface shows the Fresh-capture
        tab — the data itself is still re-read, never pushed. Guarded on a client.
        """
        if not self._has_clients():
            return
        msg = {"type": "editor"}
        if mode:
            msg["mode"] = str(mode)
        try:
            self._broadcast(json.dumps(msg))
        except Exception:
            pass

    # ─── VU push thread ───

    def _vu_loop(self):
        """Push VU data to all WebSocket clients at ~30fps.

        The mic SPECTRUM rides the same loop at half rate (~15fps): it is only
        needed by the mic EQ display, and halving it keeps the WS payload small.
        Source is the SAME mic chain the VU read uses (`get_spectrum()`), so no
        Qt signal plumbing is needed on the web path (the QML path keeps its own
        `micSpectrumUpdated` signal). """
        spec_tick = 0
        while self._running:
            try:
                vu_data = self._collect_vu()
                msg = json.dumps({"type": "vu", "data": vu_data})
                self._broadcast(msg)
            except Exception:
                pass
            spec_tick += 1
            # Only build/serialize the spectrum when somebody is listening: it is a
            # 64-point payload ~15x/s, consumed solely by the mic EQ display.
            if spec_tick % 2 == 0 and self._has_clients():
                try:
                    spec = None
                    if self._bridge:
                        cx = getattr(self._bridge, "_mic_chain", None)
                        if cx is not None and hasattr(cx, "get_spectrum"):
                            spec = cx.get_spectrum()
                    if spec:
                        self._broadcast(json.dumps({"type": "spectrum", "data": spec}))
                except Exception:
                    pass
            # Soundboard playing-state push (SPEC §3.2) — feeds the aurora.
            # Change-only (the aurora animates client-side, so no frame rate is
            # needed), guarded on a connected client, plus a slow (~1 s at ~30
            # fps) safety re-send so a client that missed a transition recovers.
            self._sb_tick += 1
            if self._has_clients():
                self._push_soundboard_state(force=(self._sb_tick % 30 == 0))
            time.sleep(0.033)

    def _push_soundboard_state(self, force: bool = False):
        """Broadcast the soundboard playing state (SPEC §3.2), change-only.

        Payload: ``{"type":"soundboard","data":{"playing":[{"page","index"}],
        "preview":bool}}``. ``playing_state()`` reaps exited pw-play children
        itself, so the aurora clears automatically when a clip ends and right
        after Stop all (the state list goes empty and differs from the last
        sent value). ``force`` bypasses the change check for the safety re-send.
        """
        sb = self._soundboard_backend(self._bridge)
        if sb is None:
            return
        try:
            state = sb.playing_state(force=force)
        except Exception:
            return
        if not force and state == self._last_sb_state:
            return
        self._last_sb_state = state
        try:
            self._broadcast(json.dumps({
                "type": "soundboard",
                "data": {
                    "playing": state.get("playing", []),
                    "preview": bool(state.get("preview", False)),
                },
            }))
        except Exception:
            pass

    def _collect_vu(self) -> dict:
        """Collect current VU state from the bridge."""
        data = {"master": 0.0, "channels": {}, "mic": 0.0}
        if not self._bridge:
            return data

        try:
            # Master VU (gaming sink)
            gaming_id = self._bridge._group_sink_ids.get("gaming")
            if gaming_id is not None:
                monitors = self._bridge._vu_poller._monitors
                monitor = monitors.get(gaming_id)
                if monitor:
                    data["master"] = float(monitor.get_peak())

            # Per-channel VU
            for channel in ("game", "chat", "media", "aux"):
                node_id = self._bridge._group_sink_ids.get(channel)
                if node_id is not None:
                    monitors = self._bridge._vu_poller._monitors
                    monitor = monitors.get(node_id)
                    if monitor:
                        peak = float(monitor.get_peak())
                        group_cfg = self._bridge._config.get("groups", {}).get(channel, {})
                        main_vol = group_cfg.get("output_volume", 1.0)
                        stream_vol = group_cfg.get("stream_volume", 1.0)
                        stream_enabled = group_cfg.get("stream_enabled", False)
                        data["channels"][channel] = {
                            "main": peak * main_vol,
                            "stream": peak * stream_vol if stream_enabled else 0.0,
                        }

            # Mic VU
            data["mic"] = float(self._bridge._mic_chain.get_peak_vu())
        except Exception:
            pass

        return data

    # ─── HTTP handler factory ───

    def _make_handler(self):
        """Create a request handler class with closure over self."""
        server = self

        class Handler(BaseHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)

            def log_message(self, format, *args):
                pass  # suppress default logging

            def end_headers(self):
                # Security headers on EVERY response (PF-hardening-1 verify nit
                # 2): the LAN token can ride in ?token=, so never leak the URL
                # via Referer; and stop MIME sniffing.
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Content-Type-Options", "nosniff")
                super().end_headers()

            # ─── Auth + CORS (PF-hardening-1 / DECISIONS D-1) ───

            # Set when a valid `?token=` arrives, so the response plants a
            # same-site cookie that authenticates the page's own subresource
            # requests (a <script>/<img> cannot carry a Bearer header).
            _auth_cookie = ""
            # How the current request authenticated: bearer|header|query|cookie|"".
            _auth_source = ""

            def _present_token(self):
                """Return ``(token, source)`` from any accepted source.

                A browser WebSocket cannot set headers, and static subresources
                cannot either, so ``?token=`` and the cookie it plants are
                first-class; the Bearer/X-Auth-Token headers are for scripts
                and tools. The *source* drives the CSRF rule for writes: ambient
                credential (cookie/query) may only write same-origin, whereas an
                explicit header may also write from an allow-listed origin.
                """
                auth = self.headers.get("Authorization", "")
                if auth[:7].lower() == "bearer ":
                    return auth[7:].strip(), "bearer"
                header_token = self.headers.get("X-Auth-Token")
                if header_token:
                    return header_token.strip(), "header"
                query = parse_qs(urlparse(self.path).query).get("token")
                if query:
                    return query[0], "query"
                for chunk in self.headers.get("Cookie", "").split(";"):
                    name, _, value = chunk.strip().partition("=")
                    if name == "pf_token" and value:
                        return unquote(value), "cookie"
                return "", ""

            def _authorized(self):
                token, source = self._present_token()
                if not server._token_ok(token):
                    return False
                self._auth_source = source
                if source == "query" and server._auth_required:
                    # Plant / refresh the subresource cookie on the response.
                    self._auth_cookie = server._token
                return True

            def _send_cors(self):
                allow = server._cors_origin(self.headers.get("Origin"))
                if allow:
                    self.send_header("Access-Control-Allow-Origin", allow)
                    self.send_header("Vary", "Origin")
                if self._auth_cookie:
                    # Secure only when we are certain the transport is HTTPS
                    # (behind a TLS terminator). LAN mode is plaintext HTTP, so
                    # Secure is intentionally omitted there — documented risk.
                    secure = (
                        self.headers.get("X-Forwarded-Proto", "").lower() == "https")
                    self.send_header(
                        "Set-Cookie",
                        "pf_token=%s; Path=/; SameSite=Strict; HttpOnly%s"
                        % (quote(self._auth_cookie, safe=""), "; Secure" if secure else ""),
                    )

            def _origin_of(self):
                """The effective request origin from Origin, else Referer, else ""."""
                origin = (self.headers.get("Origin") or "").strip()
                if origin:
                    return origin
                referer = (self.headers.get("Referer") or "").strip()
                if not referer:
                    return ""
                try:
                    parts = urlsplit(referer)
                except Exception:
                    return ""
                if not parts.scheme or not parts.netloc:
                    return ""
                return "%s://%s" % (parts.scheme, parts.netloc)

            def _write_origin_ok(self):
                """CSRF gate for state-changing (POST) requests (verify nit 1).

                - No browser origin (non-browser agent / same-origin without an
                  Origin header): allow.
                - Explicit header auth (Bearer / X-Auth-Token): allow from an
                  allow-listed origin (browser enforces the preflight).
                - Otherwise (cookie / query / no auth): require an EXACT
                  same-origin match — a different port on the same host is NOT
                  same-origin.
                """
                origin = self._origin_of()
                if not origin:
                    return True
                if self._auth_source in ("bearer", "header"):
                    if server._cors_origin(origin) is not None:
                        return True
                try:
                    netloc = urlsplit(origin).netloc.lower()
                except Exception:
                    return False
                host = (self.headers.get("Host") or "").lower()
                return bool(netloc) and netloc == host

            def _reject_csrf(self):
                body = json.dumps(
                    {"ok": False, "error": "cross-origin request rejected"}
                ).encode("utf-8")
                self.send_response(403)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _reject_unauthorized(self):
                body = json.dumps({"ok": False, "error": "unauthorized"}).encode("utf-8")
                self.send_response(401)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("WWW-Authenticate", 'Bearer realm="pulseforge"')
                self._send_cors()
                self.end_headers()
                self.wfile.write(body)

            # ─── CORS preflight (verify nit 5) ───

            def do_OPTIONS(self):
                # A browser preflight never carries the token (it is asking
                # permission to send it), so this must NOT require auth — but it
                # only advertises CORS for allow-listed origins and leaks
                # nothing otherwise.
                origin = self.headers.get("Origin", "")
                allow = server._cors_origin(origin)
                if allow:
                    self.send_response(204)
                    self.send_header("Access-Control-Allow-Origin", allow)
                    self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                    self.send_header(
                        "Access-Control-Allow-Headers",
                        "Authorization, Content-Type, X-Auth-Token")
                    self.send_header("Access-Control-Max-Age", "600")
                    self.send_header("Vary", "Origin")
                else:
                    self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()

            # ─── GET handler ───

            def do_GET(self):
                self._auth_cookie = ""
                self._auth_source = ""
                if not self._authorized():
                    self._reject_unauthorized()
                    return
                parsed = urlparse(self.path)
                path = parsed.path
                params = {k: v[0] for k, v in parse_qs(parsed.query).items()}

                # WebSocket upgrade
                if path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
                    self._handle_websocket()
                    return

                # ─── API endpoints ───
                if path.startswith("/api/"):
                    self._handle_api("GET", path, params, body=None)
                    return

                # ─── Static files ───
                if path == "/":
                    path = "/index.html"
                server._serve_static(self, path)

            # ─── POST handler ───

            def do_POST(self):
                self._auth_cookie = ""
                self._auth_source = ""
                if not self._authorized():
                    self._reject_unauthorized()
                    return
                if not self._write_origin_ok():
                    self._reject_csrf()
                    return
                parsed = urlparse(self.path)
                path = parsed.path
                params = {k: v[0] for k, v in parse_qs(parsed.query).items()}

                # Read body
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length) if content_length > 0 else None

                if path.startswith("/api/"):
                    self._handle_api("POST", path, params, body)
                else:
                    self.send_error(404, "Not Found")

            # ─── WebSocket handler ───

            def _handle_websocket(self):
                # Auth already ran in do_GET, but re-check explicitly so the
                # handshake can never be upgraded unauthenticated.
                if not self._authorized():
                    self._reject_unauthorized()
                    return
                key = self.headers.get("Sec-WebSocket-Key")
                if not key:
                    self.send_error(400, "Missing Sec-WebSocket-Key")
                    return

                # Compute accept value
                accept = base64.b64encode(
                    hashlib.sha1((key + WS_GUID).encode()).digest()
                ).decode()

                # Send 101 Switching Protocols
                response = (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n"
                    "\r\n"
                )
                self.wfile.write(response.encode())
                self.wfile.flush()

                # Create WebSocket connection on the raw socket
                ws_conn = WebSocketConnection(self.request)
                server._add_client(ws_conn)

                # Read loop — keep the connection alive. The clients are
                # PUSH-ONLY (all commands go via HTTP), so an idle read timeout
                # is normal: retry it instead of tearing the socket down (the old
                # `if msg is None: break` dropped every listener ~1s after
                # connect, starving the VU and spectrum streams).
                try:
                    while not ws_conn.is_closed:
                        msg = ws_conn.recv_message(timeout=1.0)
                        if msg is None:
                            if ws_conn.timed_out:
                                continue  # idle — keep the connection open
                            break         # peer closed / socket error
                        # We don't process incoming messages (all commands go via HTTP)
                        # but we need to keep the connection alive
                except Exception:
                    pass
                finally:
                    server._remove_client(ws_conn)
                    ws_conn.close()

            # ─── API handler ───

            def _handle_api(self, method, path, params, body):
                bridge = server._bridge
                try:
                    result = server._route_api(method, path, params, body, bridge)
                    # A mic write changes state that is mirrored by MORE THAN ONE
                    # client: the wing lives in the main window and the Mic
                    # Settings editor in its own OS window, each a separate
                    # renderer. Report the change to every connected client so
                    # the other surface repaints itself (it re-reads
                    # /api/mic/*). Only writes, only the mic scope — the 30 fps
                    # VU stream stays untouched.
                    if method == "POST" and path.startswith("/api/mic/"):
                        server.broadcast_type("mic")
                    if result is not None:
                        self._send_json(200, result)
                    else:
                        self._send_json(204, {"status": "ok"})
                except _EditConflict as e:
                    # Stale editor revision (EDITOR-CONTRACTS.md §1): the client
                    # rebases on the CURRENT doc and retries.
                    self._send_json(409, {"ok": False, "rev": e.current_rev,
                                          "applied": e.applied})
                except _MethodNotAllowed:
                    self._send_json(405, {"ok": False, "error": "method not allowed"})
                except _BadRequest as e:
                    # Malformed scalar query value: a clean 400 naming only the
                    # parameter. Never a 500 echoing the parse exception.
                    self._send_json(400, {"error": "invalid parameter: %s" % e.param})
                except _TabLimitRefused as e:
                    # Backend tab cap (PF-hardening-6 / PF-bug-15): a structured
                    # refusal, never a faked success or a generic 500.
                    self._send_json(409, {"status": "refused", "reason": "tab_limit",
                                          "max": e.max_tabs, "tabs": e.tabs})
                except _HostTimeout as e:
                    # PF-bug-13: the open-file contract documents a 504 on
                    # timeout; the body is the host's own timeout payload.
                    self._send_json(504, e.payload)
                except Exception as e:
                    self._send_json(500, {"error": str(e)})

            def _send_json(self, status, data):
                body = json.dumps(data).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self._send_cors()
                self.end_headers()
                self.wfile.write(body)

        return Handler

    # ─── Static file serving ───

    def _serve_static(self, handler, path: str):
        """Serve a static file from the web directory."""
        # Normalize path — prevent directory traversal
        clean_path = path.lstrip("/")
        if ".." in clean_path:
            handler.send_error(403, "Forbidden")
            return

        file_path = self._web_dir / clean_path
        if not file_path.exists() or not file_path.is_file():
            handler.send_error(404, "Not Found")
            return

        ext = file_path.suffix.lower()
        mime = self._mime_types.get(ext, "application/octet-stream")

        try:
            with open(file_path, "rb") as f:
                content = f.read()
            handler.send_response(200)
            handler.send_header("Content-Type", mime)
            handler.send_header("Content-Length", str(len(content)))
            if hasattr(handler, "_send_cors"):
                handler._send_cors()
            handler.end_headers()
            handler.wfile.write(content)
        except Exception:
            handler.send_error(500, "Internal Server Error")

    # ─── API routing ───

    @staticmethod
    def _read_version():
        """Read the repo VERSION file (falls back to 0.0.0)."""
        try:
            vf = Path(__file__).resolve().parent.parent.parent / "VERSION"
            return vf.read_text().strip() or "0.0.0"
        except Exception:
            return "0.0.0"

    def _live_sink_count(self):
        """Count live PulseForge sinks, cached ~2 s (SPEC §11.6 slow class)."""
        now = time.time()
        if self._sinks_cache and (now - self._sinks_cache_at) < 2.0:
            return self._sinks_cache[0]
        try:
            from . import pipewire_ctl as pw
            n = len([s for s in pw.list_sinks() if s.name.startswith("pulseforge")])
        except Exception:
            n = 0
        self._sinks_cache = (n,)
        self._sinks_cache_at = now
        return n

    @staticmethod
    def _soundboard_backend(bridge):
        """Resolve the SoundboardBackend from the bridge, or None.

        Used by routes whose logic lives on the backend but has no QML-slot
        equivalent on the bridge (parameter passing avoids a signature drift).
        """
        return getattr(bridge, "_soundboard", None)

    # ── window settings helpers ─────────────────────────────────────────────
    @staticmethod
    def _truthy(v):
        """Query strings arrive as text; treat "1"/"true"/"on"/"yes" as True."""
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in ("1", "true", "on", "yes")

    @staticmethod
    def _coerce_int(raw, key):
        """Coerce a scalar to int or raise ``_BadRequest`` naming ``key``."""
        try:
            return int(raw)
        except (TypeError, ValueError):
            raise _BadRequest(key)

    @staticmethod
    def _coerce_float(raw, key):
        """Coerce a scalar to float or raise ``_BadRequest`` naming ``key``."""
        try:
            return float(raw)
        except (TypeError, ValueError):
            raise _BadRequest(key)

    @staticmethod
    def _int_param(params, key, default=0, *aliases):
        """Parse an integer query param, or raise ``_BadRequest``.

        ``aliases`` are tried in order after ``key`` (first present, non-empty
        wins) so a route that accepts an alias — e.g. ``node_id`` or ``id`` —
        stays a single call. A missing/blank value yields ``default``; a value
        that cannot be coerced to ``int`` is a 400, never a leaking 500.
        """
        for k in (key,) + aliases:
            raw = params.get(k)
            if raw is None or raw == "":
                continue
            return WebServer._coerce_int(raw, k)
        return default

    @staticmethod
    def _float_param(params, key, default=0.0, *aliases):
        """Parse a float query param, or raise ``_BadRequest`` (see ``_int_param``)."""
        for k in (key,) + aliases:
            raw = params.get(k)
            if raw is None or raw == "":
                continue
            return WebServer._coerce_float(raw, k)
        return default

    # Allowed UI scale percents (Settings > Window). The nearest allowed value
    # wins so an arbitrary query value can never drive the host out of range.
    ALLOWED_SCALES = (100, 125, 150, 175, 200)

    @classmethod
    def _coerce_scale(cls, v):
        """Coerce an arbitrary query value to the nearest allowed scale percent."""
        try:
            n = float(v)
        except (TypeError, ValueError):
            return 100
        return min(cls.ALLOWED_SCALES, key=lambda a: (abs(a - n), a))

    def _host_control_base(self) -> str:
        """Base URL (``http://127.0.0.1:<port>``) of the host control API, or "".

        Single source of truth for the control port (PF-bug-10): prefer the
        live bridge attribute (`_host_control_port`, set by ui_host's
        ``--control-port``), then config ``host.control_port``, then the
        historical 8790 default. A non-positive port means "no host".
        """
        ctrl = getattr(self._bridge, "_host_control_port", None)
        cfg = getattr(self._bridge, "_config", {}) or {}
        cp = ctrl or (cfg.get("host", {}) or {}).get("control_port") or 8790
        try:
            cp = int(cp)
        except (TypeError, ValueError):
            cp = 8790
        if cp <= 0:
            return ""
        return "http://127.0.0.1:%d" % cp

    def _apply_window_settings(self, w):
        """Best-effort: push the toggles to the running host's control API so a
        change applies live. Absent host => the value persists and the next
        launch honours it (the host reads `window` from config at startup).

        PF-bug-10: the base URL (and thus the control port) comes from
        ``_host_control_base()``, not a hardcoded 8790, so a host started on a
        non-default ``--control-port`` receives the live apply.
        """
        import urllib.request
        import urllib.parse
        base = self._host_control_base()
        if not base:
            return
        q = urllib.parse.urlencode({
            "ontop": "1" if w.get("ontop", True) else "0",
            "remember": "1" if w.get("remember", False) else "0",
            "scale": str(w.get("scale", 100)),
        })
        try:
            urllib.request.urlopen("%s/window?%s" % (base, q), timeout=1.0).read()
        except Exception:
            pass

    def _list_dirs(self, params, bridge):
        """List the SUBDIRECTORIES of a path for the in-page folder browser.

        Dirs only — file contents are never read. Hidden entries (`.*`) and
        entries that cannot be listed are skipped. ``~`` is expanded; a missing
        or non-directory path falls back to $HOME. Default path (no ``path``
        param) is the configured sound folder.
        """
        sb = self._soundboard_backend(bridge)
        default = sb.get_sound_folder() if sb is not None else str(Path.home())
        raw = (params.get("path", "") or "").strip() or default
        try:
            target = Path(os.path.expanduser(raw))
        except Exception:
            target = Path(default)
        if not target.is_absolute():
            target = Path.home() / target
        try:
            target = target.resolve()
        except Exception:
            pass
        if not target.is_dir():
            target = Path.home().resolve()
        parent = str(target.parent) if target.parent != target else ""
        dirs: list = []
        try:
            for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
                if entry.name.startswith("."):
                    continue
                try:
                    if not entry.is_dir():
                        continue
                except OSError:
                    continue
                dirs.append({"name": entry.name, "path": str(entry)})
        except OSError:
            pass
        return {"path": str(target), "parent": parent, "dirs": dirs}

    def _build_multi_clip(self, stems: dict, entry: dict):
        """Rebuild a MultiChannelClip from stored stems + an entry manifest.

        Returns None when the model class is unavailable. All stems are aligned
        to their common (shortest) frame count so the tracks stay sample-accurate
        (the same rule capture_all() uses).
        """
        try:
            from .soundboard import MultiChannelClip
        except Exception:
            return None
        try:
            frames = min(len(b) for b in stems.values())
        except ValueError:
            return None
        if frames <= 0:
            return None
        rate = int(entry.get("sample_rate", 48000) or 48000)
        clip = MultiChannelClip(
            buffers={ch: b[-frames:] for ch, b in stems.items()},
            duration=frames / float(rate),
            sample_rate=rate,
        )
        clip.trim_start = float(entry.get("trim_start", 0.0) or 0.0)
        trim_end = float(entry.get("trim_end", 0.0) or 0.0)
        clip.trim_end = trim_end if trim_end > 0.0 else clip.duration
        clip.gain = float(entry.get("gain", 1.0) or 1.0)
        clip.levels = dict(entry.get("levels", {}) or {})
        clip.excluded = dict(entry.get("excluded", {}) or {})
        clip.soloed = dict(entry.get("soloed", {}) or {})
        clip.channel_trims = dict(entry.get("channel_trims", {}) or {})
        return clip

    def _resolve_clip_ref(self, sb, clip_id):
        """Resolve a clip reference that may be a session ID **or a file path**.

        The pad ✎ ("Edit clip") hands the slot's file path when the slot carries
        no session id, and a board slot only ever holds a path — so a path must
        resolve. Returns the session id when one exists, else registers a bare
        readable audio file as a user_single entry (``save_user_single`` de-dupes
        by path, so repeat opens do not bloat the 10-item memory list) and returns
        its new id, else the original ref unchanged so an unknown id still answers
        ``available: false``.
        """
        raw = str(clip_id or "").strip()
        if not raw:
            return raw
        store = getattr(sb, "session_store", None)
        if store is None:
            return raw
        try:
            if store.load_session(raw):        # a stored session id short-circuits
                return raw
        except Exception:
            pass
        p = Path(raw).expanduser()
        if not p.is_file() or p.suffix.lower() not in (".wav", ".mp3", ".ogg", ".flac", ".opus"):
            return raw
        # PF-hardening-2: the HTTP surface may only open files inside the
        # configured sound/publish folder. A bare path elsewhere is NOT a
        # session: return it unchanged so the caller answers available:false
        # instead of registering and decoding an arbitrary file.
        allowed = getattr(sb, "is_allowed_source_path", None)
        if not callable(allowed) or not allowed(str(p)):
            return raw
        try:
            entry = store.save_user_single(str(p), p.stem)
        except Exception:
            entry = None
        if isinstance(entry, dict) and entry.get("id"):
            return str(entry["id"])
        return raw

    def _open_clip_session(self, sb, bridge, clip_id):
        """Make session ``clip_id`` the editor's current state (SPEC §3.2 load).

        ``clip_id`` may be a memory SESSION ID or a plain audio FILE PATH (the pad
        ✎ hands a path; see ``_resolve_clip_ref``). Verified live: without path
        resolution, POST /clip/load?id=<path> returned ``{"available": false}`` and
        the ✎ opened an empty editor.

        Prefers ``SoundboardBackend.open_session()`` — the model's canonical
        hydrator: a PF multichannel entry is restored into a re-mixable
        ``_multi_clip`` (rack SHOWN, §2.13) and a user_single entry is decoded
        through the single-clip editor path (rack HIDDEN, §2.10). Falls back to
        composing the shape here when the model only exposes the pure
        ``load_session()`` read. Returns the editor shape, or None for an
        unknown id.
        """
        clip_id = self._resolve_clip_ref(sb, clip_id)
        opener = getattr(sb, "open_session", None)
        if callable(opener):
            entry = opener(clip_id)
            if not isinstance(entry, dict):
                return None
            if entry.get("available") is False and entry.get("missing"):
                # Known user entry whose file is gone: nothing is loaded.
                return {"available": False, "missing": True,
                        "id": entry.get("id", ""), "name": entry.get("name", "")}
            if entry.get("kind") == "pf_multichannel":
                info = sb.get_multi_clip_info()
            else:
                info = sb.get_clip_info()
            if isinstance(info, dict):
                info.setdefault("id", entry.get("id", ""))
                info.setdefault("name", entry.get("name", ""))
                info.setdefault("kind", entry.get("kind", ""))
                info.setdefault("edited", entry.get("edited", False))
            return info

        fn = getattr(sb, "load_session", None)
        if not callable(fn):
            return None
        entry = fn(clip_id)
        if not isinstance(entry, dict):
            return None

        if entry.get("kind") == "user_single":
            # Drop any loaded mix so the editor does not show a stale rack.
            clr = getattr(sb, "clear_multi_clip", None)
            if callable(clr):
                clr()
            src = entry.get("path") or entry.get("source_path") or ""
            # PF-hardening-2: never load a session's source from outside the
            # sound/publish folder on the HTTP surface.
            allowed = getattr(sb, "is_allowed_source_path", None)
            if src and not (callable(allowed) and allowed(src)):
                src = ""
            loader = getattr(bridge, "loadSoundFileIntoEditor", None)
            if callable(loader) and src:
                loader(src)
            elif src:
                sb.load_sound_file(src)
            info = sb.get_clip_info() if hasattr(sb, "get_clip_info") else {"available": False}
            if isinstance(info, dict):
                info.setdefault("id", entry.get("id", ""))
                info.setdefault("name", entry.get("name", ""))
                info.setdefault("kind", entry.get("kind", ""))
            return info

        stems = None
        st = getattr(sb, "load_stems", None)
        if callable(st):
            stems = st(entry)
        if stems:
            clip = self._build_multi_clip(stems, entry)
            if clip is not None:
                # The mix IS the editor state now: retire any single clip so the
                # two never disagree about what the surface is showing (§2.27).
                sb._multi_clip = clip
                sb._current_clip = None
        info = sb.get_multi_clip_info()
        if isinstance(info, dict):
            info.setdefault("id", entry.get("id", ""))
            info.setdefault("name", entry.get("name", ""))
            info.setdefault("kind", entry.get("kind", ""))
        return info

    # ── Full-state editor document (EDITOR-CONTRACTS.md §1) ────────────────

    @staticmethod
    def _subject_key(subject: dict) -> str:
        """Stable per-subject rev key: "kind:id"."""
        kind = str(subject.get("kind", "") or "")
        sid = str(subject.get("id", "") or "")
        return "%s:%s" % (kind, sid)

    @classmethod
    def _subject_of(cls, sb, bridge, kind: str, sid: str) -> dict:
        """The applied FULL-state snapshot of a subject, READ BACK from the model.

        Dispatched ONLY on ``kind`` (never on what happens to be loaded — P3).
        """
        if kind == "clip":
            clip = sb.get_current_clip()
            if clip is None:
                return {"available": False, "kind": "clip", "id": sid}
            return {
                "available": True,
                "kind": "clip",
                "id": sid,
                "duration": float(clip.duration),
                "trim": {"start": float(clip.trim_start),
                         "end": float(clip.trim_end)},
                "trimmed_duration": float(clip.trimmed_duration),
                "gain": float(clip.gain),
                # No adjustable limiter on a single clip (mix-only, §2.26);
                # report the fixed normalize target rather than a mix value.
                "ceiling_db": float(sb.get_clip_ceiling()),
                "channels": None,
                "solo_bank": None,
            }
        # kind == "mix"
        info = sb.get_multi_clip_info()
        if not info.get("available"):
            return {"available": False, "kind": "mix", "id": sid}
        channels = {
            c: {"level": float(info["levels"].get(c, 1.0)),
                "excluded": bool(info["excluded"].get(c, False)),
                "soloed": bool(info["soloed"].get(c, False))}
            for c in info.get("channels", [])
        }
        solo_bank = None
        for c, ch in channels.items():
            if ch["soloed"]:
                solo_bank = c
                break
        return {
            "available": True,
            "kind": "mix",
            "id": sid,
            "duration": float(info.get("duration", 0.0)),
            "trim": {"start": float(info.get("trim_start", 0.0)),
                     "end": float(info.get("trim_end", 0.0))},
            "trimmed_duration": float(info.get("trimmed_duration", 0.0)),
            "gain": float(info.get("gain", 1.0)),
            "ceiling_db": float(info.get("ceiling_db", -3.0)),
            "channels": channels,
            "solo_bank": solo_bank,
        }

    def _edit_subject(self, method, path, params, body, bridge):
        """POST /api/edit/state — the full-state, rev-stamped editor document."""
        raw = params.get("doc", "") or (body.decode("utf-8", "replace") if body else "")
        try:
            doc = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
        except (TypeError, ValueError):
            return {"ok": False, "error": "bad doc"}
        if not isinstance(doc, dict):
            return {"ok": False, "error": "bad doc"}
        subject = doc.get("subject")
        kind = str((subject or {}).get("kind", "") or "").strip().lower()
        if kind not in ("mix", "clip"):
            # Truthful failure, NO write — never the silent fallback (P3).
            return {"ok": False, "error": "unknown subject"}
        sid = str((subject or {}).get("id", "") or "")
        op_id = str(doc.get("op_id", "") or "")
        sb = self._soundboard_backend(bridge)
        if sb is None:
            return {"ok": False, "error": "soundboard backend unavailable"}

        with self._edit_lock:
            if op_id and op_id in self._edit_ops:
                return self._edit_ops[op_id]
            key = "%s:%s" % (kind, sid)
            current = int(self._edit_revs.get(key, 0))
            try:
                want = int(doc.get("rev", 0))
            except (TypeError, ValueError):
                want = 0
            if want != current:
                # Stale (or unknown) rev: hand back the CURRENT doc so the
                # client rebases. No write.
                raise _EditConflict(current, self._subject_of(sb, bridge, kind, sid))

            changed = self._apply_edit_doc(sb, kind, sid, doc)
            new_rev = current + 1
            self._edit_revs[key] = new_rev
            self._edit_revs.move_to_end(key)
            while len(self._edit_revs) > self._edit_revs_max:
                self._edit_revs.popitem(last=False)
            applied = self._subject_of(sb, bridge, kind, sid)
            result = {"ok": True, "rev": new_rev, "applied": applied,
                      "warnings": []}
            if op_id:
                self._edit_ops[op_id] = result
                while len(self._edit_ops) > self._edit_ops_max:
                    self._edit_ops.popitem(last=False)
            if changed:
                self._nudge_editor()
            return result

    def _apply_edit_doc(self, sb, kind: str, sid: str, doc: dict) -> bool:
        """Apply the named keys of an editor doc; return True when a write landed.

        PRESENT-KEYS-ONLY: a key the caller omitted is never touched. Subject
        dispatch is ONLY on ``kind``.
        """
        wrote = False
        if kind == "clip":
            clip = sb.get_current_clip()
            if clip is None:
                # A named-but-unloaded subject is not a silent success: the
                # route returns ok with the applied (empty) snapshot and NO write.
                return False
            trim = doc.get("trim")
            if isinstance(trim, dict) and ("start" in trim or "end" in trim):
                start = trim.get("start", clip.trim_start)
                end = trim.get("end", clip.trim_end)
                sb.set_clip_trim(self._coerce_float(start, "trim.start"),
                                 self._coerce_float(end, "trim.end"))
                wrote = True
            gain = doc.get("gain")
            if gain is not None:
                sb.set_clip_gain(self._coerce_float(gain, "gain"))
                wrote = True
            # A clip has no channels / solo bank / adjustable ceiling; those
            # keys are mix concepts and are ignored here rather than applied to
            # a different object (never a silent cross-subject write).
            return wrote

        # kind == "mix"
        if sb.get_multi_clip() is None:
            return False
        trim = doc.get("trim")
        if isinstance(trim, dict) and ("start" in trim or "end" in trim):
            cur = sb.get_multi_clip()
            start = trim.get("start", cur.trim_start)
            end = trim.get("end", cur.trim_end)
            sb.set_multi_clip_trim(self._coerce_float(start, "trim.start"),
                                   self._coerce_float(end, "trim.end"))
            wrote = True
        gain = doc.get("gain")
        if gain is not None:
            sb.set_multi_clip_gain(self._coerce_float(gain, "gain"))
            wrote = True
        ceiling = doc.get("ceiling_db")
        if ceiling is not None:
            setter = getattr(sb, "set_mix_ceiling", None)
            if callable(setter):
                setter(self._coerce_float(ceiling, "ceiling_db"))
                wrote = True
        channels = doc.get("channels")
        if isinstance(channels, dict):
            set_level = getattr(sb, "set_multi_clip_channel_level", None)
            set_excluded = getattr(sb, "set_multi_clip_channel_excluded", None)
            set_soloed = getattr(sb, "set_multi_clip_channel_soloed", None)
            for ch, spec in channels.items():
                if not isinstance(spec, dict):
                    continue
                if "level" in spec and callable(set_level):
                    set_level(ch, self._coerce_float(spec["level"], "channels.level")); wrote = True
                if "excluded" in spec and callable(set_excluded):
                    set_excluded(ch, bool(spec["excluded"])); wrote = True
                if "soloed" in spec and callable(set_soloed):
                    set_soloed(ch, bool(spec["soloed"])); wrote = True
        solo_bank = doc.get("solo_bank")
        if solo_bank is not None:
            # Solo is a BANK on the wire (RC3): exactly the named channel is
            # soloed, the rest un-soloed in the same gesture.
            set_soloed = getattr(sb, "set_multi_clip_channel_soloed", None)
            if callable(set_soloed):
                clip = sb.get_multi_clip()
                for c in clip.channel_list():
                    set_soloed(c, c == solo_bank)
                wrote = True
        return wrote

    def _route_api(self, method, path, params, body, bridge):
        """Route an API request to the appropriate bridge method.

        Returns a JSON-serializable result dict, or None for no-content.
        Raises Exception on errors.
        """
        # ─── Full-state editor document (EDITOR-CONTRACTS.md §1) ───
        if path == "/api/edit/state" and method == "POST":
            return self._edit_subject(method, path, params, body, bridge)

        # ─── Soundboard ───
        if path == "/api/soundboard/slots" and method == "GET":
            page = self._int_param(params, "page", 0)
            return {"slots": bridge.getSoundboardSlots(page)}

        if path == "/api/soundboard/play" and method == "POST":
            page = self._int_param(params, "page", 0)
            index = self._int_param(params, "index", 0)
            bridge.playSound(page, index)
            return {"status": "ok"}

        if path == "/api/soundboard/playing" and method == "GET":
            page = self._int_param(params, "page", 0)
            index = self._int_param(params, "index", 0)
            return {"playing": bridge.isSoundPlaying(page, index)}

        if path == "/api/soundboard/clear" and method == "POST":
            page = self._int_param(params, "page", 0)
            index = self._int_param(params, "index", 0)
            bridge.clearSoundSlot(page, index)
            self._nudge_soundboard_slots()
            return {"status": "ok"}

        if path == "/api/soundboard/recording" and method == "GET":
            return {"enabled": bridge.isRecordingEnabled()}

        if path == "/api/soundboard/recording" and method == "POST":
            enabled = params.get("enabled", "true").lower() == "true"
            bridge.setRecordingEnabled(enabled)
            return {"status": "ok", "enabled": enabled}

        if path == "/api/soundboard/channels/recording" and method == "GET":
            return {"channels": bridge.getRecordingChannels()}

        if path == "/api/soundboard/channel/start" and method == "POST":
            channel = params.get("channel", "")
            # R8: report the ACTUAL result. The old body always answered
            # {"status":"ok"}, so a failed start (e.g. no source known because
            # recording was disabled at boot) looked successful while the chip
            # silently did nothing.
            started = bool(bridge.startChannelRecording(channel))
            return {"status": "ok" if started else "error",
                    "recording": started}

        if path == "/api/soundboard/channel/stop" and method == "POST":
            channel = params.get("channel", "")
            stopped = bool(bridge.stopChannelRecording(channel))
            return {"status": "ok" if stopped else "error",
                    "recording": False}

        if path == "/api/soundboard/channel/recording" and method == "GET":
            channel = params.get("channel", "")
            return {"recording": bridge.isChannelRecording(channel)}

        if path == "/api/soundboard/channels/stop-all" and method == "POST":
            # Capture wing "All off" (SPEC §2.19). Distinct from stop-all, which
            # stops PLAYBACK; this stops every live channel RECORDER.
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            before = list(sb.get_recording_channels())
            stopper = getattr(sb, "stop_all_recording", None)
            if callable(stopper):
                stopper()
            else:
                for ch in before:
                    bridge.stopChannelRecording(ch)
            after = list(sb.get_recording_channels())
            return {"status": "ok", "stopped": before, "channels": after}

        if path == "/api/soundboard/capture" and method == "POST":
            channel = params.get("channel", "")
            bridge.captureClip(channel)
            return {"status": "ok"}

        if path == "/api/soundboard/clip/info" and method == "GET":
            return bridge.getClipInfo()

        if path == "/api/soundboard/clip/waveform" and method == "GET":
            channel = params.get("channel")
            if channel:
                # Per-channel peaks for ONE rack row (the rack must not reuse the
                # summed mix shape for every channel — the reported "every
                # waveform shows the same thing").
                sb = self._soundboard_backend(bridge)
                if sb is None:
                    return {"peaks": []}
                getter = getattr(sb, "get_clip_channel_waveforms", None)
                per = getter(160) if callable(getter) else {}
                return {"peaks": per.get(channel, [])}
            # P5 / §4 row 13 — SUBJECT-SCOPED waveform. `kind` selects the
            # source instead of guessing from what happens to be loaded: a
            # `clip` subject returns the single clip's display-normalised,
            # trim-window peaks (never the mix, never raw); `mix` keeps the
            # legacy mix-first behaviour for old callers.
            want = (params.get("kind") or "").strip().lower()
            if want == "clip":
                sb = self._soundboard_backend(bridge)
                getter = getattr(sb, "get_clip_waveform_scoped", None) if sb is not None else None
                if callable(getter):
                    return {"peaks": getter(200)}
                return {"peaks": []}
            return {"peaks": bridge.getClipWaveform()}

        if path == "/api/soundboard/clip/waveforms" and method == "GET":
            # ALL channels in one read, so the rack paints with a single request.
            sb = self._soundboard_backend(bridge)
            if sb is None:
                return {"channels": {}}
            getter = getattr(sb, "get_clip_channel_waveforms", None)
            return {"channels": getter(160) if callable(getter) else {}}

        if path == "/api/soundboard/clip/trim" and method == "POST":
            start = self._float_param(params, "start", 0)
            end = self._float_param(params, "end", 0)
            # Echo the APPLIED values (read back from the model, post-clamp) so
            # a client can reconcile instead of guessing. Legacy fields stay:
            # `status` only was the old shape, so old callers ignore the extra
            # keys. Subject-scoped via SoundboardBackend (P3): a `clip` subject
            # is the single clip, `mix` the shared mix; absent kind keeps the
            # legacy single-clip path untouched.
            #
            # PF-bug-3: a missing backend must be a truthful failure, never a
            # `{"status":"ok"}` faked success with no write.
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            applied = None
            kind = (params.get("kind") or "").strip().lower()
            if kind == "clip":
                # PF-bug-4: the single-clip write lives ONLY in the explicit
                # `clip` branch, never before subject dispatch.
                sb.set_clip_trim(start, end)
                clip = sb.get_current_clip()
                if clip is not None:
                    applied = {"start": float(clip.trim_start),
                               "end": float(clip.trim_end),
                               "trimmed_duration": float(clip.trimmed_duration)}
                    self._nudge_editor()
            elif kind == "mix":
                sb.set_multi_clip_trim(start, end)
                info = sb.get_multi_clip_info()
                applied = {"start": float(info.get("trim_start", start)),
                           "end": float(info.get("trim_end", end)),
                           "trimmed_duration": float(info.get("trimmed_duration", 0.0))}
                self._nudge_editor()
            elif kind:
                # Unknown explicit subject: truthful failure, never a silent
                # cross-subject write.
                return {"ok": False, "error": "unknown subject"}
            else:
                # Legacy callers send no subject: single-clip trim via the
                # bridge (QML slot parity). Never reached when `kind` names a
                # different subject, so a mix gesture cannot touch the clip.
                bridge.setClipTrim(start, end)
                clip = sb.get_current_clip()
                if clip is not None:
                    applied = {"start": float(clip.trim_start),
                               "end": float(clip.trim_end),
                               "trimmed_duration": float(clip.trimmed_duration)}
            result = {"status": "ok"}
            if applied is not None:
                result.update(applied)
            return result

        if path == "/api/soundboard/clip/play" and method == "POST":
            off = params.get("offset")
            if off is not None:
                # Seek: resume Preview from the scrubbed position.
                at = getattr(bridge, "playClipPreviewAt", None)
                try:
                    off = float(off)
                except Exception:
                    off = 0.0
                if callable(at):
                    at(off)
                else:
                    bridge.playClipPreview()
            else:
                bridge.playClipPreview()
            return {"status": "ok"}

        if path == "/api/soundboard/clip/stop" and method == "POST":
            bridge.stopClipPreview()
            return {"status": "ok"}

        if path == "/api/soundboard/clip/playing" and method == "GET":
            return {"playing": bridge.isClipPlaying()}

        if path == "/api/soundboard/clip/clear" and method == "POST":
            # Discard (SPEC §2.27). The editor shows EITHER the multi-channel mix
            # OR the single clip; Discard must clear whichever is on screen. The
            # old body cleared only `_current_clip`, so discarding while a mix was
            # shown left the mix alive (verified live: after clip/clear the mix
            # still answered available:true) and there was NO route that cleared
            # the mix at all (`clear_multi_clip()` had no caller). Clear both paths.
            sb = self._soundboard_backend(bridge)
            if sb is not None:
                clr = getattr(sb, "clear_multi_clip", None)
                if callable(clr):
                    try:
                        clr()
                    except Exception:
                        pass
            bridge.clearClip()
            # Echo the APPLIED (now empty) state so a client reconciles from the
            # server instead of assuming. `status` is preserved for old callers.
            sb2 = self._soundboard_backend(bridge)
            info2 = sb2.get_multi_clip_info() if sb2 is not None else {}
            return {"status": "ok",
                    "mix_available": bool(info2.get("available", False)),
                    "clip_available": False,
                    "available": False}

        if path == "/api/soundboard/clip/publish/resolve" and method == "GET":
            name = params.get("name", "")
            return bridge.resolvePublishName(name)

        if path == "/api/soundboard/clip/publish" and method == "POST":
            name = params.get("name", "")
            overwrite = params.get("overwrite", "false").lower() == "true"
            path_result = bridge.publishClip(name, overwrite)
            result = {"path": path_result}
            if not path_result:
                result["conflict"] = bridge.getLastPublishConflict()
            return result

        if path == "/api/soundboard/clip/assign" and method == "POST":
            page = self._int_param(params, "page", 0)
            index = self._int_param(params, "index", 0)
            ok = bridge.assignPublishedClip(page, index)
            return {"assigned": ok}

        if path == "/api/soundboard/clip/clear-published" and method == "POST":
            bridge.clearPublished()
            return {"status": "ok"}

        if path == "/api/soundboard/clip/last" and method == "GET":
            return bridge.getLastPublished()

        # ─── Soundboard output target + main mix (SPEC §2.16–19, §3.1/§3.3) ───
        # One read yields both values. Writes go through SoundboardBackend (the
        # bridge slot only carries the target; main-mix lives on the backend).
        if path == "/api/soundboard/output" and method == "GET":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                return {"available": False, "target": "pulseforge_stream",
                        "main_mix": True}
            return {"target": sb.get_output_target(), "main_mix": sb.get_main_mix()}

        if path == "/api/soundboard/output" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            sb.set_output_target(params.get("target", "pulseforge_stream"))
            target = sb.get_output_target()
            main_mix = sb.get_main_mix()
            # PF-bug-6: nudge both web surfaces so an output change made in one
            # window repaints the other instead of going stale (after the write).
            self._nudge_soundboard_out(target=target, main_mix=main_mix)
            return {"status": "ok", "target": target, "main_mix": main_mix}

        if path == "/api/soundboard/main-mix" and method == "GET":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                return {"available": False, "enabled": True}
            return {"enabled": sb.get_main_mix()}

        if path == "/api/soundboard/main-mix" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            enabled = params.get("enabled", "true").lower() == "true"
            sb.set_main_mix(enabled)
            main_mix = sb.get_main_mix()
            # PF-bug-6: nudge both web surfaces (after the write) so the output
            # bus painted elsewhere does not drift until the pane is reopened.
            self._nudge_soundboard_out(target=sb.get_output_target(),
                                       main_mix=main_mix)
            return {"status": "ok", "enabled": main_mix}

        # ─── Sound browser: scan · assign · preview (SPEC §2.1–8, §3.1) ───
        if path == "/api/soundboard/browser/sounds" and method == "GET":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                return {"available": False, "folders": [], "cleared": []}
            return sb.scan_sound_folder()

        if path == "/api/soundboard/assign" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            page = self._int_param(params, "page", 0)
            index = self._int_param(params, "index", 0)
            file = params.get("file", "")
            name = Path(file).stem
            sb.assign_sound(page, index, file, name)
            self._nudge_soundboard_slots()
            return {"status": "ok", "name": name}

        if path == "/api/soundboard/preview/start" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            sb.preview_sound(params.get("file", ""))
            return {"status": "ok"}

        if path == "/api/soundboard/preview/stop" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            sb.stop_preview()
            return {"status": "ok"}

        if path == "/api/soundboard/playing-all" and method == "GET":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                return {"available": False, "playing": [], "preview": False}
            return sb.playing_state()

        # ─── Sound folder + filesystem dir browser (SPEC §2.1–5, §3.1) ───
        if path == "/api/settings/sound-folder" and method == "GET":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                return {"available": False, "path": ""}
            return {"path": sb.get_sound_folder()}

        if path == "/api/settings/sound-folder" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            p = sb.set_sound_folder(params.get("path", ""))
            return {"status": "ok", "path": p}

        if path == "/api/fs/dirs" and method == "GET":
            return self._list_dirs(params, bridge)

        # ─── Window settings (Settings > Window) ───
        if path == "/api/settings/window" and method == "GET":
            cfg = getattr(bridge, "_config", {}) or {}
            w = cfg.get("window", {}) or {}
            return {
                "remember": bool(w.get("remember", False)),
                "ontop": bool(w.get("ontop", True)),
                "start_minimized": bool(w.get("start_minimized", False)),
                "geometry": w.get("geometry") or None,
                "scale": int(w.get("scale", 100)),
            }

        if path == "/api/settings/window" and method == "POST":
            cfg = getattr(bridge, "_config", None)
            if cfg is None:
                raise Exception("Bridge config unavailable")
            w = cfg.setdefault("window", {})
            # Partial write: only the keys actually present are changed (an
            # absent key must NOT clobber its sibling).
            if "remember" in params:
                w["remember"] = self._truthy(params.get("remember"))
            if "ontop" in params:
                w["ontop"] = self._truthy(params.get("ontop"))
            if "start_minimized" in params:
                w["start_minimized"] = self._truthy(params.get("start_minimized"))
            if "scale" in params:
                w["scale"] = self._coerce_scale(params.get("scale"))
            config.save_config(cfg)
            # If the live host is running, apply the toggles immediately
            # (best-effort via the control API; absent => the next launch uses it).
            try:
                self._apply_window_settings(w)
            except Exception:
                pass
            return {"status": "ok", "window": w}

        # ─── UI appearance state (Settings > Appearance; SPEC §4.6) ───
        # DURABLE home for the accent/finish/theme/wing/tab preferences. The
        # WebEngine profile never flushes its localStorage to disk on the app's
        # os._exit(0) shutdown path, so a value written only to localStorage was
        # lost on restart (the accent reset to cyan). The UI now mirrors every
        # appearance change here (config.json), and hydrates from here at boot.
        if path == "/api/ui-state" and method == "GET":
            cfg = getattr(bridge, "_config", {}) or {}
            u = cfg.get("ui", {}) or {}
            return {
                "accent": u.get("accent", "cyan"),
                "accentCustom": u.get("accentCustom", "") or "",
                "finish": u.get("finish", "flat"),
                "theme": u.get("theme", "dark"),
                "wing": u.get("wing", 292),
                "tab": u.get("tab") or None,
            }

        if path == "/api/ui-state" and method == "POST":
            cfg = getattr(bridge, "_config", None)
            if cfg is None:
                raise Exception("Bridge config unavailable")
            u = cfg.setdefault("ui", {})
            # Partial write: only the keys actually present are changed (a
            # control that sends just its own key must NOT clobber its siblings).
            if "accent" in params:
                a = str(params.get("accent", "")).strip()
                if a:
                    u["accent"] = a
            if "accentCustom" in params:
                u["accentCustom"] = str(params.get("accentCustom", ""))
            if "finish" in params:
                u["finish"] = "blur" if params.get("finish") == "blur" else "flat"
            if "theme" in params:
                u["theme"] = "light" if params.get("theme") == "light" else "dark"
            if "wing" in params:
                try:
                    u["wing"] = int(float(params.get("wing")))
                except (TypeError, ValueError):
                    pass
            if "tab" in params:
                t = str(params.get("tab", ""))
                u["tab"] = t or None
            config.save_config(cfg)
            return {"status": "ok", "ui": u}

        # ─── Host file dialog (CLIP-EDITOR REDESIGN §10A) ───
        # The page cannot raise a native file picker (Chromium popups die in
        # 1-2 frames in this host), so the HOST runs a real Qt QFileDialog on its
        # Qt thread and this route proxies to the host's loopback control API.
        # Shapes are frozen (see pf-redesign/EDITOR-REDESIGN-SPEC.md §10A):
        #   success -> {ok:true,available:true,path:"<abs>",cancelled:false}  200
        #   cancel  -> {ok:true,available:true,path:"",cancelled:true}        200
        #   no host -> {ok:false,available:false,error:"host unavailable"}    200
        #   timeout -> {ok:false,available:true,error:"timeout"}              504
        # The consumer then POSTs /api/clip/load?path=<abs> to load the choice.
        # The public route is POST-only (a GET is noise); a GET here returns a
        # clean 405 rather than falling through to the generic "Unknown
        # endpoint" 500. NOTE: chosen 405 over mirroring the internal GET — the
        # dialog has no idempotent-GET semantics and a 405 is the honest answer
        # for a write-shaped capability.
        if path == "/api/host/open-file" and method == "GET":
            raise _MethodNotAllowed()
        if path == "/api/host/open-file" and method == "POST":
            import urllib.request as _u
            import urllib.error as _ue
            # PF-bug-10: the same port resolution the window live-apply uses, so
            # neither route hardcodes 8790.
            base = self._host_control_base()
            if not base:
                return {"ok": False, "available": False, "error": "host unavailable"}
            url = base + "/open-file"
            payload = None
            try:
                req = _u.Request(url, method="GET")
                with _u.urlopen(req, timeout=124.0) as resp:
                    body = resp.read().decode("utf-8", "replace")
                try:
                    payload = json.loads(body or "{}")
                except ValueError:
                    return {"ok": False, "available": True, "error": "bad host response"}
            except _ue.HTTPError as exc:
                # The host answered with an error status (e.g. its own 504).
                try:
                    payload = json.loads(exc.read().decode("utf-8", "replace") or "{}")
                except Exception:
                    return {"ok": False, "available": True, "error": "host error"}
            except Exception:
                # Connection refused / host not running.
                return {"ok": False, "available": False, "error": "host unavailable"}
            # PF-bug-13: the frozen contract documents a timeout as HTTP 504.
            # Honour it (body unchanged) instead of a 200 whose status
            # contradicts the documented failure shape.
            if isinstance(payload, dict) and payload.get("error") == "timeout":
                raise _HostTimeout(payload)
            return payload


        # ─── Soundboard tabs (mirrors getSoundboardTabNames / add/delete/rename) ───
        if path == "/api/soundboard/tabs" and method == "GET":
            # `counts` is additive: a surface that LISTS every page (the pop-out
            # rail) shows each page's clip count without loading every page's
            # slots. Absent backend => [] and callers fall back to "unknown".
            counts = []
            _sb = self._soundboard_backend(bridge)
            if _sb is not None:
                try:
                    counts = _sb.get_tab_clip_counts()
                except Exception:
                    counts = []
            return {"tabs": bridge.getSoundboardTabNames(),
                    "count": bridge.getSoundboardTabCount(),
                    "counts": counts}

        if path == "/api/soundboard/tab/add" and method == "POST":
            # The backend is the authority on the tab cap (PF-hardening-6 /
            # PF-bug-15). Convert its named refusal into a 409 instead of
            # letting it surface as a generic 500.
            from .soundboard import TabLimitReached
            try:
                index = bridge.addSoundboardTab()
            except TabLimitReached as e:
                raise _TabLimitRefused(e.max_tabs, bridge.getSoundboardTabNames())
            self._nudge_soundboard_tabs()
            return {"status": "ok", "index": index,
                    "tabs": bridge.getSoundboardTabNames()}

        if path == "/api/soundboard/tab/delete" and method == "POST":
            index = self._int_param(params, "index", 0)
            sb = self._soundboard_backend(bridge)
            # A user-facing delete of the page currently being VIEWED must
            # succeed: delete_tab() refuses the active tab and no route otherwise
            # syncs last_active_tab, so deleting the visible page used to return
            # {'status':'refused'} (Agent A hit this). Clear/repoint the pointer to
            # a neighbour first — the MIN_TABS floor refusal is kept intact (the
            # repoint only happens above the floor, where a delete is allowed).
            if (sb is not None
                    and 0 <= index < sb.get_tab_count()
                    and sb.get_tab_count() > sb.MIN_TABS
                    and index == sb.get_last_active_tab()):
                count = sb.get_tab_count()
                repoint = index + 1 if index + 1 < count else index - 1
                setter = getattr(sb, "set_last_active_tab", None)
                if callable(setter):
                    setter(repoint)
            ok = bridge.deleteSoundboardTab(index)
            if ok:
                self._nudge_soundboard_tabs()
            return {"status": "ok" if ok else "refused", "deleted": ok,
                    "tabs": bridge.getSoundboardTabNames()}

        if path == "/api/soundboard/tab/rename" and method == "POST":
            index = self._int_param(params, "index", 0)
            name = params.get("name", "")
            final = bridge.renameSoundboardTab(index, name)
            if final:
                self._nudge_soundboard_tabs()
            return {"status": "ok", "name": final,
                    "tabs": bridge.getSoundboardTabNames()}

        if path == "/api/soundboard/tab/move" and method == "POST":
            # Reorder is pure index math on the backend — main.py's bridge has
            # no QML-slot equivalent yet — so it goes through the same
            # _soundboard_backend() helper the mix/output routes use. No main.py
            # slot is needed (or wanted) for this route.
            from_i = self._int_param(params, "from", 0)
            to_i = self._int_param(params, "to", 0)
            sb = self._soundboard_backend(bridge)
            ok = sb.move_tab(from_i, to_i) if sb is not None else False
            if ok:
                self._nudge_soundboard_tabs()
            return {"status": "ok" if ok else "refused", "moved": ok,
                    "index": to_i, "tabs": bridge.getSoundboardTabNames()}

        if path == "/api/soundboard/stop-all" and method == "POST":
            stop_all = getattr(bridge, "stopAllSounds", None)
            if callable(stop_all):
                stop_all()
            else:
                sb = self._soundboard_backend(bridge)
                if sb is not None:
                    sb.stop_all_sounds()
            return {"status": "ok"}

        if path == "/api/soundboard/master-volume" and method == "POST":
            # UI sends 0–100 (percent); the backend stores 0.0–1.0.
            # PF-bug-8: the wire unit is ALWAYS percent, so `1` means 1% (0.01),
            # not a fraction of 1.0 (100%). The old `value > 1.0` guess made the
            # lowest non-zero slider position read back as full volume.
            value = self._float_param(params, "volume", 100.0, "value")
            volume = max(0.0, min(1.0, value / 100.0))
            bridge.setSoundboardMasterVolume(volume)
            return {"status": "ok", "volume": bridge.getSoundboardMasterVolume()}

        # ─── Multi-channel mix capture (WP-J) ───
        # These use the SoundboardBackend directly (main.py's bridge has no
        # QML-slot equivalents for them yet); private access matches the same
        # pattern already used above for _bridge._vu_poller / _bridge._config.
        if path == "/api/soundboard/capture-all" and method == "POST":
            sb = self._soundboard_backend(bridge)
            clip = sb.capture_all() if sb is not None else None
            if clip is None:
                return {"available": False, "channels": []}
            self._nudge_editor("cap")   # other surfaces re-read the fresh capture
            return sb.get_multi_clip_info()

        if path == "/api/soundboard/mix/info" and method == "GET":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                return {"available": False, "channels": []}
            return sb.get_multi_clip_info()

        if path == "/api/soundboard/mix/trim" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                # Surface the failure instead of a silent no-op ok (WP-J gap ii).
                raise Exception("Soundboard backend unavailable")
            # PRESENT-KEYS-ONLY (SPEC §2.26 / §3.2): set_multi_clip_trim()
            # takes BOTH bounds, so an absent key used to be defaulted to 0.0
            # and zeroed the sibling. A partial write (e.g. the Limiter slider
            # posting `ceiling` alone) collapsed a real trim to (0.0, 0.0).
            # Substitute the CURRENT value for any key the caller omitted, so
            # a write touches only the fields it actually names.
            start = params.get("start")
            end = params.get("end")
            if start is not None or end is not None:
                cur = sb.get_multi_clip()
                cur_start = float(cur.trim_start) if cur is not None else 0.0
                cur_end = float(cur.trim_end) if cur is not None else 0.0
                sb.set_multi_clip_trim(
                    cur_start if start is None else self._coerce_float(start, "start"),
                    cur_end if end is None else self._coerce_float(end, "end"),
                )
            # Optional mix gain (SPEC §6.5 lists it under mix/trim params).
            gain = params.get("gain")
            if gain is not None:
                sb.set_multi_clip_gain(self._coerce_float(gain, "gain"))
            # Optional mix ceiling (SPEC §2.26 — the editor's Limiter slider).
            # Accepted-but-ignored before (MINOR-6): `set_mix_ceiling()` existed
            # with ZERO callers, so `mix/info.ceiling_db` never moved. Only the
            # key the caller actually sent is touched, so a ceiling-only write
            # still cannot zero the sibling trim (the block above is unchanged).
            ceiling = params.get("ceiling")
            setter = getattr(sb, "set_mix_ceiling", None)
            if ceiling is not None and callable(setter):
                try:
                    setter(float(ceiling))
                except (TypeError, ValueError):
                    pass
            result = {"status": "ok"}
            if callable(setter):
                getter = getattr(sb, "get_mix_ceiling", None)
                if callable(getter):
                    result["ceiling_db"] = float(getter())
            return result

        if path == "/api/soundboard/mix/channel" and method == "POST":
            # R2 (frozen route): per-channel mix level / exclude / solo — the
            # mixer volume sliders and the IN/S buttons drive this so they
            # actually affect the mix. PRESENT-KEYS-ONLY: each param is applied
            # only when the caller names it, so a level-only write cannot clobber
            # exclude/solo and vice versa. Params ride the QUERY STRING (like
            # every other route here) — NOT the request body.
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            channel = params.get("channel", "")
            level = params.get("level")
            excluded = params.get("excluded")
            soloed = params.get("soloed")
            # Feature-detect the model methods (they exist in soundboard.py, but
            # a truthful failure beats faking a success if they are ever absent).
            set_level = getattr(sb, "set_multi_clip_channel_level", None)
            set_excluded = getattr(sb, "set_multi_clip_channel_excluded", None)
            set_soloed = getattr(sb, "set_multi_clip_channel_soloed", None)
            if not (callable(set_level) and callable(set_excluded)
                    and callable(set_soloed)):
                raise Exception(
                    "Soundboard backend lacks per-channel mix controls "
                    "(set_multi_clip_channel_level/_excluded/_soloed)")
            if level is not None:
                set_level(channel, self._coerce_float(level, "level"))
            if excluded is not None:
                set_excluded(channel, bool(self._coerce_int(excluded, "excluded")))
            if soloed is not None:
                set_soloed(channel, bool(self._coerce_int(soloed, "soloed")))
            # READ-BACK from the model, never the echoed request: the backend
            # clamps level 0..2 and IGNORES unknown channels, so the truth is
            # what the clip now reports (level_of / is_excluded / is_soloed).
            clip = sb.get_multi_clip()
            if clip is not None:
                applied_level = float(clip.level_of(channel))
                applied_excluded = bool(clip.is_excluded(channel))
                applied_soloed = bool(clip.is_soloed(channel))
            else:
                applied_level = 1.0
                applied_excluded = False
                applied_soloed = False
            return {"status": "ok", "channel": channel,
                    "level": applied_level, "excluded": applied_excluded,
                    "soloed": applied_soloed}

        if path == "/api/soundboard/mix/publish" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                # Surface the failure instead of a silent path:null ok (WP-J gap ii).
                raise Exception("Soundboard backend unavailable")
            raw = params.get("channels", "")
            channels = [c for c in raw.replace(",", " ").split() if c] or None
            name = params.get("name", "")
            overwrite = params.get("overwrite", "false").lower() == "true"
            trim_start = params.get("trim_start")
            trim_end = params.get("trim_end")
            gain = params.get("gain")
            path_result = sb.publish_mix(
                channels,
                name,
                None if trim_start is None else self._coerce_float(trim_start, "trim_start"),
                None if trim_end is None else self._coerce_float(trim_end, "trim_end"),
                None if gain is None else self._coerce_float(gain, "gain"),
                overwrite,
            )
            result = {"path": path_result}
            if not path_result:
                # MINOR-8: a failed publish used to answer `{path:null,
                # conflict:{}}` with no reason (a channel name absent from the
                # mix returns None early WITHOUT setting the conflict state).
                # Fall back to a truthful reason so the caller can say why.
                conflict = sb.get_last_conflict() or {}
                if not conflict:
                    if not sb.get_multi_clip_info().get("available", False):
                        reason = "no multi-channel mix is loaded"
                    elif channels:
                        reason = "none of the requested channels are in the loaded mix"
                    else:
                        reason = "the loaded mix has no exportable audio"
                    conflict = {"reason": reason}
                result["conflict"] = conflict
            return result

        # ─── Clip editor: session memory + export (SPEC §2.13–23, §3.2) ───
        # The session store itself lives on SoundboardBackend (agent E1). Every
        # call is resolved with getattr so this handler stays loadable while the
        # model lands, and a missing method raises a NAMED error instead of an
        # AttributeError traceback.
        if path == "/api/clip/sessions" and method == "GET":
            sb = self._soundboard_backend(bridge)
            limit = self._int_param(params, "limit", 10)
            fn = getattr(sb, "list_sessions", None) if sb is not None else None
            if callable(fn):
                return {"sessions": fn(limit)}
            # Store not present yet: an empty list (never an error) keeps the
            # memory drop-down and the capture wing's last-5 rendering.
            return {"sessions": [], "available": False}

        if path == "/api/clip/load" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            # SPEC §10A — the host file dialog hands the choice to
            # `POST /clip/load?path=<abs>`. Previously only `id` was read, so
            # the path form silently no-opped (`available:false`) and "Open
            # file…" did nothing. Resolve the path branch FIRST (an `id`
            # session load and its branch below are untouched).
            raw_path = params.get("path")
            if raw_path:
                abspath = os.path.expanduser(raw_path)
                # PF-hardening-2: the unauthenticated API may only load audio
                # from inside the configured sound/publish folder. Resolved
                # containment rejects traversal, symlink escapes and absolute
                # paths elsewhere.
                allowed = getattr(sb, "is_allowed_source_path", None)
                if not callable(allowed) or not allowed(abspath):
                    return {"available": False}
                exts = getattr(sb, "SUPPORTED_FILE_EXTS", ())
                if (not os.path.isfile(abspath)
                        or (exts and os.path.splitext(abspath)[1].lower() not in exts)):
                    return {"available": False}
                loader = getattr(sb, "load_sound_file", None)
                if not callable(loader) or not loader(abspath):
                    return {"available": False}
                # The single clip IS the subject now: drop any loaded mix so the
                # rack hides and mix routes report unavailable.
                clr = getattr(sb, "clear_multi_clip", None)
                if callable(clr):
                    clr()
                info = sb.get_clip_info() if hasattr(sb, "get_clip_info") else {"available": False}
                if isinstance(info, dict):
                    info.setdefault("id", abspath)
                    info.setdefault("name", os.path.basename(abspath))
                    info.setdefault("kind", "user_single")
                self._nudge_editor()          # other surfaces re-read the loaded clip
                return info
            fn = getattr(sb, "load_session", None)
            if not callable(fn):
                raise Exception("Clip session store unavailable (load_session)")
            shape = self._open_clip_session(sb, bridge, params.get("id", ""))
            if shape is None:
                return {"available": False}
            self._nudge_editor()          # other surfaces re-read the loaded clip
            return shape

        if path == "/api/clip/normalize" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            # P2 — dispatch on SUBJECT, not mix-only. A `clip` subject runs
            # normalize_clip() (the single AudioClip path that previously had
            # NO route); `mix` runs normalize_mix(). An absent kind keeps the
            # legacy mix behaviour for old callers; an unknown kind is a
            # truthful failure with no write.
            kind = (params.get("kind") or "").strip().lower()
            if kind == "clip":
                fn = getattr(sb, "normalize_clip", None)
                if not callable(fn):
                    raise Exception("Clip normalize unavailable (normalize_clip)")
                gain = float(fn())
                self._nudge_editor()
                return {"gain": gain, "kind": "clip"}
            if kind == "mix":
                fn = getattr(sb, "normalize_mix", None)
                if not callable(fn):
                    raise Exception("Mix normalize unavailable (normalize_mix)")
                gain = float(fn())
                self._nudge_editor()
                return {"gain": gain, "kind": "mix"}
            if kind:
                return {"ok": False, "error": "unknown subject"}
            fn = getattr(sb, "normalize_mix", None)
            if not callable(fn):
                raise Exception("Mix normalize unavailable (normalize_mix)")
            return {"gain": float(fn())}

        if path == "/api/clip/gain" and method == "POST":
            # P1 — the single-clip gain route. Previously the client posted
            # `mix/trim {gain}` which calls set_multi_clip_gain(): a no-op on a
            # single clip that still answered 200 (a FAKED success). Here a
            # `clip` subject sets the AudioClip's own gain and READS IT BACK
            # (get_clip_gain); `mix` sets the mix gain; absent/unknown kind is a
            # truthful failure with NO write.
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            kind = (params.get("kind") or "").strip().lower()
            if kind not in ("mix", "clip"):
                return {"ok": False, "error": "unknown subject"}
            gain = params.get("gain")
            if gain is None:
                return {"ok": False, "error": "missing gain"}
            gain = self._coerce_float(gain, "gain")
            if kind == "clip":
                setter = getattr(sb, "set_clip_gain", None)
                getter = getattr(sb, "get_clip_gain", None)
                if not (callable(setter) and callable(getter)):
                    raise Exception("Clip gain unavailable (set_clip_gain)")
                if sb.get_current_clip() is None:
                    return {"ok": False, "error": "no clip loaded"}
                setter(gain)
                applied = float(getter())
            else:
                setter = getattr(sb, "set_multi_clip_gain", None)
                if not callable(setter):
                    raise Exception("Mix gain unavailable (set_multi_clip_gain)")
                if sb.get_multi_clip() is None:
                    return {"ok": False, "error": "no mix loaded"}
                setter(gain)
                applied = float(sb.get_multi_clip_info().get("gain", gain))
            self._nudge_editor()
            return {"ok": True, "kind": kind, "gain": applied}

        if path == "/api/clip/forget" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            clip_id = params.get("id", "")
            fn = getattr(sb, "forget_session", None)
            if not callable(fn):
                raise Exception("Clip session store unavailable (forget_session)")
            gone = fn(clip_id)
            # The model may answer with a bool or a {"removed": …} dict; the
            # route's contract is the flat {"status", "removed"}.
            if isinstance(gone, dict):
                gone = bool(gone.get("removed", False))
            return {"status": "ok", "removed": bool(gone)}

        if path == "/api/clip/rename" and method == "POST":
            # SPEC §9 / CONTRACTS “Session rename”: POST /api/clip/rename?id=&name=
            # → {"status":"ok","name":<applied>,"renamed":<bool>}. The store
            # rewrite lives on the model (E1: ClipSessionStore.rename_session →
            # SoundboardBackend.rename_session). Feature-detected so this route
            # stays loadable — and never raises an AttributeError — if the model
            # has not landed: it answers the frozen shape with renamed:false.
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            clip_id = params.get("id", "")
            new_name = params.get("name", "")
            fn = getattr(sb, "rename_session", None)
            if not callable(fn):
                return {"status": "error", "name": "", "renamed": False}
            out = fn(clip_id, new_name)
            if isinstance(out, dict):
                return {
                    "status": str(out.get("status", "ok")),
                    "name": str(out.get("name", "") or ""),
                    "renamed": bool(out.get("renamed", False)),
                }
            applied = str(new_name or "").strip()
            return {"status": "ok" if out else "error",
                    "name": applied if out else "",
                    "renamed": bool(out)}

        if path == "/api/clip/export" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            mode = (params.get("mode", "save") or "save").strip().lower()
            name = params.get("name", "")
            page = self._int_param(params, "page", 0)
            index = self._int_param(params, "index", 0)
            clip_id = params.get("id", "")
            # SPEC §7 — the editor's ACTUAL trim window is what export must
            # honour. These keys live on the QUERY STRING (params), never the
            # request body (SKILL.md). Absent/empty keeps publish_mix's own
            # snapshot-trim default (None), exactly like /soundboard/mix/publish.
            _ts = params.get("trim_start")
            _te = params.get("trim_end")
            trim_start = None if _ts in (None, "") else self._coerce_float(_ts, "trim_start")
            trim_end = None if _te in (None, "") else self._coerce_float(_te, "trim_end")

            # Optional: open the named session first, so export acts on the
            # clip the caller identified rather than on stale editor state.
            # R3: do NOT reload when the identified session is ALREADY the
            # loaded mix — a reload rebuilds it from the stored manifest and
            # silently discards the editor's un-saved live edits (level /
            # exclude / solo / gain) right before writing the file.
            already = False
            checker = getattr(sb, "is_loaded_session", None)
            if clip_id and callable(checker):
                try:
                    already = bool(checker(clip_id))
                except Exception:
                    already = False
            if clip_id and not already:
                self._open_clip_session(sb, bridge, clip_id)

            mix_loaded = sb.get_multi_clip_info().get("available", False)
            # SPEC §7 — the SINGLE-clip path already exports trimmed audio:
            # publish_clip → _encode_clip_mp3 → _export_clip_wav reads
            # clip.gained_samples, which is trimmed_samples × gain. So the clip
            # path honours the editor's trim without help. But a caller may pass
            # trim_start/trim_end straight to this route WITHOUT a prior
            # /api/edit/state write; apply them to the single clip explicitly so
            # both paths honour the requested window identically.
            if not mix_loaded and (trim_start is not None or trim_end is not None):
                clip = sb.get_current_clip()
                if clip is not None:
                    sb.set_clip_trim(
                        clip.trim_start if trim_start is None else trim_start,
                        clip.trim_end if trim_end is None else trim_end,
                    )
            out_path = ""
            if mode == "overwrite":
                # MAJOR-4: when a MIX is loaded it IS what the editor shows, so
                # overwrite must publish THAT mix. The old order tested the
                # single-clip source FIRST: a stale source file elsewhere on
                # disk (e.g. /tmp/…/t2user.wav) was rewritten and then assigned
                # to the pad, so the slot read-back never changed. Mix first.
                if mix_loaded:
                    out_path = sb.publish_mix(
                        None, name, trim_start, trim_end, None, True) or ""
                else:
                    # No mix: replace the loaded clip's OWN file in place (the
                    # user single-channel case).
                    src = ""
                    getter = getattr(sb, "get_current_source", None)
                    if callable(getter):
                        src = getter() or ""
                    ow = getattr(sb, "overwrite_source_file", None)
                    allowed = getattr(sb, "is_allowed_source_path", None)
                    # PF-hardening-2: an HTTP caller must never overwrite a file
                    # outside the sound/publish folder — in-place overwrite is a
                    # write to an attacker-named path otherwise. A disallowed
                    # source falls through to a normal publish into the folder.
                    if (src and callable(ow) and callable(allowed)
                            and allowed(src) and ow()):
                        out_path = src
                    else:
                        out_path = bridge.publishClip(name, True) or ""
            else:
                # save / place — write a NEW file; a name collision is refused
                # (the caller resolves it via the returned conflict info).
                if mix_loaded:
                    out_path = sb.publish_mix(
                        None, name, trim_start, trim_end, None, False) or ""
                else:
                    out_path = bridge.publishClip(name, False) or ""

            placed = None
            # BOTH place and overwrite land on a pad (SPEC §2.22). `overwrite` is
            # the long-press gesture on an OCCUPIED pad: it writes the file AND
            # replaces that pad's clip. Previously only `mode=place` assigned, so a
            # long-press overwrite wrote the file but left the pad holding the OLD
            # clip (placed:null) — proved live: place ZZ_TESTA -> pad holds A;
            # overwrite ZZ_TESTB -> file written, pad still A.
            if mode in ("place", "overwrite") and out_path:
                # The pad must be bound to the NEWLY WRITTEN path. The bridge
                # assignment helper binds whatever was last PUBLISHED, so only
                # use it when that pointer actually IS this export (publish_mix
                # / publishClip set it). An in-place source overwrite leaves that
                # pointer stale, so bind the slot explicitly to `out_path` — that
                # is what makes the slot read-back CHANGE (MAJOR-4).
                last_pub = ""
                gl = getattr(bridge, "getLastPublished", None)
                if callable(gl):
                    try:
                        last_pub = str((gl() or {}).get("path", "") or "")
                    except Exception:
                        last_pub = ""
                assigned = False
                if last_pub and Path(last_pub) == Path(out_path):
                    assigned = bool(bridge.assignPublishedClip(page, index))
                if not assigned:
                    binder = getattr(sb, "assign_sound", None)
                    if callable(binder):
                        binder(page, index, out_path, Path(out_path).stem)
                        assigned = True
                    else:
                        assigned = bool(bridge.assignPublishedClip(page, index))
                if assigned:
                    self._nudge_soundboard_slots()
                    placed = {"page": page, "index": index}

            # R3: after a successful write, persist the editor's live edit state
            # back onto the SOURCE session so the memory entry reflects the
            # trim/gain/level/exclude/solo that were just exported (before, the
            # loaded session always re-opened at its capture-time state and
            # `edited` stayed False). Best-effort: a store failure never fails
            # the export.
            if out_path and mix_loaded:
                persister = getattr(sb, "persist_loaded_session", None)
                if callable(persister):
                    try:
                        persister(clip_id, name)
                    except Exception:
                        pass

            result = {"path": out_path, "placed": placed}
            if not out_path:
                # Both publish paths funnel their collision state through the
                # bridge slot (it delegates to the backend's last-conflict);
                # fall back to the model directly when the bridge has none.
                conflict = bridge.getLastPublishConflict() or {}
                if not conflict:
                    getl = getattr(sb, "get_last_conflict", None)
                    if callable(getl):
                        conflict = getl() or {}
                result["conflict"] = conflict or {
                    "reason": "export produced no file (nothing written)"
                }
            # publish_mix() applies the caller's trim/gain to the LIVE snapshot as
            # an export side-effect, so other surfaces must re-read or they keep
            # showing the pre-export state.
            self._nudge_editor()
            return result

        if path == "/api/clip/trim" and method == "POST":
            sb = self._soundboard_backend(bridge)
            if sb is None:
                raise Exception("Soundboard backend unavailable")
            start = self._float_param(params, "start", 0)
            end = self._float_param(params, "end", 0)
            channel = params.get("channel")
            kind = (params.get("kind") or "").strip().lower()
            applied = None
            if channel:
                # Per-channel trim inside a PF session. Falls back to the shared
                # trim while the model has no per-channel setter yet. UNCHANGED:
                # the channel branch stays subject-agnostic (per-channel implies
                # a mix) so old callers keep working.
                per_ch = getattr(sb, "set_multi_clip_channel_trim", None)
                if callable(per_ch):
                    per_ch(channel, start, end)
                else:
                    sb.set_multi_clip_trim(start, end)
                info = sb.get_multi_clip_info()
                applied = {"channel": channel,
                           "start": start, "end": end,
                           "trim_start": float(info.get("trim_start", start)),
                           "trim_end": float(info.get("trim_end", end))}
            elif kind == "clip":
                # P3 — explicit clip subject: route by it, never by what happens
                # to be loaded. Reaches the per-clip setter (SoundboardBackend
                # set_clip_trim → bridge.setClipTrim for the QML slot parity).
                sb.set_clip_trim(start, end)
                clip = sb.get_current_clip()
                if clip is not None:
                    applied = {"kind": "clip", "start": float(clip.trim_start),
                               "end": float(clip.trim_end),
                               "trimmed_duration": float(clip.trimmed_duration)}
                self._nudge_editor()
            elif kind == "mix":
                sb.set_multi_clip_trim(start, end)
                info = sb.get_multi_clip_info()
                applied = {"kind": "mix",
                           "start": float(info.get("trim_start", start)),
                           "end": float(info.get("trim_end", end)),
                           "trimmed_duration": float(info.get("trimmed_duration", 0.0))}
                self._nudge_editor()
            elif kind:
                # Truthful failure, no write (never a silent fallback).
                return {"ok": False, "error": "unknown subject"}
            elif sb.get_multi_clip() is not None:
                # Legacy behaviour for old callers that send no subject.
                sb.set_multi_clip_trim(start, end)
                info = sb.get_multi_clip_info()
                applied = {"start": float(info.get("trim_start", start)),
                           "end": float(info.get("trim_end", end)),
                           "trimmed_duration": float(info.get("trimmed_duration", 0.0))}
            else:
                bridge.setClipTrim(start, end)
                clip = sb.get_current_clip()
                if clip is not None:
                    applied = {"start": float(clip.trim_start),
                               "end": float(clip.trim_end),
                               "trimmed_duration": float(clip.trimmed_duration)}
            result = {"status": "ok"}
            if applied is not None:
                result.update(applied)
            return result

        # ─── Devices (input / aux external input) ───
        if path == "/api/devices/output" and method == "GET":
            return {"devices": bridge.getOutputDevices()}

        if path == "/api/devices/output" and method == "POST":
            name = params.get("name", "")
            node_id = self._int_param(params, "node_id", -1, "id")
            bridge.setOutputDevice(node_id, name)
            return {"status": "ok", "name": name, "node_id": node_id}

        if path == "/api/devices/input" and method == "GET":
            return {"devices": bridge.getInputDevices()}

        if path == "/api/devices/input" and method == "POST":
            name = params.get("name", "")
            node_id = self._int_param(params, "node_id", -1, "id")
            bridge.setInputDevice(node_id, name)
            return {"status": "ok", "name": name, "node_id": node_id}

        if path == "/api/devices/stream" and method == "GET":
            return {"devices": bridge.getStreamDevices()}

        if path == "/api/devices/stream" and method == "POST":
            name = params.get("name", "")
            node_id = self._int_param(params, "node_id", -1, "id")
            bridge.setStreamDevice(node_id, name)
            return {"status": "ok", "name": name, "node_id": node_id}

        if path == "/api/devices/aux-input" and method == "GET":
            return {"devices": bridge.getAuxInputDevices()}

        if path == "/api/devices/aux-input" and method == "POST":
            name = params.get("name", "")
            bridge.setAuxInput(name)
            return {"status": "ok", "name": name}

        # ─── Mixer ───
        if path == "/api/mixer/channels" and method == "GET":
            return {"channels": bridge.getChannelGroups()}

        if path == "/api/mixer/route" and method == "POST":
            app_name = params.get("app", "")
            group = params.get("group", "")
            sink_input_id = self._int_param(params, "sinkInputId", -1, "sink_input_id")
            bridge.moveAppToGroup(app_name, group, sink_input_id)
            return {"status": "ok", "app": app_name, "group": group}

        if path == "/api/apps" and method == "GET":
            return {"apps": bridge.getApps()}

        # ─── Master layer (gaming bus → hardware) ───
        if path == "/api/mixer/master/volume" and method == "POST":
            volume = self._float_param(params, "volume", 1.0, "value")
            bridge.setMasterVolume(max(0.0, min(1.0, volume)))
            return {"status": "ok"}

        if path == "/api/mixer/master/mute" and method == "POST":
            muted = params.get("muted", params.get("mute", "false")).lower() == "true"
            bridge.setMasterMute(muted)
            return {"status": "ok", "muted": muted}

        if path == "/api/mixer/master/stream" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setMasterStream(enabled)
            return {"status": "ok", "enabled": enabled}

        if path == "/api/mixer/channel" and method == "GET":
            channel = params.get("channel", "")
            return bridge.getChannelState(channel)

        if path == "/api/mixer/volume" and method == "POST":
            channel = params.get("channel", "")
            volume = self._float_param(params, "volume", 1.0)
            bridge.setChannelVolume(channel, volume)
            return {"status": "ok"}

        if path == "/api/mixer/stream-volume" and method == "POST":
            channel = params.get("channel", "")
            volume = self._float_param(params, "volume", 1.0)
            bridge.setChannelStreamVolume(channel, volume)
            return {"status": "ok"}

        if path == "/api/mixer/stream" and method == "POST":
            channel = params.get("channel", "")
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setChannelStream(channel, enabled)
            return {"status": "ok"}

        if path == "/api/mixer/mute" and method == "POST":
            channel = params.get("channel", "")
            muted = params.get("muted", "false").lower() == "true"
            bridge.setChannelMute(channel, muted)
            return {"status": "ok"}

        # ─── Mic ───
        if path == "/api/mic/state" and method == "GET":
            return bridge.getMicState()

        # NEW (CAMPAIGN §4, D-2): capture pre-gain — the FIRST DSP stage after
        # the sanitizer. Linear 0..1; wire key is the handler param name `value`.
        if path == "/api/mic/gain" and method == "POST":
            value = self._float_param(params, "value", 1.0)
            bridge.setMicGain(value)
            return {"status": "ok"}

        if path == "/api/mic/processing" and method == "POST":
            enabled = params.get("enabled", "true").lower() == "true"
            bridge.setMicProcessingEnabled(enabled)
            return {"status": "ok", "enabled": enabled}

        if path == "/api/mic/settings" and method == "GET":
            return bridge.getMicSettings()

        if path == "/api/mic/volume" and method == "POST":
            volume = self._float_param(params, "volume", 1.0)
            bridge.setMicVolume(volume)
            return {"status": "ok"}

        if path == "/api/mic/mute" and method == "POST":
            muted = params.get("muted", "false").lower() == "true"
            bridge.setMicMute(muted)
            return {"status": "ok"}

        if path == "/api/mic/monitor" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setMicMonitor(enabled)
            return {"status": "ok"}

        if path == "/api/mic/stream" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setMicStream(enabled)
            return {"status": "ok"}

        # ─── Echo canceller (AEC, NEW opt-in — CAMPAIGN §4/§11.3) ───
        if path == "/api/mic/aec/status" and method == "GET":
            return bridge.getAecStatus()

        if path == "/api/mic/aec/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setAecEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/aec/reference" and method == "POST":
            # PipeWire monitor source name; "" = no reference. Wire key
            # `reference` (the handler param name; a rename would be a no-op).
            reference = params.get("reference", "")
            bridge.setAecReference(reference)
            return {"status": "ok"}

        # ─── DeepVQE AI Denoiser ───
        if path == "/api/mic/deepvqe/status" and method == "GET":
            return bridge.getDeepvqeStatus()

        if path == "/api/mic/deepvqe/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setDeepvqeEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/deepvqe/strength" and method == "POST":
            strength = self._float_param(params, "strength", 0.7)
            bridge.setDeepvqeStrength(strength)
            return {"status": "ok"}

        if path == "/api/mic/deepvqe/tail_preserve" and method == "POST":
            value = self._float_param(params, "value", 0.5)
            bridge.setDeepvqeTailPreserve(value)
            return {"status": "ok"}

        # ─── Gate ───
        if path == "/api/mic/gate/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setGateEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/gate/threshold" and method == "POST":
            value = self._float_param(params, "value", -50)
            bridge.setGateThreshold(value)
            return {"status": "ok"}

        if path == "/api/mic/gate/range" and method == "POST":
            value = self._float_param(params, "value", -25)
            bridge.setGateRange(value)
            return {"status": "ok"}

        if path == "/api/mic/gate/auto_threshold" and method == "POST":
            auto = params.get("auto", "false").lower() == "true"
            bridge.setGateAutoThreshold(auto)
            return {"status": "ok"}

        if path == "/api/mic/gate/offset" and method == "POST":
            value = self._float_param(params, "value", 12)
            bridge.setGateOffset(value)
            return {"status": "ok"}

        # ─── High-pass filter ───
        if path == "/api/mic/hpf/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setHpfEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/hpf/freq" and method == "POST":
            value = self._float_param(params, "value", 90)
            bridge.setHpfFreq(value)
            return {"status": "ok"}

        # ─── Adaptive ambient NR ───
        if path == "/api/mic/ambient_nr/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setAmbientNrEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/ambient_nr/level" and method == "POST":
            value = self._float_param(params, "level", 0.4)
            bridge.setAmbientNrLevel(value)
            return {"status": "ok"}

        # ─── Impact NR (NEW: transient/impulse suppressor — CAMPAIGN §4) ───
        if path == "/api/mic/impact_nr/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setImpactNrEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/impact_nr/aggressiveness" and method == "POST":
            value = self._float_param(params, "value", 0.0)
            bridge.setImpactNrAggressiveness(value)
            return {"status": "ok"}

        # ─── Volume stabilizer (NEW: default mic dynamics stage, D-3) ───
        if path == "/api/mic/vol_stab/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setVolStabEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/vol_stab/level" and method == "POST":
            value = self._float_param(params, "value", 0.0)
            bridge.setVolStabLevel(value)
            return {"status": "ok"}

        # ─── Multiband compressor ───
        if path == "/api/mic/mbcomp/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setMbCompEnabled(enabled)
            return {"status": "ok"}

        # ─── Output limiter ───
        if path == "/api/mic/limiter/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setLimiterEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/limiter/ceiling" and method == "POST":
            value = self._float_param(params, "value", -1.0)
            bridge.setLimiterCeiling(value)
            return {"status": "ok"}

        if path == "/api/mic/gate/attack" and method == "POST":
            value = self._float_param(params, "value", 25)
            bridge.setGateAttack(value)
            return {"status": "ok"}

        if path == "/api/mic/gate/hold" and method == "POST":
            value = self._float_param(params, "value", 300)
            bridge.setGateHold(value)
            return {"status": "ok"}

        if path == "/api/mic/gate/release" and method == "POST":
            value = self._float_param(params, "value", 200)
            bridge.setGateRelease(value)
            return {"status": "ok"}

        # NEW (D-7): close threshold = threshold − hysteresis (dB).
        if path == "/api/mic/gate/hysteresis" and method == "POST":
            value = self._float_param(params, "value", 3.0)
            bridge.setGateHysteresis(value)
            return {"status": "ok"}

        # ─── Compressor ───
        if path == "/api/mic/comp/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setCompEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/comp/threshold" and method == "POST":
            value = self._float_param(params, "value", -20)
            bridge.setCompThreshold(value)
            return {"status": "ok"}

        if path == "/api/mic/comp/ratio" and method == "POST":
            value = self._float_param(params, "value", 3)
            bridge.setCompRatio(value)
            return {"status": "ok"}

        if path == "/api/mic/comp/makeup" and method == "POST":
            value = self._float_param(params, "value", 0)
            bridge.setCompMakeup(value)
            return {"status": "ok"}

        # ─── EQ ───
        if path == "/api/mic/eq/enabled" and method == "POST":
            enabled = params.get("enabled", "false").lower() == "true"
            bridge.setEqEnabled(enabled)
            return {"status": "ok"}

        if path == "/api/mic/eq/band" and method == "POST":
            idx = self._int_param(params, "idx", 0)
            freq = self._float_param(params, "freq", 1000)
            gain = self._float_param(params, "gain", 0)
            q = self._float_param(params, "q", 1.0)
            # EXTENDED (D-6): the filter type rides the query string as `type`
            # (its own handler param name) and defaults to "PeakingEQ" so
            # existing callers keep working unchanged.
            ftype = params.get("type", "PeakingEQ")
            bridge.setEqBand(idx, freq, gain, q, ftype)
            return {"status": "ok"}

        if path == "/api/mic/eq/bands" and method == "GET":
            return {"bands": bridge.getEqBands()}

        # ─── EQ presets (backend slots already exist: main.py save/load/list) ───
        if path == "/api/mic/eq/preset/list" and method == "GET":
            return {"presets": bridge.getEqPresets(),
                    "current": bridge.getCurrentPreset()}

        if path == "/api/mic/eq/preset/save" and method == "POST":
            name = params.get("name", "")
            bridge.saveEqPreset(name)
            return {"status": "ok", "name": name}

        if path == "/api/mic/eq/preset/load" and method == "POST":
            name = params.get("name", "")
            bridge.loadEqPreset(name)
            return {"status": "ok", "name": name}

        # ─── Misc ───
        if path == "/api/status" and method == "GET":
            return {
                "status": "running",
                "version": self._read_version(),
                "sinks": self._live_sink_count(),
                "rate": bridge.getSampleRate(),
            }

        raise Exception(f"Unknown endpoint: {method} {path}")
