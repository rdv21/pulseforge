"""VU meter — peak level monitoring for PipeWire nodes.

Uses pw-cat --record with a unique application.name tag, then
pactl move-source-output to redirect to the correct monitor source.

Processes are tracked by the ProcessManager under category "vu:<sink>".
"""
import subprocess
import threading
import time
import math
import os
import re
import signal
from collections import defaultdict
from typing import Callable

import numpy as np

from . import pipewire_ctl as pw
from . import pwcat
from .process_manager import get_manager


def _linear_to_vu(peak: float) -> float:
    """Convert raw linear peak (0.0-1.0+) to VU display value (0.0-1.0).

    Maps -72dB..0dB → 0.0..1.0 for visual display.
    """
    if peak <= 0.0 or not math.isfinite(peak):
        return 0.0
    db = 20.0 * math.log10(min(peak, 1.0))
    vu = (db + 72.0) / 72.0
    return max(0.0, min(1.0, vu))


def _peak_from_bytes(data: bytes) -> float:
    """Linear peak of raw interleaved float32 bytes (0.0 when empty).

    Zero-copy numpy reduction (PF-perf-3) — the old path unpacked up to 1024
    boxed floats and walked them in a generator.

    Non-finite policy (PF-perf-3 verify nit): a raw ``.monitor`` chunk is not
    sanitized anywhere, so a stray NaN/Inf must not blank the meter. The peak is
    the maximum magnitude over the FINITE samples; 0.0 when none are finite.
    This matches the old ``max()`` intent (a later NaN never displaced the
    running max) and fails safe.
    """
    count = len(data) // 4
    if count == 0:
        return 0.0
    arr = np.frombuffer(data, dtype=np.float32, count=count)
    finite = np.isfinite(arr)
    if not finite.any():
        return 0.0
    return float(np.abs(arr[finite]).max())


class MonitorProcess:
    """A pw-cat monitor process for one sink, redirected via pactl move-source-output.

    Uses the ProcessManager for lifecycle tracking.
    """

    def __init__(self, sink_name: str):
        self._sink_name = sink_name  # e.g. "pulseforge_chat"
        self._monitor_source = f"{sink_name}.monitor"
        self._app_tag = f"pulseforge_vu_{sink_name}"
        self._peak = 0.0
        self._running = False
        self._thread = None
        self._proc = None  # raw Popen for stdout reading

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._proc:
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    self._proc.terminate()
                except Exception:
                    pass
        if self._thread:
            self._thread.join(timeout=2)

    def get_peak(self) -> float:
        return self._peak

    def _run(self):
        """Run pw-cat, redirect it to the monitor source, and read peak levels."""
        try:
            # Start pw-cat directly — we need stdout=PIPE to read audio
            self._proc = subprocess.Popen(
                [
                    "pw-cat", "--record",
                    *pwcat.raw_flags(),  # [] on old PipeWire; header stripped below
                    "--format", "f32",
                    "--rate", "48000",
                    "--channels", "1",
                    "-P", f"application.name={self._app_tag}",
                    "-P", f"node.name={self._app_tag}",
                    "-",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            print(f"  VU: Started monitor for {self._sink_name} (pid={self._proc.pid})")

            # Wait for pw-cat to create its source-output
            time.sleep(1.0)

            # Redirect to monitor source
            redirected = self._redirect_to_monitor()
            if not redirected:
                for _ in range(3):
                    time.sleep(0.5)
                    if self._redirect_to_monitor():
                        redirected = True
                        break
                if not redirected:
                    print(f"  VU: Failed to redirect monitor for {self._sink_name}")

            # Read audio data (runs until process exits)
            self._read_audio()

        except Exception as e:
            print(f"  VU: Monitor error for {self._sink_name}: {e}")
        finally:
            self._running = False

    def _redirect_to_monitor(self) -> bool:
        """Find our pw-cat by app tag and redirect it to the monitor source.

        Matches the EXACT ``application.name``, mirroring
        ``SoundboardChannel._redirect_to_monitor``: a substring test over the
        whole ``source-output`` block can latch onto a DIFFERENT stream and move
        the wrong one, which is one way a meter ends up bound to the mic.
        """
        needle = f'application.name = "{self._app_tag}"'
        try:
            r = subprocess.run(
                ["pactl", "list", "source-outputs"],
                capture_output=True, text=True, timeout=5
            )

            blocks = r.stdout.split("Source Output #")
            for block in blocks[1:]:
                idx = block.split("\n")[0].strip()
                if needle in block:
                    r2 = subprocess.run(
                        ["pactl", "move-source-output", idx, self._monitor_source],
                        capture_output=True, text=True, timeout=5
                    )
                    return r2.returncode == 0
            return False
        except Exception as e:
            # PF-hardening-10: a redirect failure is not fatal (the caller
            # retries), but it must not vanish — it is the usual cause of a
            # permanently silent meter.
            print(f"  VU: redirect failed for {self._sink_name}: {e!r}")
            return False

    def _read_audio(self):
        """Read raw float32 audio from pw-cat stdout and calculate peak."""
        if self._proc is None:
            return

        chunk_size = 1024 * 4  # 1024 float32 samples
        stripper = pwcat.HeaderStripper()  # drop the WAV header on old PipeWire

        while self._running and self._proc.poll() is None:
            try:
                data = self._proc.stdout.read(chunk_size)
                if not data:
                    break
                data = stripper.feed(data)
                if not data:
                    continue
                count = len(data) // 4
                if count > 0:
                    # Zero-copy numpy reduction (PF-perf-3): the old path
                    # unpacked up to 1024 boxed floats and walked them in a
                    # generator, competing with the real-time mic thread for the
                    # GIL. See _peak_from_bytes.
                    self._peak = _linear_to_vu(_peak_from_bytes(data))
            except Exception as e:
                # PF-hardening-10: surface WHY the monitor stopped instead of a
                # silent break, so a dead VU (device unplugged, pipe broken) is
                # diagnosable. Behaviour is unchanged — the loop still exits.
                print(f"  VU: read failed for {self._sink_name}: {e!r}")
                break

    def _fallback_loop(self):
        """Fallback: use wpctl get-volume (reports set volume, not peak)."""
        node_id = pw.get_node_by_name(self._sink_name)
        if node_id is None:
            return

        while self._running:
            try:
                vol = pw.get_volume(node_id)
                muted = pw.is_muted(node_id)
                self._peak = 0.0 if muted else vol
            except Exception:
                pass
            time.sleep(0.1)


class VUMeterPoller:
    """Polls PipeWire for peak levels and calls callbacks at ~30fps."""

    # PF-hardening-10: a callback that raises is logged, but not once per frame
    # (a broken consumer would flood the log at ~30fps). One line per node per
    # this many seconds; the error itself does not stop dispatch to the others.
    _CB_ERR_LOG_INTERVAL = 5.0

    def __init__(self):
        self._callbacks: dict[int, list[Callable[[float], None]]] = defaultdict(list)
        self._monitors: dict[int, MonitorProcess] = {}
        self._running = False
        self._thread: threading.Thread | None = None
        self._interval = 0.033  # ~30fps
        self._start_lock = threading.Lock()
        # Binding watchdog. A monitor is started WITHOUT --target (PulseAudio
        # compat monitor sources cannot be named as a target), then moved with
        # `pactl move-source-output` once, right after startup. Until that lands
        # the stream records the DEFAULT source - and PulseForge sets the default
        # to `pulseforge.mic.processed` - so a lost race leaves a CHANNEL meter
        # reading the MIC for the life of the process. Nothing used to re-check
        # the binding; re-assert it on this cadence so the race self-heals.
        self._verify_interval = 2.0
        self._last_verify = 0.0
        # node_id -> monotonic ts of the last logged callback failure.
        self._cb_err_logged: dict[int, float] = {}

    def add_callback(self, node_id: int, callback: Callable[[float], None]):
        self._callbacks[node_id].append(callback)
        if node_id not in self._monitors:
            self._start_monitor(node_id)

    def remove_callback(self, node_id: int, callback: Callable[[float], None]):
        if node_id in self._callbacks:
            try:
                self._callbacks[node_id].remove(callback)
            except ValueError:
                pass
            if not self._callbacks[node_id]:
                del self._callbacks[node_id]
                if node_id in self._monitors:
                    self._monitors[node_id].stop()
                    del self._monitors[node_id]

    def start(self):
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        for monitor in self._monitors.values():
            monitor.stop()
        self._monitors.clear()
        if self._thread:
            self._thread.join(timeout=2)

    def _start_monitor(self, node_id: int):
        """Start a monitor process for a sink node (non-blocking)."""
        def _start():
            with self._start_lock:
                sink_name = pw.get_sink_name_for_node(node_id)
                if not sink_name:
                    return

                monitor = MonitorProcess(sink_name)
                monitor.start()
                self._monitors[node_id] = monitor

        # Start in background thread so we don't block the poll loop
        t = threading.Thread(target=_start, daemon=True)
        t.start()

    def _poll_loop(self):
        """Dispatch peak values to callbacks at ~30fps."""
        while self._running:
            now = time.monotonic()
            if now - self._last_verify >= self._verify_interval:
                self._last_verify = now
                self._verify_bindings()
            for node_id, monitor in list(self._monitors.items()):
                peak = monitor.get_peak()
                if node_id in self._callbacks:
                    for cb in self._callbacks[node_id]:
                        try:
                            cb(peak)
                        except Exception as e:
                            # PF-hardening-10: never a blanket `pass` — a
                            # raising consumer used to freeze the meter with no
                            # trace. Log (rate-limited per node) and keep
                            # dispatching to the remaining callbacks; poll
                            # cadence is unchanged.
                            self._log_callback_error(node_id, e)
            time.sleep(self._interval)

    def _verify_bindings(self):
        """Re-assert every monitor's binding to its OWN sink's monitor source.

        The startup redirect in ``MonitorProcess._run`` is best-effort: it waits
        1 s, then retries 3x at 0.5 s, and on total failure it logged and kept
        reading anyway. Because nothing re-checked the binding afterwards, a
        meter that lost that race stayed on the wrong source (typically the mic,
        via the default-source window) until the app restarted. This watchdog
        re-points any drifted stream and is a no-op when all bindings are right.
        """
        expected = {m._app_tag: m for m in list(self._monitors.values()) if m}
        if not expected:
            return
        try:
            out = subprocess.run(
                ["pactl", "list", "source-outputs"],
                capture_output=True, text=True, timeout=5
            ).stdout
        except Exception as e:
            print(f"  VU: binding check failed: {e!r}")
            return

        # Source-output's `Source:` field is a numeric id; resolve it to a name.
        names = {}
        try:
            for line in subprocess.run(
                ["pactl", "list", "short", "sources"],
                capture_output=True, text=True, timeout=5
            ).stdout.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2:
                    names[parts[0]] = parts[1]
        except Exception:
            pass

        for block in out.split("Source Output #")[1:]:
            idx = block.split("\n")[0].strip()
            m_tag = re.search(r'application\.name = "([^"]*)"', block)
            if not m_tag:
                continue
            mon = expected.get(m_tag.group(1))
            if mon is None:
                continue
            m_src = re.search(r"\n\tSource: (\S+)", block)
            src = names.get(m_src.group(1), m_src.group(1)) if m_src else ""
            if src == mon._monitor_source:
                continue
            r2 = subprocess.run(
                ["pactl", "move-source-output", idx, mon._monitor_source],
                capture_output=True, text=True, timeout=5
            )
            if r2.returncode == 0:
                print(f"  VU: re-bound {mon._app_tag} -> {mon._monitor_source} (was {src})")
            else:
                print(f"  VU: re-bind failed for {mon._app_tag}: {r2.stderr.strip()}")

    def _log_callback_error(self, node_id: int, exc: Exception):
        """Log a callback failure for ``node_id``, at most once per interval."""
        now = time.monotonic()
        last = self._cb_err_logged.get(node_id, 0.0)
        if now - last < self._CB_ERR_LOG_INTERVAL:
            return
        self._cb_err_logged[node_id] = now
        print(f"  VU: callback failed for node {node_id}: {exc!r}")


# Global instance
_poller: VUMeterPoller | None = None


def get_poller() -> VUMeterPoller:
    global _poller
    if _poller is None:
        _poller = VUMeterPoller()
    return _poller
