"""Acoustic Echo Canceller (AEC) for the native mic chain.

Sonar's capture graph runs an adaptive-filter echo canceller first
(``aec_stage`` → ``Ape::SBP::Aec``), using a *render reference* device as the
far-end signal. On Linux/PipeWire the analogue of that reference is a **monitor
source** — the loopback of the sink the user is hearing — captured with
``pw-cat --record``.

This module implements a block **NLMS** adaptive filter:

  * ``process(block)`` reads its own reference capture (never blocking the mic
    loop — a background thread drains the reference ``pw-cat`` into a ring
    buffer, and ``process`` does a non-blocking read of whatever is available).
  * The reference is aligned to the mic block by delaying it into the adaptive
    filter's tap line; the filter subtracts the estimated echo from the mic
    block.
  * A simple double-talk / divergence guard freezes adaptation when the near-end
    (mic) energy is high relative to the reference energy, so the filter does
    not adapt away the talker.
  * ``available()`` is False and ``process`` is passthrough when disabled, when
    no reference is configured, or when the reference capture is not running.

Off by default (``mic.aec.enabled`` = False). It must never block the mic loop.
"""
from __future__ import annotations

import subprocess
import threading
from typing import Optional

import numpy as np

from . import pwcat

SAMPLE_RATE = 48000
BLOCK = 480          # one native chain block (10 ms)
CHANNELS = 1

# NLMS filter geometry. 2048 taps ≈ 42 ms of echo tail at 48 kHz — enough for
# a speaker→mic path in a typical room. Block size for the update equals the
# chain block (480), computed internally in 480-sample chunks.
_TAPS = 2048
_MU = 0.25           # NLMS step size (0..2); conservative to stay stable
_EPS = 1e-6          # regularisation to avoid divide-by-zero on silence


class AecProcessor:
    """NLMS acoustic echo canceller with a PipeWire monitor-source reference.

    Interface matches the chain's processor protocol (see CAMPAIGN.md §11.2):
    ``set_enabled``, ``set_reference``, ``process``, ``reset``, ``available``.
    """

    def __init__(self, enabled: bool = False, reference: str = "",
                 sample_rate: int = SAMPLE_RATE, taps: int = _TAPS,
                 mu: float = _MU):
        self._enabled = bool(enabled)
        self._reference = str(reference or "")
        self._sr = int(sample_rate)
        self._taps = int(max(BLOCK, taps))
        self._mu = float(np.clip(mu, 1e-4, 1.0))

        # Adaptive filter coefficient buffer + scratch.
        self._w = np.zeros(self._taps, dtype=np.float64)
        # Circular reference history (newest sample last) — kept as a plain
        # linear buffer that we roll forward each processed chunk.
        self._ref_hist = np.zeros(self._taps, dtype=np.float64)
        # Reused regressor matrix (BLOCK x taps). Building it once per block and
        # reusing it for BOTH the echo estimate and the NLMS update avoids
        # allocating a fresh ~7.9 MB matrix twice per 10 ms block on the audio
        # thread (which was ~78 MB/s of churn). Sized for the chain block; a
        # larger n falls back to a one-off allocation.
        self._X_buf = np.empty((BLOCK, self._taps), dtype=np.float64)
        # Ring buffer filled by the capture thread (float32 samples).
        self._ring = np.zeros(self._sr, dtype=np.float32)   # 1 s of reference
        self._ring_write = 0
        self._ring_count = 0
        self._ring_lock = threading.Lock()

        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._error: Optional[str] = None

        if self._enabled and self._reference:
            self._start_capture()

    # ─── lifecycle ────────────────────────────────────────────────

    def _start_capture(self):
        if self._running or not self._reference:
            return
        try:
            cmd = [
                "pw-cat", "--record",
                *pwcat.raw_flags(),
                "--format", "f32",
                "--rate", str(self._sr),
                "--channels", str(CHANNELS),
                "--latency", str(BLOCK),
                "-P", "application.name=pulseforge-aec-ref",
                "-P", "node.name=pulseforge-aec-ref",
                "--target", self._reference,
                "-",
            ]
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._running = True
            self._thread = threading.Thread(target=self._capture_loop, daemon=True)
            self._thread.start()
        except Exception as e:  # pragma: no cover - env dependent
            self._error = f"reference capture failed: {e}"
            self._proc = None
            self._running = False

    def _stop_capture(self):
        self._running = False
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                if proc.stdout:
                    proc.stdout.close()
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        th, self._thread = self._thread, None
        if th is not None:
            th.join(timeout=1.0)

    def _capture_loop(self):
        """Drain the reference pw-cat into the ring buffer. Never raises."""
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        stripper = pwcat.HeaderStripper()
        block_bytes = BLOCK * CHANNELS * 4
        try:
            while self._running and proc.poll() is None:
                data = proc.stdout.read(block_bytes)
                if not data:
                    break
                data = stripper.feed(data)
                if not data or len(data) < block_bytes:
                    continue
                samples = np.frombuffer(data[:block_bytes], dtype=np.float32)
                with self._ring_lock:
                    n = len(samples)
                    end = self._ring_write + n
                    if end <= len(self._ring):
                        self._ring[self._ring_write:end] = samples
                    else:
                        first = len(self._ring) - self._ring_write
                        self._ring[self._ring_write:] = samples[:first]
                        self._ring[:end - len(self._ring)] = samples[first:]
                    self._ring_write = end % len(self._ring)
                    self._ring_count = min(self._ring_count + n, len(self._ring))
        except Exception:
            pass
        finally:
            if self._running:
                self._error = "reference capture ended"

    # ─── reference plumbing ───────────────────────────────────────

    def _read_reference(self, n: int) -> Optional[np.ndarray]:
        """Pull the most recent ``n`` reference samples, or None if too few."""
        with self._ring_lock:
            if self._ring_count < n:
                return None
            start = (self._ring_write - n) % len(self._ring)
            if start + n <= len(self._ring):
                out = self._ring[start:start + n].copy()
            else:
                first = len(self._ring) - start
                out = np.empty(n, dtype=np.float32)
                out[:first] = self._ring[start:]
                out[first:] = self._ring[:n - first]
        return out

    # ─── parameter / protocol API ─────────────────────────────────

    def set_enabled(self, enabled: bool):
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled
        if enabled and self._reference:
            self._start_capture()
        elif not enabled:
            self._stop_capture()

    def set_reference(self, reference: str):
        reference = str(reference or "")
        if reference == self._reference:
            return
        self._reference = reference
        # Restart capture bound to the new reference; only when enabled.
        self._stop_capture()
        self.reset()
        if self._enabled and reference:
            self._start_capture()

    def reset(self):
        """Clear the adaptive filter and history (keeps the capture running)."""
        self._w[:] = 0.0
        self._ref_hist[:] = 0.0
        with self._ring_lock:
            self._ring[:] = 0.0
            self._ring_write = 0
            self._ring_count = 0

    def set_params(self, **kw) -> None:
        if "enabled" in kw and kw["enabled"] is not None:
            self.set_enabled(kw["enabled"])
        if "reference" in kw and kw["reference"] is not None:
            self.set_reference(kw["reference"])
        if "mu" in kw and kw["mu"] is not None:
            self._mu = float(np.clip(kw["mu"], 1e-4, 1.0))

    # ─── status ───────────────────────────────────────────────────

    def available(self) -> bool:
        """True only when enabled, a reference is set, and capture is live."""
        if not self._enabled or not self._reference:
            return False
        proc = self._proc
        return bool(self._running and proc is not None and proc.poll() is None)

    @property
    def error(self) -> Optional[str]:
        return self._error

    # ─── processing ───────────────────────────────────────────────

    def process(self, block: np.ndarray) -> np.ndarray:
        """Cancel the reference echo from one mic block.

        Passthrough whenever the canceller cannot run. Never blocks: the
        reference read is a non-blocking pull from the capture thread's ring
        buffer, and a missing/short reference simply skips this block.
        """
        if block.ndim > 1:
            block = block[:, 0]
        if not self.available():
            return block
        if not np.all(np.isfinite(block)):
            block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)

        n = len(block)
        if n == 0 or n > self._taps:
            return block
        ref = self._read_reference(n)
        if ref is None:
            # Not enough reference yet — pass through but keep rolling history
            # so alignment isn't lost once data arrives.
            return block

        # Roll the tap line: drop oldest n, append newest n reference samples.
        self._ref_hist[:-n] = self._ref_hist[n:]
        self._ref_hist[-n:] = ref
        x = self._ref_hist.copy()   # taps-order: oldest → newest
        d = block.astype(np.float64)

        # Build the regressor ONCE and reuse it for both the echo estimate and
        # the NLMS update (see _X_buf note in __init__).
        X = self._regressor(x, n, out=self._X_buf if n <= BLOCK else None)
        y = X @ self._w

        x_energy = float(np.dot(x[-n:], x[-n:])) + _EPS
        d_energy = float(np.dot(d, d))
        # Guard: if the mic is much louder than the reference, the "echo" is
        # actually the talker — freeze adaptation for this block (double-talk).
        r_d = np.sqrt(d_energy) + 1e-9
        r_x = np.sqrt(x_energy) + 1e-9
        if r_d <= 4.0 * r_x:  # echo-dominated enough to adapt
            e = d - y
            norm = float(np.sum(X * X)) + _EPS
            self._w += (self._mu / norm) * (X.T @ e)
            if not np.all(np.isfinite(self._w)):
                self._w[:] = 0.0

        err = d - y
        out = err.astype(np.float32)
        if not np.all(np.isfinite(out)):
            out = np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
        return out

    def _regressor(self, x: np.ndarray, n: int, out: Optional[np.ndarray] = None) -> np.ndarray:
        """Build the (n × taps) regressor matrix for this block.

        Row ``k`` is the reversed reference window that predicts mic sample
        ``k`` — i.e. ``[x[base], x[base-1], …, x[base-taps+1]]`` where
        ``base = len(x) - n + k``. Windows that reach before the available
        history are zero-padded on the oldest side (a causal FIR).

        ``out`` (optional, shape ``(>=n, taps)``) is filled in place and its
        first ``n`` rows returned, so a steady-state caller can reuse one buffer
        instead of allocating per block.
        """
        m = len(x)
        # Pad the oldest side so every row has exactly `taps` history samples.
        pad = np.zeros(self._taps, dtype=np.float64)
        xx = np.concatenate([pad, x])
        m2 = m + self._taps
        if out is None or out.shape[0] < n or out.shape[1] != self._taps:
            out = np.empty((n, self._taps), dtype=np.float64)
        X = out[:n]
        for k in range(n):
            end = m2 - n + k                # index of x[base] in the padded array
            X[k] = xx[end - self._taps + 1:end + 1][::-1]
        return X

    def _filter_block(self, x: np.ndarray, n: int) -> np.ndarray:
        """Estimate the echo for the newest ``n`` samples of history ``x``."""
        X = self._regressor(x, n)
        return X @ self._w

    def _nlms_update(self, x: np.ndarray, d: np.ndarray, n: int, y: np.ndarray):
        """One block NLMS coefficient update from this block's error."""
        e = d - y
        X = self._regressor(x, n)
        norm = float(np.sum(X * X)) + _EPS
        self._w += (self._mu / norm) * (X.T @ e)
        if not np.all(np.isfinite(self._w)):
            self._w[:] = 0.0

    def destroy(self):
        """Stop the reference capture (mirrors DeepVQE.destroy)."""
        self._stop_capture()
        self.reset()


# Backwards-name alias for a child/companion module using ``Aec``.
Aec = AecProcessor
