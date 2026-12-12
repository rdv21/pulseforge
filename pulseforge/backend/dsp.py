"""DSP processors for native Python mic processing.

Implemented from scratch with numpy — no scipy dependency.

Processors:
  - Gate: threshold-based expander with attack/release (manual or auto-threshold)
  - EQ: 8-band peaking biquad filter
  - Compressor: feed-forward compressor with attack/release
  - Limiter: output peak limiter with ceiling
  - AmbientNoiseReduction: adaptive FFT spectral-subtraction NR
  - MultibandCompressor: Linkwitz-Riley crossover multiband compressor

All processors operate on numpy float32 arrays (mono or stereo).
Sample rate: 48000 Hz.
"""
import numpy as np
import ctypes
import ctypes.util
import subprocess
import os
from pathlib import Path

SAMPLE_RATE = 48000


def _db_to_linear(db: float) -> float:
    return 10.0 ** (db / 20.0)


def _linear_to_db(lin: float) -> float:
    return 20.0 * np.log10(max(lin, 1e-10))


def _sanitize_block(block: np.ndarray) -> np.ndarray:
    """Return a float32 copy with non-finite input replaced by 0.

    Finite values (however large) are preserved untouched — only NaN/Inf are
    neutralised, so bit-exact pass-through paths are unaffected. Envelope/RMS
    math that could overflow on huge finite input is computed in float64 and
    guarded at the call site instead.
    """
    if not np.all(np.isfinite(block)):
        return np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
    return block


# ─── Gate ──────────────────────────────────────────────────────────

class GateProcessor:
    """Block-level gate with smooth gain ramping.

    Computes one decision per block (480 samples = 10ms) and smoothly
    ramps gain between blocks. Much faster than per-sample processing
    and avoids choppy artifacts from Python loop overhead.
    """

    def __init__(self, threshold_db: float = -35.0, enabled: bool = True,
                 attack_ms: float = 25.0, hold_ms: float = 300.0, release_ms: float = 200.0,
                 range_db: float = -25.0, auto_threshold: bool = False, offset_db: float = 3.0,
                 hysteresis_db: float = 3.0):
        # RMS-based detection: speech RMS is ~12dB below peak, so lower
        # the RMS threshold by 12dB to match the same perceptual opening point.
        self._rms_offset_db = -12.0
        self._threshold_db = threshold_db
        self.threshold = _db_to_linear(threshold_db + self._rms_offset_db)
        # Hysteresis (D-7): a SEPARATE close threshold = open threshold - hyst.
        # Without it a signal hovering on the threshold flips open/closed every
        # block (chatter); with it the gate stays open until the level drops a
        # further hysteresis_db below the open point.
        self._hysteresis_db = float(hysteresis_db)
        self._close_threshold = _db_to_linear(
            threshold_db + self._rms_offset_db - float(hysteresis_db))
        self._gate_open = False
        self.enabled = enabled
        # Auto-threshold: track the noise floor and open at
        # floor + offset, so the gate adapts to the room/mic without manual tuning.
        self._auto_threshold = auto_threshold
        self._offset_db = offset_db
        self._floor_db = -80.0
        # Range: how much the gate attenuates when closed.
        # -25dB = strong attenuation but not dead silence (natural breath ambience)
        # 0.0 = complete cutoff (unnatural, causes abrupt fadeouts)
        self.range = _db_to_linear(range_db)  # e.g. -25dB → ~0.056
        self._range_db = range_db
        self._attack_ms = attack_ms
        self._hold_ms = hold_ms
        self._release_ms = release_ms
        self._attack_samples = max(1, int(attack_ms * 0.001 * SAMPLE_RATE))
        self._hold_samples = int(hold_ms * 0.001 * SAMPLE_RATE)
        self._release_samples = max(1, int(release_ms * 0.001 * SAMPLE_RATE))
        self._gain = self.range  # start gated (at range, not 0)
        self._target_gain = self.range
        self._hold_counter = 0
        self._ramp_per_sample = 0.0  # how much gain changes per sample
        # Pre-allocated buffers — reused across process() calls
        self._gain_curve = np.empty(480, dtype=np.float32)
        self._indices = np.arange(480, dtype=np.float32)

    def _recompute_thresholds(self):
        """Recompute the open/close thresholds from the current params."""
        if self._auto_threshold:
            open_db = self._floor_db + self._offset_db + self._rms_offset_db
        else:
            open_db = self._threshold_db + self._rms_offset_db
        self.threshold = _db_to_linear(open_db)
        self._close_threshold = _db_to_linear(open_db - self._hysteresis_db)

    def set_threshold(self, threshold_db: float):
        self._threshold_db = threshold_db
        self._recompute_thresholds()

    def set_hysteresis(self, hysteresis_db: float):
        """Close-threshold offset below the open threshold (dB, >=0)."""
        self._hysteresis_db = max(0.0, float(hysteresis_db))
        self._recompute_thresholds()

    def set_auto_threshold(self, auto: bool):
        """Enable adaptive noise-floor tracking (threshold = floor + offset)."""
        self._auto_threshold = bool(auto)
        self._recompute_thresholds()

    def set_offset_db(self, offset_db: float):
        """How far above the tracked noise floor the gate opens (dB)."""
        self._offset_db = float(offset_db)
        self._recompute_thresholds()

    def _update_auto_threshold(self, rms: float):
        """Track the noise floor with fast-down / slow-up asymmetry."""
        rms_db = 20.0 * np.log10(max(rms, 1e-9))
        if rms_db < self._floor_db:
            # signal is quieter than the floor — track down quickly
            self._floor_db += 0.5 * (rms_db - self._floor_db)
        else:
            # signal is louder — let the floor creep up slowly
            self._floor_db += 0.003 * (rms_db - self._floor_db)
        self._floor_db = max(-100.0, min(0.0, self._floor_db))
        self._recompute_thresholds()

    def set_enabled(self, enabled: bool):
        self.enabled = enabled

    def set_range(self, range_db: float):
        """Set gate floor — how much attenuation when closed (dB below unity)."""
        self._range_db = range_db
        self.range = _db_to_linear(range_db)
        # If currently gated, update current gain to new floor
        if self._target_gain <= self.range * 1.1:
            self._gain = self.range

    def set_attack(self, attack_ms: float):
        self._attack_ms = attack_ms
        self._attack_samples = max(1, int(attack_ms * 0.001 * SAMPLE_RATE))

    def set_hold(self, hold_ms: float):
        self._hold_ms = hold_ms
        self._hold_samples = int(hold_ms * 0.001 * SAMPLE_RATE)

    def set_release(self, release_ms: float):
        self._release_ms = release_ms
        self._release_samples = max(1, int(release_ms * 0.001 * SAMPLE_RATE))

    def reset(self):
        """Clear envelope/hold state (the filter gains, floor tracker)."""
        self._gain = self.range
        self._target_gain = self.range
        self._hold_counter = 0
        self._gate_open = False
        self._floor_db = -80.0
        self._recompute_thresholds()

    def set_params(self, **kw) -> None:
        """Live parameter updates (clipped/validated inside)."""
        if "threshold" in kw and kw["threshold"] is not None:
            self.set_threshold(float(np.clip(kw["threshold"], -60.0, -10.0)))
        if "hysteresis" in kw and kw["hysteresis"] is not None:
            self.set_hysteresis(kw["hysteresis"])
        if "range" in kw and kw["range"] is not None:
            self.set_range(kw["range"])
        if "attack" in kw and kw["attack"] is not None:
            self.set_attack(kw["attack"])
        if "hold" in kw and kw["hold"] is not None:
            self.set_hold(kw["hold"])
        if "release" in kw and kw["release"] is not None:
            self.set_release(kw["release"])
        if "auto_threshold" in kw and kw["auto_threshold"] is not None:
            self.set_auto_threshold(kw["auto_threshold"])
        if "offset" in kw and kw["offset"] is not None:
            self.set_offset_db(kw["offset"])
        if "enabled" in kw and kw["enabled"] is not None:
            self.set_enabled(kw["enabled"])

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.enabled:
            return block

        # Never let non-finite input poison the detector state (envelope, hold,
        # auto floor).
        block = _sanitize_block(block)

        # Block-level RMS detection (more robust than peak for gate decisions).
        # Computed in float64: squaring a huge finite block in float32 would
        # overflow to inf and poison the state.
        x64 = block.astype(np.float64)
        rms = float(np.sqrt(np.mean(x64 * x64)))
        if not np.isfinite(rms):
            rms = 0.0
        peak = float(np.max(np.abs(x64)))

        if self._auto_threshold:
            self._update_auto_threshold(rms)

        # Gate state machine — RMS-based with true hysteresis + hold timer.
        # Open when the level crosses the open threshold; once open, STAY open
        # while the level is at or above the close threshold (open − hysteresis),
        # regardless of the hold timer. The hold timer only delays closing when
        # the level has ALREADY dropped below the close threshold, so brief dips
        # below close do not chatter the gate. (D-7: "stay open until the level
        # drops a further hysteresis_db below the open point".)
        if rms > self.threshold:
            self._gate_open = True
            self._target_gain = 1.0
            self._hold_counter = self._hold_samples
        elif not self._gate_open:
            # Never opened — stay closed.
            self._target_gain = self.range
            self._hold_counter = 0
        elif rms > self._close_threshold:
            # Open and inside the hysteresis band — hold open; the level has
            # not fallen below the close point, so hysteresis keeps it open.
            self._target_gain = 1.0
            self._hold_counter = self._hold_samples
        elif self._hold_counter > 0:
            # Below the close threshold but still within the hold window —
            # keep the gate open for the remaining hold time.
            self._hold_counter -= len(block)
        else:
            # Below close and hold expired — close.
            self._gate_open = False
            self._target_gain = self.range
        # Choose ramp speed based on direction (open vs close)
        if self._target_gain > self._gain:
            # Opening — use attack time
            ramp_len = self._attack_samples
        else:
            # Closing — use release time
            ramp_len = self._release_samples

        # Linear ramp from current gain to target over ramp_len samples
        block_len = len(block)
        # Ensure pre-allocated buffers are large enough
        if block_len > len(self._gain_curve):
            self._gain_curve = np.empty(block_len, dtype=np.float32)
            self._indices = np.arange(block_len, dtype=np.float32)
        gc = self._gain_curve[:block_len]
        if ramp_len <= 1:
            self._gain = self._target_gain
            gc.fill(self._gain)
        else:
            # Compute per-sample gain using linear interpolation (in-place on pre-alloc'd buffer)
            start_gain = self._gain
            delta = (self._target_gain - start_gain) / ramp_len
            # Generate ramp using pre-allocated indices
            idx = self._indices[:block_len]
            np.multiply(delta, idx, out=gc)
            gc += start_gain
            # Clamp to target if we've reached it within this block
            if delta > 0:
                np.minimum(gc, self._target_gain, out=gc)
            else:
                np.maximum(gc, self._target_gain, out=gc)
            # Update _gain to where we end up after this block
            self._gain = float(gc[-1])

        if not np.isfinite(self._gain):
            self._gain = 1.0

        # block * gc creates a NEW array (numpy binary op) — safe to return
        # Reshape gc for broadcasting: (block_len,) -> (block_len, 1) for stereo
        if block.ndim == 2:
            return block * gc[:, np.newaxis]
        return block * gc


# ─── Biquad Peaking Filter (for EQ) ────────────────────────────────

class EMIFilter:
    """FFT-based notch filter for USB EMI / electrical interference.

    Removes tonal noise at a fundamental frequency and its harmonics
    using frequency-domain zeroing. One FFT per block — much faster
    than cascaded per-sample biquad notch filters.

    Block size = 480 at 48kHz -> bin width = 100Hz.
    240Hz falls near bin 2-3 -> zero both +/- 1 bin.
    """

    def __init__(self, fundamental_hz=240.0, num_harmonics=2, bin_radius=1, sample_rate=48000, block_size=480):
        self.enabled = True
        self._block_size = block_size
        bin_hz = sample_rate / block_size
        self._zero_bins = set()
        for h in range(1, num_harmonics + 1):
            center = round(fundamental_hz * h / bin_hz)
            for b in range(center - bin_radius, center + bin_radius + 1):
                if 0 < b < block_size // 2:
                    self._zero_bins.add(b)

    def set_enabled(self, enabled):
        self.enabled = enabled

    def process(self, block):
        if not self.enabled or len(block) != self._block_size:
            return block
        spectrum = np.fft.rfft(block.astype(np.float64))
        for b in self._zero_bins:
            spectrum[b] = 0.0
        out = np.fft.irfft(spectrum, n=self._block_size)
        return out.astype(np.float32)


class BiquadNotch:
    """Second-order notch (band-stop) biquad filter.

    Removes a narrow frequency band — ideal for tonal noise
    (coil whine, USB EMI, mains hum harmonics) without affecting
    surrounding frequencies. Higher Q = narrower notch.
    """

    def __init__(self, freq: float, q: float = 15.0, sample_rate: int = SAMPLE_RATE):
        self._set_params(freq, q, sample_rate)
        self._x1l = self._x2l = self._y1l = self._y2l = 0.0

    def _set_params(self, freq: float, q: float, sr: int):
        w0 = 2.0 * np.pi * freq / sr
        cos_w0 = np.cos(w0)
        sin_w0 = np.sin(w0)
        alpha = sin_w0 / (2.0 * max(q, 0.1))

        b0 = 1.0
        b1 = -2.0 * cos_w0
        b2 = 1.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha

        self._b0 = np.float32(b0 / a0)
        self._b1 = np.float32(b1 / a0)
        self._b2 = np.float32(b2 / a0)
        self._a1 = np.float32(a1 / a0)
        self._a2 = np.float32(a2 / a0)

    def set_freq(self, freq: float, q: float = 15.0):
        self._set_params(freq, q, SAMPLE_RATE)

    def _process_channel(self, block: np.ndarray, state: tuple) -> tuple:
        b0, b1, b2 = self._b0, self._b1, self._b2
        a1, a2 = self._a1, self._a2
        x1, x2, y1, y2 = state

        ff = b0 * block.copy()
        ff[1:] += b1 * block[:-1]
        if len(block) > 1:
            ff[2:] += b2 * block[:-2]
        ff[0] += b1 * x1 + b2 * x2
        if len(block) > 1:
            ff[1] += b2 * x1

        out = np.empty_like(block)
        for i in range(len(block)):
            y = ff[i] - a1 * y1 - a2 * y2
            out[i] = y
            y2 = y1
            y1 = y

        return out, (block[-1] if len(block) > 0 else x1,
                     block[-2] if len(block) > 1 else x1,
                     float(out[-1]) if len(out) > 0 else y1,
                     float(out[-2]) if len(out) > 1 else y2)

    def process(self, block: np.ndarray) -> np.ndarray:
        if block.ndim == 1:
            out, (self._x1l, self._x2l, self._y1l, self._y2l) = \
                self._process_channel(block, (self._x1l, self._x2l, self._y1l, self._y2l))
            return out
        out_l, (self._x1l, self._x2l, self._y1l, self._y2l) = \
            self._process_channel(block[:, 0], (self._x1l, self._x2l, self._y1l, self._y2l))
        return out_l


class NotchFilterChain:
    """Cascaded biquad notch filters for removing multiple tonal noise frequencies.

    Each notch targets a specific frequency with configurable Q.
    Processes mono blocks; stereo is squeezed to mono.
    """

    def __init__(self, freqs: list[float] = None, q: float = 15.0,
                 sample_rate: int = SAMPLE_RATE, block_size: int = 480):
        self.enabled = True
        self._filters: list[BiquadNotch] = []
        self._freqs = freqs or []
        self._q = q
        self._sample_rate = sample_rate
        self._block_size = block_size
        for f in self._freqs:
            self._filters.append(BiquadNotch(f, q, sample_rate))

    def set_frequencies(self, freqs: list[float], q: float = 15.0):
        """Replace all notch frequencies."""
        self._freqs = freqs
        self._q = q
        self._filters = [BiquadNotch(f, q, self._sample_rate) for f in freqs]

    def set_enabled(self, enabled: bool):
        self.enabled = enabled

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.enabled or not self._filters:
            return block
        if block.ndim == 2:
            block = block.mean(axis=1)
        for f in self._filters:
            block = f.process(block)
        return block


class BiquadHighPass:
    """Second-order high-pass biquad filter for rumble/cable noise removal.

    Uses Direct Form I with vectorized feed-forward.
    """

    def __init__(self, freq: float, q: float = 0.707, sample_rate: int = SAMPLE_RATE):
        self._set_params(freq, q, sample_rate)
        self._x1l = self._x2l = self._y1l = self._y2l = 0.0

    def _set_params(self, freq: float, q: float, sr: int):
        w0 = 2.0 * np.pi * freq / sr
        cos_w0 = np.cos(w0)
        sin_w0 = np.sin(w0)
        alpha = sin_w0 / (2.0 * max(q, 0.1))

        b0 = (1 + cos_w0) / 2
        b1 = -(1 + cos_w0)
        b2 = (1 + cos_w0) / 2
        a0 = 1 + alpha
        a1 = -2 * cos_w0
        a2 = 1 - alpha

        self._b0 = np.float32(b0/a0)
        self._b1 = np.float32(b1/a0)
        self._b2 = np.float32(b2/a0)
        self._a1 = np.float32(a1/a0)
        self._a2 = np.float32(a2/a0)

    def set_freq(self, freq: float, q: float = 0.707):
        self._set_params(freq, q, SAMPLE_RATE)

    def _process_channel(self, block: np.ndarray, state: tuple) -> tuple:
        b0, b1, b2 = self._b0, self._b1, self._b2
        a1, a2 = self._a1, self._a2
        x1, x2, y1, y2 = state

        ff = b0 * block.copy()
        ff[1:] += b1 * block[:-1]
        if len(block) > 1:
            ff[2:] += b2 * block[:-2]
        ff[0] += b1 * x1 + b2 * x2
        if len(block) > 1:
            ff[1] += b2 * x1

        out = np.empty_like(block)
        for i in range(len(block)):
            y = ff[i] - a1 * y1 - a2 * y2
            out[i] = y
            y2 = y1
            y1 = y

        return out, (block[-1] if len(block) > 0 else x1,
                     block[-2] if len(block) > 1 else x1,
                     float(out[-1]) if len(out) > 0 else y1,
                     float(out[-2]) if len(out) > 1 else y2)

    def process(self, block: np.ndarray) -> np.ndarray:
        if block.ndim == 1:
            out, (self._x1l, self._x2l, self._y1l, self._y2l) = \
                self._process_channel(block, (self._x1l, self._x2l, self._y1l, self._y2l))
            return out
        out_l, (self._x1l, self._x2l, self._y1l, self._y2l) = \
            self._process_channel(block[:, 0], (self._x1l, self._x2l, self._y1l, self._y2l))
        return out_l  # mono only for now


class BiquadPeak:
    """Single peaking biquad filter (Direct Form I).

    Uses numpy vectorized processing for the feed-forward part (b coefficients)
    and a tight Python loop only for the recursive part (a coefficients).
    This is ~5-10x faster than full per-sample Python for 480-sample blocks.
    """

    def __init__(self, freq: float, gain_db: float, q: float, sample_rate: int = SAMPLE_RATE):
        self._set_params(freq, gain_db, q, sample_rate)
        self._x1l = self._x2l = self._y1l = self._y2l = 0.0
        self._x1r = self._x2r = self._y1r = self._y2r = 0.0
        # Pre-allocated work buffers — reused across process() calls to reduce allocation churn
        self._ff_buf = np.empty(480, dtype=np.float32)
        self._out_buf = np.empty(480, dtype=np.float32)

    def _set_params(self, freq: float, gain_db: float, q: float, sr: int):
        w0 = 2.0 * np.pi * freq / sr
        cos_w0 = np.cos(w0)
        sin_w0 = np.sin(w0)
        A = 10.0 ** (gain_db / 40.0)
        alpha = sin_w0 / (2.0 * max(q, 0.1))

        b0 = 1.0 + alpha * A
        b1 = -2.0 * cos_w0
        b2 = 1.0 - alpha * A
        a0 = 1.0 + alpha / A
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha / A

        self._b0 = np.float32(b0/a0)
        self._b1 = np.float32(b1/a0)
        self._b2 = np.float32(b2/a0)
        self._a1 = np.float32(a1/a0)
        self._a2 = np.float32(a2/a0)
        # PF-perf-1: a peaking biquad whose float32 numerator and denominator are
        # bit-equal is the identity filter (H(z) == 1 exactly, not merely close).
        # This is true precisely when A == 1.0, i.e. gain_db == 0 dB (including
        # -0.0 and values so small 10**(g/40) rounds to 1.0). Detect it from the
        # actual coefficients rather than a gain epsilon so the skip is exact.
        self._unity = bool(
            self._b0 == 1.0 and self._b1 == self._a1 and self._b2 == self._a2)

    def set_params(self, freq: float, gain_db: float, q: float):
        self._set_params(freq, gain_db, q, SAMPLE_RATE)
        # Don't reset state — allows smooth parameter changes

    def _process_channel(self, block: np.ndarray, state: tuple) -> tuple:
        """Process a 1D block with given state. Returns (output, new_state)."""
        b0, b1, b2 = self._b0, self._b1, self._b2
        a1, a2 = self._a1, self._a2
        x1, x2, y1, y2 = state
        blen = len(block)

        # PF-perf-1: identity band (gain_db == 0 dB). When the float32 numerator
        # bit-equals the denominator, H(z) == 1 mathematically, so returning the
        # block is the correct pass-through. The LEGACY recursion is not bit-exact
        # identity, though: its two near-cancelling terms leave a small,
        # non-accumulating float32 residual. Worse, after a non-unity -> unity
        # gain change the delay line still holds the previous boosted filter's
        # output (x1 != y1), which the legacy recursion rings out over a block or
        # two — bypassing then would DROP that ring-out (an audible click).
        #
        # So bypass ONLY while the delay line is already consistent
        # (x1 == y1 and x2 == y2): then y[n] tracks x[n] and the state stays
        # consistent, so the skip differs from the legacy recursion only by the
        # removed residual it also has in steady state. When the state is
        # inconsistent we fall through and run the legacy recursion for this
        # block, reproducing its ring-out bit-for-bit. Net effect: 0 recursive
        # loops for the steady flat-EQ default, and no gain-change click.
        if self._unity and x1 == y1 and x2 == y2:
            if blen > 0:
                x1n = block[-1]
                y1n = float(block[-1])
            else:
                x1n, y1n = x1, y1
            if blen > 1:
                x2n = block[-2]
                y2n = float(block[-2])
            else:
                x2n, y2n = x1, y2
            return block, (x1n, x2n, y1n, y2n)

        # Ensure pre-allocated buffers are large enough (normally always 480)
        if blen > len(self._ff_buf):
            self._ff_buf = np.empty(blen, dtype=np.float32)
            self._out_buf = np.empty(blen, dtype=np.float32)

        # Vectorized feed-forward: b0*x[n] + b1*x[n-1] + b2*x[n-2]
        # Write into pre-allocated buffer instead of creating new array
        ff = self._ff_buf[:blen]
        np.multiply(block, b0, out=ff)
        ff[1:] += b1 * block[:-1]
        if blen > 1:
            ff[2:] += b2 * block[:-2]
        # Fix first two samples with saved state
        ff[0] += b1 * x1 + b2 * x2
        if blen > 1:
            ff[1] += b2 * x1

        # Recursive feedback (must be sequential — IIR)
        out = self._out_buf[:blen]
        for i in range(blen):
            y = ff[i] - a1 * y1 - a2 * y2
            out[i] = y
            y2 = y1
            y1 = y

        return out, (block[-1] if len(block) > 0 else x1,
                     block[-2] if len(block) > 1 else x1,
                     float(out[-1]) if len(out) > 0 else y1,
                     float(out[-2]) if len(out) > 1 else y2)

    def process(self, block: np.ndarray) -> np.ndarray:
        """Process audio block. Handles 1D (mono) or 2D (N, 2) stereo."""
        if block.ndim == 1:
            out, (self._x1l, self._x2l, self._y1l, self._y2l) = \
                self._process_channel(block, (self._x1l, self._x2l, self._y1l, self._y2l))
            return out

        # Stereo path
        out_l, (self._x1l, self._x2l, self._y1l, self._y2l) = \
            self._process_channel(block[:, 0], (self._x1l, self._x2l, self._y1l, self._y2l))
        out_r, (self._x1r, self._x2r, self._y1r, self._y2r) = \
            self._process_channel(block[:, 1], (self._x1r, self._x2r, self._y1r, self._y2r))
        return np.stack([out_l, out_r], axis=1)


# ─── RBJ Cookbook Biquad (full EQ filter-type set) ─────────────────

# Sonar's FilterType set (see sonar-mic-analysis/sonar/dsp-params.md §4). The
# enum-ish string keys are the wire/UI names; the DSP implements each as an
# RBJ cookbook biquad. ``PeakingEQ`` reuses ``BiquadPeak`` for bit-compat with
# the legacy EQ path.
EQ_FILTER_TYPES = (
    "PeakingEQ", "LowShelf", "HighShelf", "LowPass", "HighPass",
    "BandPass", "Notch", "AllPass",
)
# FilterType wire value → index (0=ByPass … mirrors the native enum order), kept
# for potential config round-trips; the DSP resolves by name.
_EQ_TYPE_ORDER = ("PeakingEQ", "LowShelf", "HighShelf", "LowPass", "HighPass",
                  "BandPass", "Notch", "AllPass")

# Sonar ranges (UI-verified): f 20…20000 Hz, gain −12…+12 dB, Q 0.5…10.
EQ_FREQ_MIN, EQ_FREQ_MAX = 20.0, 20000.0
EQ_GAIN_MIN, EQ_GAIN_MAX = -12.0, 12.0
EQ_Q_MIN, EQ_Q_MAX = 0.5, 10.0


def _rbj_coeffs(ftype: str, f0: float, gain_db: float, q: float,
                sr: float = SAMPLE_RATE):
    """Return normalised (b0,b1,b2,a1,a2) for one RBJ cookbook biquad.

    ``ftype`` ∈ EQ_FILTER_TYPES. Frequencies are clamped to (0, Nyquist); Q to
    a safe positive floor. All math is float64; the caller narrows to float32.
    """
    if ftype not in EQ_FILTER_TYPES:
        ftype = "PeakingEQ"
    # Keep f0 strictly inside (0, Nyquist) at 48 kHz to avoid degenerate tan().
    f0 = float(np.clip(f0, 1.0, sr * 0.4999))
    q = float(max(q, 0.1))
    w0 = 2.0 * np.pi * f0 / sr
    cw = np.cos(w0)
    sw = np.sin(w0)
    alpha = sw / (2.0 * q)
    A = 10.0 ** (gain_db / 40.0)   # amplitude for shelving/peaking

    if ftype == "PeakingEQ":
        b0 = 1.0 + alpha * A
        b1 = -2.0 * cw
        b2 = 1.0 - alpha * A
        a0 = 1.0 + alpha / A
        a1 = -2.0 * cw
        a2 = 1.0 - alpha / A
    elif ftype == "LowShelf":
        sqA = np.sqrt(A)
        b0 = A * ((A + 1) - (A - 1) * cw + 2 * sqA * alpha)
        b1 = 2 * A * ((A - 1) - (A + 1) * cw)
        b2 = A * ((A + 1) - (A - 1) * cw - 2 * sqA * alpha)
        a0 = (A + 1) + (A - 1) * cw + 2 * sqA * alpha
        a1 = -2 * ((A - 1) + (A + 1) * cw)
        a2 = (A + 1) + (A - 1) * cw - 2 * sqA * alpha
    elif ftype == "HighShelf":
        sqA = np.sqrt(A)
        b0 = A * ((A + 1) + (A - 1) * cw + 2 * sqA * alpha)
        b1 = -2 * A * ((A - 1) + (A + 1) * cw)
        b2 = A * ((A + 1) + (A - 1) * cw - 2 * sqA * alpha)
        a0 = (A + 1) - (A - 1) * cw + 2 * sqA * alpha
        a1 = 2 * ((A - 1) - (A + 1) * cw)
        a2 = (A + 1) - (A - 1) * cw - 2 * sqA * alpha
    elif ftype == "LowPass":
        b0 = (1.0 - cw) / 2.0
        b1 = 1.0 - cw
        b2 = (1.0 - cw) / 2.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cw
        a2 = 1.0 - alpha
    elif ftype == "HighPass":
        b0 = (1.0 + cw) / 2.0
        b1 = -(1.0 + cw)
        b2 = (1.0 + cw) / 2.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cw
        a2 = 1.0 - alpha
    elif ftype == "BandPass":
        # Constant 0 dB peak gain (RBJ "BPF (constant 0 dB peak gain)").
        b0 = alpha
        b1 = 0.0
        b2 = -alpha
        a0 = 1.0 + alpha
        a1 = -2.0 * cw
        a2 = 1.0 - alpha
    elif ftype == "Notch":
        b0 = 1.0
        b1 = -2.0 * cw
        b2 = 1.0
        a0 = 1.0 + alpha
        a1 = -2.0 * cw
        a2 = 1.0 - alpha
    else:  # AllPass
        b0 = 1.0 - alpha
        b1 = -2.0 * cw
        b2 = 1.0 + alpha
        a0 = 1.0 + alpha
        a1 = -2.0 * cw
        a2 = 1.0 - alpha

    if not np.isfinite(a0) or a0 == 0.0:
        return 1.0, 0.0, 0.0, 0.0, 0.0
    return b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0


class BiquadFilter:
    """Generic Direct-Form-I RBJ biquad for any EQ filter type.

    Same vectorised feed-forward + tight recursive-loop execution as
    ``BiquadPeak``. Skipped (identity passthrough) only while it is *exactly*
    unity and its delay line is consistent, mirroring ``BiquadPeak``'s
    click-free bypass.
    """

    def __init__(self, freq: float, gain_db: float, q: float, ftype: str = "PeakingEQ",
                 sample_rate: int = SAMPLE_RATE):
        self._type = ftype if ftype in EQ_FILTER_TYPES else "PeakingEQ"
        self._set_params(freq, gain_db, q, sample_rate)
        self._x1 = self._x2 = self._y1 = self._y2 = 0.0
        self._ff_buf = np.empty(480, dtype=np.float32)
        self._out_buf = np.empty(480, dtype=np.float32)

    def _set_params(self, freq: float, gain_db: float, q: float, sr: int):
        b0, b1, b2, a1, a2 = _rbj_coeffs(self._type, freq, gain_db, q, sr)
        self._b0 = np.float32(b0)
        self._b1 = np.float32(b1)
        self._b2 = np.float32(b2)
        self._a1 = np.float32(a1)
        self._a2 = np.float32(a2)
        self._unity = bool(
            self._b0 == 1.0 and self._b1 == self._a1 and self._b2 == self._a2)

    def set_params(self, freq: float, gain_db: float, q: float, ftype: str = None):
        if ftype is not None and ftype in EQ_FILTER_TYPES:
            self._type = ftype
        self._set_params(freq, gain_db, q, SAMPLE_RATE)

    def reset(self):
        self._x1 = self._x2 = self._y1 = self._y2 = 0.0

    def _process_channel(self, block: np.ndarray, state: tuple) -> tuple:
        b0, b1, b2 = self._b0, self._b1, self._b2
        a1, a2 = self._a1, self._a2
        x1, x2, y1, y2 = state
        blen = len(block)

        # Exact identity while gain == 0 dB AND the delay line is consistent.
        if self._unity and x1 == y1 and x2 == y2:
            if blen > 0:
                x1n, y1n = block[-1], float(block[-1])
            else:
                x1n, y1n = x1, y1
            if blen > 1:
                x2n, y2n = block[-2], float(block[-2])
            else:
                x2n, y2n = x1, y2
            return block, (x1n, x2n, y1n, y2n)

        if blen > len(self._ff_buf):
            self._ff_buf = np.empty(blen, dtype=np.float32)
            self._out_buf = np.empty(blen, dtype=np.float32)
        ff = self._ff_buf[:blen]
        np.multiply(block, b0, out=ff)
        ff[1:] += b1 * block[:-1]
        if blen > 1:
            ff[2:] += b2 * block[:-2]
        ff[0] += b1 * x1 + b2 * x2
        if blen > 1:
            ff[1] += b2 * x1

        out = self._out_buf[:blen]
        for i in range(blen):
            y = ff[i] - a1 * y1 - a2 * y2
            out[i] = y
            y2 = y1
            y1 = y
        return out, (block[-1] if blen > 0 else x1,
                     block[-2] if blen > 1 else x1,
                     float(out[-1]) if blen > 0 else y1,
                     float(out[-2]) if blen > 1 else y2)

    def process(self, block: np.ndarray) -> np.ndarray:
        out, state = self._process_channel(block, (self._x1, self._x2, self._y1, self._y2))
        self._x1, self._x2, self._y1, self._y2 = state
        return out


# ─── EQ (10-band, full filter-type set) ────────────────────────────

class EQProcessor:
    """10-band parametric EQ using cascaded RBJ biquads.

    Each band is ``{freq, gain, q, type}`` with ``type`` ∈ EQ_FILTER_TYPES.
    Sonar defaults: 5 bands on @ 35/120/1000/6000/18000 Hz, Q 0.7071, PeakingEQ.
    Bands beyond the supplied list pad with the Sonar defaults (disabled → 0 dB
    peaking, i.e. identity).
    """

    NUM_BANDS = 10
    DEFAULT_BANDS = [
        (35,    0.0, 0.7071, "PeakingEQ"),
        (120,   0.0, 0.7071, "PeakingEQ"),
        (1000,  0.0, 0.7071, "PeakingEQ"),
        (6000,  0.0, 0.7071, "PeakingEQ"),
        (18000, 0.0, 0.7071, "PeakingEQ"),
        (1000,  0.0, 0.7071, "PeakingEQ"),
        (2000,  0.0, 0.7071, "PeakingEQ"),
        (4000,  0.0, 0.7071, "PeakingEQ"),
        (8000,  0.0, 0.7071, "PeakingEQ"),
        (16000, 0.0, 0.7071, "PeakingEQ"),
    ]

    def __init__(self, bands: list[dict] = None, enabled: bool = True):
        self.enabled = enabled
        bands = bands or []
        self._filters: list[BiquadFilter] = []
        for i in range(self.NUM_BANDS):
            if i < len(bands) and isinstance(bands[i], dict):
                b = bands[i]
                freq = b.get('freq', self.DEFAULT_BANDS[i][0])
                gain = b.get('gain', self.DEFAULT_BANDS[i][1])
                q = b.get('q', self.DEFAULT_BANDS[i][2])
                ftype = b.get('type', self.DEFAULT_BANDS[i][3])
            else:
                freq, gain, q, ftype = self.DEFAULT_BANDS[i]
            self._filters.append(BiquadFilter(freq, gain, q, ftype))

    def set_band(self, idx: int, freq: float, gain_db: float, q: float,
                 ftype: str = "PeakingEQ"):
        """Update a single band — no restart needed, instant update."""
        if 0 <= idx < len(self._filters):
            self._filters[idx].set_params(freq, gain_db, q, ftype)

    def set_bands(self, bands: list[dict]):
        """Replace up to 10 bands; beyond the list, reset to the flat default."""
        new = list(bands or [])[:self.NUM_BANDS]
        self._filters = []
        for i in range(self.NUM_BANDS):
            if i < len(new) and isinstance(new[i], dict):
                b = new[i]
                freq = b.get('freq', self.DEFAULT_BANDS[i][0])
                gain = b.get('gain', self.DEFAULT_BANDS[i][1])
                q = b.get('q', self.DEFAULT_BANDS[i][2])
                ftype = b.get('type', self.DEFAULT_BANDS[i][3])
            else:
                freq, gain, q, ftype = self.DEFAULT_BANDS[i]
            self._filters.append(BiquadFilter(freq, gain, q, ftype))

    def set_enabled(self, enabled: bool):
        self.enabled = enabled

    def reset(self):
        for f in self._filters:
            f.reset()

    def set_params(self, **kw) -> None:
        if "enabled" in kw and kw["enabled"] is not None:
            self.set_enabled(kw["enabled"])
        if "bands" in kw and kw["bands"] is not None:
            self.set_bands(kw["bands"])

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.enabled:
            return block
        # Non-finite input is neutralised so it can't poison biquad state; the
        # unity-band fast path stays a bit-exact pass-through for any FINITE
        # input (PF-perf-1) because _sanitize_block only touches NaN/Inf.
        block = _sanitize_block(block)
        for f in self._filters:
            block = f.process(block)
        return block


# ─── Compressor ────────────────────────────────────────────────────

class CompressorProcessor:
    """Feed-forward compressor with attack/release."""

    def __init__(self, threshold_db: float = -20.0, ratio: float = 3.0,
                 attack_ms: float = 3.0, release_ms: float = 250.0,
                 makeup_db: float = 0.0, enabled: bool = True):
        self.threshold = _db_to_linear(threshold_db)
        self.ratio = ratio
        self.makeup = _db_to_linear(makeup_db)
        self.enabled = enabled
        # Coefficients are applied per-BLOCK (480 samples), not per-sample.
        # Without the block-size factor, the envelope rises ~480x slower than
        # intended, causing volume to slowly decay during continuous speech.
        BLOCK = 480  # BUFFER_SAMPLES in native_chain.py
        self._attack_coef = np.exp(-BLOCK / (max(attack_ms, 0.1) * 0.001 * SAMPLE_RATE))
        self._release_coef = np.exp(-BLOCK / (max(release_ms, 0.1) * 0.001 * SAMPLE_RATE))
        self._envelope = 0.0
        self._gain = 1.0
        # Pre-allocated output buffer — reused to avoid per-call allocation
        self._out_buf = np.empty(480, dtype=np.float32)

    def set_params(self, threshold_db: float = None, ratio: float = None,
                   attack_ms: float = None, release_ms: float = None,
                   makeup_db: float = None, enabled: bool = None):
        if threshold_db is not None:
            self.threshold = _db_to_linear(threshold_db)
        if ratio is not None:
            self.ratio = ratio
        if makeup_db is not None:
            self.makeup = _db_to_linear(makeup_db)
        if attack_ms is not None:
            BLOCK = 480
            self._attack_coef = np.exp(-BLOCK / (max(attack_ms, 0.1) * 0.001 * SAMPLE_RATE))
        if release_ms is not None:
            BLOCK = 480
            self._release_coef = np.exp(-BLOCK / (max(release_ms, 0.1) * 0.001 * SAMPLE_RATE))
        if enabled is not None:
            self.enabled = enabled

    def reset(self):
        """Clear envelope/gain state."""
        self._envelope = 0.0
        self._gain = 1.0

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.enabled:
            return block
        block = _sanitize_block(block)

        # Peak envelope follower (works for 1D and 2D)
        peak = float(np.max(np.abs(block)))
        if peak > self._envelope:
            self._envelope = self._attack_coef * self._envelope + (1 - self._attack_coef) * peak
        else:
            self._envelope = self._release_coef * self._envelope + (1 - self._release_coef) * peak

        # Compression curve
        if self._envelope > self.threshold:
            env_db = _linear_to_db(self._envelope)
            thresh_db = _linear_to_db(self.threshold)
            gain_reduction_db = (env_db - thresh_db) * (1.0 - 1.0 / self.ratio)
            self._gain = _db_to_linear(-gain_reduction_db) * self.makeup
        else:
            self._gain = self.makeup

        # NaN guard
        if not np.isfinite(self._gain):
            self._gain = 1.0

        blen = len(block)
        # Handle stereo (N, 2) vs mono (N,)
        if block.ndim == 2:
            if self._out_buf.ndim != 2 or blen > self._out_buf.shape[0]:
                self._out_buf = np.empty((blen, 2), dtype=np.float32)
            np.multiply(block, np.float32(self._gain), out=self._out_buf[:blen])
        else:
            if self._out_buf.ndim != 1 or blen > len(self._out_buf):
                self._out_buf = np.empty(blen, dtype=np.float32)
            np.multiply(block, np.float32(self._gain), out=self._out_buf[:blen])
        return self._out_buf[:blen]


# ─── Limiter ───────────────────────────────────────────────────────

class LimiterProcessor:
    """Peak limiter with fast attack / program release and a hard ceiling.

    Sits at the end of the mic chain so compressor makeup gain and EQ boosts
    can't clip the processed node. Feed-forward peak detector: gain only ever
    pulls the signal *down* to the ceiling.
    """

    def __init__(self, ceiling_db: float = -1.0, attack_ms: float = 1.0,
                 release_ms: float = 80.0, enabled: bool = True):
        self.enabled = enabled
        self._ceiling_db = ceiling_db
        self.ceiling = _db_to_linear(ceiling_db)
        BLOCK = 480
        self._attack_coef = np.exp(-BLOCK / (max(attack_ms, 0.05) * 0.001 * SAMPLE_RATE))
        self._release_coef = np.exp(-BLOCK / (max(release_ms, 0.1) * 0.001 * SAMPLE_RATE))
        self._gain = 1.0

    def set_params(self, ceiling_db: float = None, attack_ms: float = None,
                   release_ms: float = None, enabled: bool = None):
        if ceiling_db is not None:
            self._ceiling_db = ceiling_db
            self.ceiling = _db_to_linear(ceiling_db)
        if attack_ms is not None:
            BLOCK = 480
            self._attack_coef = np.exp(-BLOCK / (max(attack_ms, 0.05) * 0.001 * SAMPLE_RATE))
        if release_ms is not None:
            BLOCK = 480
            self._release_coef = np.exp(-BLOCK / (max(release_ms, 0.1) * 0.001 * SAMPLE_RATE))
        if enabled is not None:
            self.enabled = enabled

    def reset(self):
        """Clear limiter gain state."""
        self._gain = 1.0

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.enabled:
            return block
        block = _sanitize_block(block)
        peak = float(np.max(np.abs(block)))
        target = (self.ceiling / peak) if peak > self.ceiling else 1.0
        # attack when clamping harder, release when letting go
        if target < self._gain:
            self._gain = self._attack_coef * self._gain + (1 - self._attack_coef) * target
        else:
            self._gain = self._release_coef * self._gain + (1 - self._release_coef) * target
        if not np.isfinite(self._gain):
            self._gain = 1.0
        return block * np.float32(self._gain)


# ─── Adaptive Ambient Noise Reduction (FFT spectral subtraction) ─────

class AmbientNoiseReduction:
    """Adaptive spectral-subtraction NR for steady room tone.

    Estimates a slow-moving per-bin noise magnitude floor and subtracts an
    over-subtracted fraction of it (Wiener-like gain), preserving phase. This
    complements the AI denoiser by cleaning up steady ambience (fans, AC,
    hiss) that the model may leave behind. Uses a per-bin noise-floor tracker
    with over-subtraction.

    Uses its own 1024-pt STFT with a 480-sample hop (= one chain block) and
    weighted overlap-add, so it presents the same 480-in / 480-out interface.
    """

    N = 1024
    HOP = 480
    BINS = N // 2 + 1

    def __init__(self, level: float = 0.5, over_factor: float = 1.6,
                 floor_down: float = 0.20, floor_up: float = 0.003,
                 gain_smooth: float = 0.5, enabled: bool = False):
        self.enabled = enabled
        self._level = float(np.clip(level, 0.0, 1.0))       # 0 = off, 1 = full subtraction
        self._over = float(over_factor)
        self._down = float(floor_down)
        self._up = float(floor_up)
        self._gsm = float(np.clip(gain_smooth, 0.0, 0.99))
        self._win = (0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(self.N) / self.N)).astype(np.float32)
        self._inwin = np.zeros(self.N, dtype=np.float32)
        self._ola = np.zeros(self.N, dtype=np.float64)
        self._wsum = np.zeros(self.N, dtype=np.float64)
        self._floor = None
        self._gain_s = np.ones(self.BINS, dtype=np.float32)

        # PF-perf-2: preallocated scratch for the per-block STFT. The previous
        # body allocated ~15 temporaries every 10 ms block on the real-time mic
        # thread. Every buffer below is written with ``out=``/in-place ops that
        # reproduce the ORIGINAL operand order and dtypes bit-for-bit (see
        # tests/test_perf_optimizations.py). Dtypes match what numpy promotes to
        # here: rfft(float32) -> complex64 (numpy's single-precision FFT on
        # 2.5.x), so the whole magnitude/subtraction chain is float32, while the
        # OLA accumulators stay float64. If a future numpy returned complex128
        # for a float32 input these scratch dtypes would need widening too.
        self._winbuf = np.empty(self.N, dtype=np.float32)       # inwin * win
        self._mag = np.empty(self.BINS, dtype=np.float32)
        self._sub = np.empty(self.BINS, dtype=np.float32)
        self._g = np.empty(self.BINS, dtype=np.float32)
        self._Y = np.empty(self.BINS, dtype=np.complex64)
        self._framewin = np.empty(self.N, dtype=np.float32)     # frame * win
        self._win_sq = (self._win * self._win)                  # f32, matches win*win
        # floor-tracker scratch (two branches, computed before the select)
        self._f_a = np.empty(self.BINS, dtype=np.float32)
        self._f_b = np.empty(self.BINS, dtype=np.float32)
        self._f_c = np.empty(self.BINS, dtype=np.float32)
        self._f_d = np.empty(self.BINS, dtype=np.float32)
        self._mask = np.empty(self.BINS, dtype=bool)
        self._nmask = np.empty(self.BINS, dtype=bool)
        self._out = np.empty(self.HOP, dtype=np.float64)

    def set_params(self, level: float = None, over_factor: float = None,
                   enabled: bool = None):
        if level is not None:
            self._level = float(np.clip(level, 0.0, 1.0))
        if over_factor is not None:
            self._over = float(over_factor)
        if enabled is not None:
            self.enabled = enabled

    def reset(self):
        """Clear STFT/OLA and noise-floor state."""
        self._inwin[:] = 0.0
        self._ola[:] = 0.0
        self._wsum[:] = 0.0
        self._floor = None
        self._gain_s[:] = 1.0

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.enabled or self._level <= 0.001:
            return block
        # NOTE: keep this body bit-identical to the legacy reference (PF-perf-2);
        # it already ends with np.nan_to_num so its output is always finite, and
        # the capture sanitizer upstream means it never sees a NaN/Inf block.
        if block.ndim > 1:
            block = block[:, 0]
        if len(block) != self.HOP:
            return block

        self._inwin[:-self.HOP] = self._inwin[self.HOP:]
        self._inwin[-self.HOP:] = block
        np.multiply(self._inwin, self._win, out=self._winbuf)
        X = np.fft.rfft(self._winbuf)
        mag = np.abs(X, out=self._mag)

        if self._floor is None:
            self._floor = mag.copy()
        else:
            # fast-down / slow-up floor tracker. Both branches are evaluated into
            # preallocated scratch (identical operand order to the previous
            # np.where expression), then selected with copyto.
            d1 = 1.0 - self._down
            d2 = self._down
            u1 = 1.0 - self._up
            u2 = self._up
            np.multiply(self._floor, d1, out=self._f_a)
            np.multiply(mag, d2, out=self._f_b)
            self._f_a += self._f_b
            np.multiply(self._floor, u1, out=self._f_c)
            np.multiply(mag, u2, out=self._f_d)
            self._f_c += self._f_d
            np.less(mag, self._floor, out=self._mask)
            np.logical_not(self._mask, out=self._nmask)
            np.copyto(self._floor, self._f_a, where=self._mask)
            np.copyto(self._floor, self._f_c, where=self._nmask)

        # spectral-subtraction gain, then temporal smoothing to limit musical noise
        np.multiply(self._floor, self._over, out=self._f_a)
        np.subtract(mag, self._f_a, out=self._sub)
        np.maximum(self._sub, 0.0, out=self._sub)
        np.maximum(mag, 1e-9, out=self._f_a)
        np.divide(self._sub, self._f_a, out=self._sub)
        np.multiply(self._sub, self._level, out=self._g)
        self._g += (1.0 - self._level)
        # self._gain_s stays float32 (rfft of f32 is complex64 -> all f32 here);
        # update in place to match the original gsm*gain_s + (1-gsm)*g exactly.
        np.multiply(self._gain_s, self._gsm, out=self._gain_s)
        np.multiply(self._g, 1.0 - self._gsm, out=self._f_a)
        self._gain_s += self._f_a

        np.multiply(X, self._gain_s, out=self._Y)
        frame = np.fft.irfft(self._Y, n=self.N)
        np.multiply(frame, self._win, out=self._framewin)
        self._ola += self._framewin
        self._wsum += self._win_sq
        np.maximum(self._wsum[:self.HOP], 1e-8, out=self._out)
        np.divide(self._ola[:self.HOP], self._out, out=self._out)
        self._ola[:-self.HOP] = self._ola[self.HOP:]; self._ola[-self.HOP:] = 0.0
        self._wsum[:-self.HOP] = self._wsum[self.HOP:]; self._wsum[-self.HOP:] = 0.0
        # NOTE: np.nan_to_num has no ``out=``; the non-finite guard (PF-perf-7)
        # is kept verbatim and its two small (480-sample) result copies remain.
        return np.nan_to_num(self._out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


# ─── Multiband Compressor (Linkwitz-Riley 4th-order crossovers) ─────

class BiquadLowPass:
    """Second-order Butterworth low-pass biquad (Direct Form I)."""

    def __init__(self, freq: float, q: float = 0.707, sample_rate: int = SAMPLE_RATE):
        self._set_params(freq, q, sample_rate)
        self._x1 = self._x2 = self._y1 = self._y2 = 0.0

    def _set_params(self, freq: float, q: float, sr: int):
        w0 = 2.0 * np.pi * freq / sr
        cw = np.cos(w0); sw = np.sin(w0)
        alpha = sw / (2.0 * max(q, 0.1))
        b0 = (1 - cw) / 2; b1 = 1 - cw; b2 = (1 - cw) / 2
        a0 = 1 + alpha; a1 = -2 * cw; a2 = 1 - alpha
        self._b0 = np.float32(b0 / a0); self._b1 = np.float32(b1 / a0); self._b2 = np.float32(b2 / a0)
        self._a1 = np.float32(a1 / a0); self._a2 = np.float32(a2 / a0)

    def process(self, block: np.ndarray) -> np.ndarray:
        b0, b1, b2 = self._b0, self._b1, self._b2
        a1, a2 = self._a1, self._a2
        x1, x2, y1, y2 = self._x1, self._x2, self._y1, self._y2
        ff = b0 * block.copy()
        ff[1:] += b1 * block[:-1]
        if len(block) > 1:
            ff[2:] += b2 * block[:-2]
        ff[0] += b1 * x1 + b2 * x2
        if len(block) > 1:
            ff[1] += b2 * x1
        out = np.empty_like(block)
        for i in range(len(block)):
            y = ff[i] - a1 * y1 - a2 * y2
            out[i] = y
            y2 = y1; y1 = y
        self._x1 = block[-1] if len(block) else x1
        self._x2 = block[-2] if len(block) > 1 else x1
        self._y1 = float(out[-1]) if len(out) else y1
        self._y2 = float(out[-2]) if len(out) > 1 else y2
        return out


class _LinkwitzRiley4:
    """4th-order Linkwitz-Riley crossover (two cascaded 2nd-order stages)."""

    def __init__(self, freq: float, sample_rate: int = SAMPLE_RATE):
        self._lp1 = BiquadLowPass(freq, 0.707, sample_rate)
        self._lp2 = BiquadLowPass(freq, 0.707, sample_rate)
        self._hp1 = BiquadHighPass(freq, 0.707, sample_rate)
        self._hp2 = BiquadHighPass(freq, 0.707, sample_rate)

    def split(self, x: np.ndarray):
        low = self._lp2.process(self._lp1.process(x))
        high = self._hp2.process(self._hp1.process(x))
        return low, high


class MultibandCompressor:
    """N-band compressor using Linkwitz-Riley 4th-order crossovers.

    Bands are split, each compressed independently, then summed — so loud
    low-end (plosives/boom) is tamed without pumping the whole signal, and
    sibilance is controlled without dulling the body.
    """

    def __init__(self, crossovers: list[float] = None, enabled: bool = False,
                 band_params: list[dict] = None):
        self.enabled = enabled
        crossovers = crossovers or [200.0, 800.0, 3200.0]   # 4 bands
        self._x = [_LinkwitzRiley4(f) for f in crossovers]
        n_bands = len(crossovers) + 1
        self._comps: list[CompressorProcessor] = []
        # Pre-allocated band-sum accumulator, reused every block (PF-perf-14).
        self._mix_buf = None
        for i in range(n_bands):
            p = (band_params[i] if band_params and i < len(band_params) else {})
            self._comps.append(CompressorProcessor(
                threshold_db=p.get("threshold", -18.0),
                ratio=p.get("ratio", 2.5),
                attack_ms=p.get("attack", 5.0),
                release_ms=p.get("release", 150.0),
                makeup_db=p.get("makeup", 0.0),
                enabled=True,
            ))

    def set_enabled(self, enabled: bool):
        self.enabled = enabled

    def set_band(self, idx: int, **kwargs):
        if 0 <= idx < len(self._comps):
            self._comps[idx].set_params(
                threshold_db=kwargs.get("threshold"),
                ratio=kwargs.get("ratio"),
                attack_ms=kwargs.get("attack"),
                release_ms=kwargs.get("release"),
                makeup_db=kwargs.get("makeup"),
            )

    def reset(self):
        """Clear each band compressor's envelope/gain state."""
        for c in self._comps:
            c.reset()
        for x in self._x:
            for f in (x._lp1, x._lp2, x._hp1, x._hp2):
                f._x1 = f._x2 = f._y1 = f._y2 = 0.0

    def set_params(self, **kw) -> None:
        if "enabled" in kw and kw["enabled"] is not None:
            self.set_enabled(kw["enabled"])

    def process(self, block: np.ndarray) -> np.ndarray:
        """Compress each crossover band and sum them.

        The sum is accumulated in an internal, reused scratch buffer to avoid a
        fresh allocation per ``out + y`` band add (PF-perf-14). The returned
        array is an independent copy owned by the caller, so retaining it across
        a later ``process()`` call is safe.
        """
        if not self.enabled:
            return block
        bands = []
        remaining = block
        for x in self._x:
            low, remaining = x.split(remaining)
            bands.append(low)
        bands.append(remaining)
        # Sum compressed bands into one pre-allocated accumulator (PF-perf-14):
        # was a fresh (480,) array per `out + y`, ~300 allocs/s on the audio
        # thread. In-place adds preserve the exact left-to-right f32 result.
        out = self._mix_buf
        if out is None or out.shape != block.shape or out.dtype != block.dtype:
            out = np.empty_like(block)
            self._mix_buf = out
        first = True
        for comp, band in zip(self._comps, bands):
            y = comp.process(band)
            if first:
                np.copyto(out, y)
                first = False
            else:
                out += y
        # Hand back an independent array: `out` aliases the reused scratch, so
        # returning it directly would let the next process() silently corrupt a
        # caller that retained the result.
        return out.copy()



# ─── Capture Gain (linear pre-gain trim) ───────────────────────────

class CaptureGain:
    """First-stage capture trim — Sonar's ``chatmix_gain`` analogue.

    Sonar clamps linear capture gains to 0…1 (``ValidateLinearGain``); here the
    value is clamped to 0…1 for parity, but higher linear gains are accepted
    without error so the UI can one day expose >1 trim (unused today).
    """

    def __init__(self, value: float = 1.0, enabled: bool = True):
        self.enabled = enabled
        self._gain = float(np.clip(value, 0.0, 1.0))

    @property
    def gain(self) -> float:
        return self._gain

    def set_enabled(self, enabled: bool):
        self.enabled = bool(enabled)

    def set_value(self, value: float):
        self._gain = float(np.clip(value, 0.0, 1.0))

    def reset(self):
        """Gain stages hold no filter state — nothing to clear."""

    def set_params(self, **kw) -> None:
        if "value" in kw and kw["value"] is not None:
            self.set_value(kw["value"])
        if "gain" in kw and kw["gain"] is not None:
            self.set_value(kw["gain"])
        if "enabled" in kw and kw["enabled"] is not None:
            self.set_enabled(kw["enabled"])

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.enabled:
            return block
        block = _sanitize_block(block)
        if self._gain == 1.0:
            return block
        return (block * np.float32(self._gain)).astype(np.float32, copy=False)


# ─── Volume Stabilizer (slow gain-riding compressor) ───────────────

class VolumeStabilizer:
    """Sonar's mic loudness leveller — a slow gain-riding compressor.

    Sonar exposes only a single ``level`` 0…1 (CaptureCompressorLevel); the
    attack/release/threshold/reference are native traits. We approximate the
    behaviour with a very slow, low-ratio compressor that rides long-term level
    changes rather than individual transients (long attack + long release), so
    speech dynamics survive while the overall mic loudness is evened out.

    ``level`` 0..1 maps to a target loudness: at 0 the processor is effectively
    transparent (unity gain); as it rises the sustain target moves toward ~-24
    dBFS with a progressively stronger makeup, levelling quiet/loud speakers.
    """

    def __init__(self, level: float = 0.0, enabled: bool = False,
                 target_db: float = -24.0, ratio: float = 1.8,
                 attack_ms: float = 250.0, release_ms: float = 1200.0):
        self.enabled = enabled
        self._level = float(np.clip(level, 0.0, 1.0))
        self._target_db = target_db
        self._ratio = max(1.0, ratio)
        BLOCK = 480
        self._attack_coef = np.exp(-BLOCK / (max(attack_ms, 1.0) * 0.001 * SAMPLE_RATE))
        self._release_coef = np.exp(-BLOCK / (max(release_ms, 1.0) * 0.001 * SAMPLE_RATE))
        self._env = 1e-6
        self._gain = 1.0

    @property
    def level(self) -> float:
        return self._level

    def set_enabled(self, enabled: bool):
        self.enabled = bool(enabled)

    def set_level(self, level: float):
        self._level = float(np.clip(level, 0.0, 1.0))

    def reset(self):
        self._env = 1e-6
        self._gain = 1.0

    def set_params(self, **kw) -> None:
        if "level" in kw and kw["level"] is not None:
            self.set_level(kw["level"])
        if "enabled" in kw and kw["enabled"] is not None:
            self.set_enabled(kw["enabled"])

    def _compute_gain(self) -> float:
        # Gain-riding toward ``target_db``: push loud material DOWN and quiet
        # material UP so the output level converges on the target. ``level``
        # (0..1) blends between transparent (0) and full convergence (1); the
        # ride is deliberately gentle (a fraction of the error each step) so
        # the result stays a slow ride, not hard compression.
        if self._level <= 0.001:
            return 1.0
        env_db = 20.0 * np.log10(max(self._env, 1e-9))
        error_db = self._target_db - env_db          # >0 for quiet, <0 for loud
        # Clamp the drive so a very quiet signal isn't boosted into the noise
        # floor and a very loud one isn't crushed (Sonar's ramps are bounded).
        drive_db = float(np.clip(error_db, -18.0, 18.0))
        gain_db = drive_db * self._level
        return float(_db_to_linear(gain_db))

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.enabled or self._level <= 0.001:
            return block
        block = _sanitize_block(block)

        # Slow RMS-style envelope (per block) — rides sustained loudness only.
        # float64 so a huge finite block can't overflow the squaring to inf.
        x64 = block.astype(np.float64)
        rms = float(np.sqrt(np.mean(x64 * x64)))
        if not np.isfinite(rms):
            rms = 0.0
        if rms > self._env:
            self._env = self._attack_coef * self._env + (1.0 - self._attack_coef) * rms
        else:
            self._env = self._release_coef * self._env + (1.0 - self._release_coef) * rms
        if not np.isfinite(self._env):
            self._env = 1e-6

        self._gain = self._compute_gain()
        if not np.isfinite(self._gain):
            self._gain = 1.0
        return (block * np.float32(self._gain)).astype(np.float32, copy=False)


# ─── Impact Noise Reduction (FFT transient/impulse suppressor) ──────

class ImpactNoiseReduction:
    """FFT-domain transient/impulse suppressor (Sonar ImpactNoiseReduction).

    A click/pop is a short burst that stands far above the local spectral
    history. This processor estimates a slow per-bin magnitude floor and, when
    a bin's magnitude spikes far above that floor AND far above the overall
    frame, attenuates just that bin for that frame. Uses the SAME 1024-pt /
    480-hop STFT + WOLA as AmbientNoiseReduction for consistency.

    ``aggressiveness`` 0..1 scales how hard spikes are suppressed.
    """

    N = 1024
    HOP = 480
    BINS = N // 2 + 1

    def __init__(self, aggressiveness: float = 0.0, enabled: bool = False,
                 floor_up: float = 0.02, spike_ratio: float = 6.0):
        self.enabled = enabled
        self._aggr = float(np.clip(aggressiveness, 0.0, 1.0))
        self._up = float(floor_up)
        self._spike_ratio = float(spike_ratio)
        self._win = (0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(self.N) / self.N)).astype(np.float32)
        self._win_sq = self._win * self._win
        self._inwin = np.zeros(self.N, dtype=np.float32)
        self._ola = np.zeros(self.N, dtype=np.float64)
        self._wsum = np.zeros(self.N, dtype=np.float64)
        self._floor = None
        self._out = np.empty(self.HOP, dtype=np.float64)

    @property
    def aggressiveness(self) -> float:
        return self._aggr

    def set_enabled(self, enabled: bool):
        self.enabled = bool(enabled)

    def set_aggressiveness(self, value: float):
        self._aggr = float(np.clip(value, 0.0, 1.0))

    def reset(self):
        self._inwin[:] = 0.0
        self._ola[:] = 0.0
        self._wsum[:] = 0.0
        self._floor = None

    def set_params(self, **kw) -> None:
        if "aggressiveness" in kw and kw["aggressiveness"] is not None:
            self.set_aggressiveness(kw["aggressiveness"])
        if "enabled" in kw and kw["enabled"] is not None:
            self.set_enabled(kw["enabled"])

    def process(self, block: np.ndarray) -> np.ndarray:
        if not self.enabled or self._aggr <= 0.001:
            return block
        if block.ndim > 1:
            block = block[:, 0]
        block = _sanitize_block(block)
        if len(block) != self.HOP:
            return block

        self._inwin[:-self.HOP] = self._inwin[self.HOP:]
        self._inwin[-self.HOP:] = block
        X = np.fft.rfft(self._inwin * self._win)
        mag = np.abs(X)

        if self._floor is None:
            self._floor = mag.copy()
        else:
            # rise fast, decay slowly: a spike raises the local floor briefly so
            # a single transient is caught, while steady content tracks upward.
            self._floor = np.maximum(mag, (1.0 - self._up) * self._floor)

        # A transient is a bin far above both its own history and the frame's
        # broadband level. Suppress those bins toward the floor.
        frame_ref = float(np.mean(mag)) + 1e-9
        spike = (mag > self._spike_ratio * self._floor) & (mag > self._spike_ratio * frame_ref)
        if np.any(spike):
            target = self._floor
            g = np.ones(self.BINS, dtype=np.float64)
            # At aggressiveness 1 the spike bin is pulled fully to the floor;
            # less than that blends, keeping some of the transient.
            g[spike] = 1.0 - self._aggr * (1.0 - target[spike] / np.maximum(mag[spike], 1e-12))
            g = np.clip(g, 0.0, 1.0)
            X = X * g

        frame = np.fft.irfft(X, n=self.N)
        self._ola += frame * self._win
        self._wsum += self._win_sq
        out = self._ola[:self.HOP] / np.maximum(self._wsum[:self.HOP], 1e-8)
        self._ola[:-self.HOP] = self._ola[self.HOP:]; self._ola[-self.HOP:] = 0.0
        self._wsum[:-self.HOP] = self._wsum[self.HOP:]; self._wsum[-self.HOP:] = 0.0
        return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)
