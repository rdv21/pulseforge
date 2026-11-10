"""Wave 3 performance workstream — numerical-identity tests.

Each test proves one vectorisation/allocation optimisation produces the SAME
result as the code it replaced, using only pure functions (no PipeWire, no app
services). Findings are referenced by id (PF-perf-*).
"""
from __future__ import annotations

import gc
import struct
import tracemalloc

import numpy as np

from pulseforge.backend import vu_meter
from pulseforge.backend import native_chain
from pulseforge.backend import soundboard
from pulseforge.backend import dsp


# ─── PF-perf-3 — VU peak reduction ─────────────────────────────────

def test_peak_from_bytes_matches_struct_unpack():
    rng = np.random.default_rng(3)
    for n in (1, 7, 512, 1024, 1025):
        samples = (rng.standard_normal(n).astype(np.float32) * 0.5)
        data = samples.tobytes()
        expected = max(abs(s) for s in struct.unpack(f"{n}f", data[:n * 4])) if n else 0.0
        assert vu_meter._peak_from_bytes(data) == expected


def test_peak_from_bytes_empty_and_partial():
    assert vu_meter._peak_from_bytes(b"") == 0.0
    # A trailing partial sample is ignored, exactly like the old len//4 path.
    body = np.array([0.25, -0.5], dtype=np.float32).tobytes()
    assert vu_meter._peak_from_bytes(body + b"\x00\x01") == 0.5


def test_peak_from_bytes_ignores_non_finite_samples():
    """PF-perf-3 verify nit: a stray NaN/Inf must not blank the meter."""
    # NaN not first: old Python max() ignored it; the finite peak must survive.
    mixed = np.array([0.9, np.nan, 0.2], dtype=np.float32)
    assert vu_meter._peak_from_bytes(mixed.tobytes()) == float(np.float32(0.9))
    assert vu_meter._linear_to_vu(
        vu_meter._peak_from_bytes(mixed.tobytes())) > 0.0

    # Leading NaN and infinities are all ignored too.
    assert vu_meter._peak_from_bytes(
        np.array([np.nan, 0.5, -np.inf], dtype=np.float32).tobytes()) == 0.5
    # A chunk with no finite sample at all falls back to 0.0 (still blank).
    assert vu_meter._peak_from_bytes(
        np.array([np.nan, np.inf, -np.inf], dtype=np.float32).tobytes()) == 0.0
    assert vu_meter._peak_from_bytes(
        np.array([np.nan, -np.inf], dtype=np.float32).tobytes()) == 0.0


# ─── PF-perf-4 — soundboard waveform ───────────────────────────────

def _reference_waveform(samples, channels, num_peaks):
    """The exact pre-PF-perf-4 get_waveform body, from a snapshot array."""
    if samples is None or len(samples) == 0:
        return []
    usable = (len(samples) // channels) * channels
    samples = samples[:usable].reshape(-1, channels)
    mono = samples.mean(axis=1) if channels > 1 else samples
    chunk = max(1, len(mono) // num_peaks)
    nblocks = len(mono) // chunk
    if nblocks < 1:
        return []
    trimmed = mono[:nblocks * chunk].reshape(nblocks, chunk)
    peaks = np.abs(trimmed).max(axis=1)
    rms = np.sqrt((trimmed.astype(np.float32) ** 2).mean(axis=1))
    return [{"peak": float(p), "rms": float(r)} for p, r in zip(peaks, rms)]


def _make_recorder(channels, cap):
    rec = soundboard.ChannelRecorder("game", "pulseforge_game", channels=channels)
    rec._max_samples = cap
    rec._buf = bytearray(cap * 4)
    rec._write_pos = 0
    rec._filled = 0
    return rec


def test_get_waveform_matches_snapshot_reference():
    rng = np.random.default_rng(11)
    for channels in (1, 2):
        rec = _make_recorder(channels, cap=100)
        # Two writes that together wrap the 100-sample ring.
        first = rng.standard_normal(70).astype(np.float32)
        second = rng.standard_normal(60).astype(np.float32)
        rec._write_bytes(first.tobytes())
        rec._write_bytes(second.tobytes())
        assert rec._write_pos != 0  # genuinely wrapped

        got = rec.get_waveform(num_peaks=6)
        expected = _reference_waveform(rec._snapshot(), channels, 6)
        assert got == expected

        # An odd trailing sample must not shift the buckets either.
        rec._write_bytes(rng.standard_normal(3).astype(np.float32).tobytes())
        got = rec.get_waveform(num_peaks=6)
        expected = _reference_waveform(rec._snapshot(), channels, 6)
        assert got == expected


def test_ordered_mono_matches_concatenation():
    rng = np.random.default_rng(5)
    for channels in (1, 2, 3):
        for tail_n, head_n in ((10, 0), (0, 10), (7, 5), (1, 1)):
            tail = rng.standard_normal(tail_n).astype(np.float32)
            head = rng.standard_normal(head_n).astype(np.float32)
            got = soundboard._ordered_mono(tail, head if head_n else None, channels)
            ref_src = np.concatenate((tail, head))
            usable = (len(ref_src) // channels) * channels
            if channels > 1:
                ref = ref_src[:usable].reshape(-1, channels).mean(axis=1)
            else:
                ref = ref_src[:usable]
            assert np.array_equal(got, ref)


# ─── PF-perf-13 — spectrum resampling ──────────────────────────────

def _reference_spectrum(samples, fft_size, num_points):
    if len(samples) < fft_size:
        samples = np.pad(samples, (0, fft_size - len(samples)))
    windowed = samples[:fft_size] * native_chain._HANN
    spectrum = np.fft.rfft(windowed)
    magnitude = np.abs(spectrum[:fft_size // 2 + 1]) / (fft_size / 2.0)
    magnitude = np.maximum(magnitude, 1e-10)
    db = 20.0 * np.log10(magnitude)
    points = []
    for i in range(num_points):
        idx = native_chain._SPEC_BIN_IDX[i]
        lo = max(0, idx - 1)
        hi = min(len(db) - 1, idx + 1)
        level = float(np.mean(db[lo:hi + 1]))
        level = max(-60.0, min(6.0, level))
        level = (level + 60.0) / 66.0
        points.append({"freq": float(native_chain._LOG_FREQS[i]), "level": level})
    return points


def test_compute_spectrum_bit_identical_to_reference():
    rng = np.random.default_rng(7)
    for _ in range(20):
        samples = rng.standard_normal(native_chain.FFT_SIZE).astype(np.float32)
        got = native_chain._compute_spectrum(
            samples, native_chain.FFT_SIZE, native_chain.NUM_SPEC_POINTS)
        expected = _reference_spectrum(
            samples, native_chain.FFT_SIZE, native_chain.NUM_SPEC_POINTS)
        assert len(got) == len(expected)
        for g, e in zip(got, expected):
            assert g == e  # exact, not allclose


# ─── PF-perf-14 — multiband band-sum accumulator ───────────────────

def _reference_mb_process(mb, block):
    """Pre-PF-perf-14 body: fresh array per ``out + y``."""
    if not mb.enabled:
        return block
    bands = []
    remaining = block
    for x in mb._x:
        low, remaining = x.split(remaining)
        bands.append(low)
    bands.append(remaining)
    out = None
    for comp, band in zip(mb._comps, bands):
        y = comp.process(band)
        out = y if out is None else out + y
    return out


def test_multiband_accumulator_matches_out_of_place_sum():
    rng = np.random.default_rng(13)
    new = dsp.MultibandCompressor(enabled=True)
    ref = dsp.MultibandCompressor(enabled=True)
    for _ in range(30):
        block = (rng.standard_normal(480) * 0.3).astype(np.float32)
        got = new.process(block.copy())
        expected = _reference_mb_process(ref, block.copy())
        assert np.array_equal(got, expected)


def test_multiband_result_survives_next_process():
    """PF-perf-14 verify nit: the returned array must not alias the scratch."""
    rng = np.random.default_rng(21)
    mb = dsp.MultibandCompressor(enabled=True)
    block_a = (rng.standard_normal(480) * 0.3).astype(np.float32)
    block_b = (rng.standard_normal(480) * 0.3).astype(np.float32)

    a = mb.process(block_a)
    snapshot = a.copy()
    b = mb.process(block_b)

    assert b is not a
    assert np.array_equal(a, snapshot)  # a retained result is not corrupted


# ─── PF-perf-1 — unity-gain EQ band skip ────────────────────────────
#
# The reference below is the pre-PF-perf-1 BiquadPeak body (pure-Python
# recursion, run for EVERY band). Keeping it verbatim means the comparison is
# against the code that actually shipped, not a re-derived formula.

class _RefBiquadPeak:
    def __init__(self, freq, gain_db, q, sample_rate=dsp.SAMPLE_RATE):
        self._set_params(freq, gain_db, q, sample_rate)
        self._x1l = self._x2l = self._y1l = self._y2l = 0.0

    def set_params(self, freq, gain_db, q):
        self._set_params(freq, gain_db, q, dsp.SAMPLE_RATE)

    def _set_params(self, freq, gain_db, q, sr):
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
        self._b0 = np.float32(b0 / a0)
        self._b1 = np.float32(b1 / a0)
        self._b2 = np.float32(b2 / a0)
        self._a1 = np.float32(a1 / a0)
        self._a2 = np.float32(a2 / a0)

    def process(self, block):
        b0, b1, b2 = self._b0, self._b1, self._b2
        a1, a2 = self._a1, self._a2
        x1, x2, y1, y2 = self._x1l, self._x2l, self._y1l, self._y2l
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
        self._x1l = block[-1] if len(block) else x1
        self._x2l = block[-2] if len(block) > 1 else x1
        self._y1l = float(out[-1]) if len(out) else y1
        self._y2l = float(out[-2]) if len(out) > 1 else y2
        return out


def _ref_eq(bands, block):
    for f in bands:
        block = f.process(block)
    return block


_DEFAULT_FREQS = [60, 120, 250, 500, 1000, 2000, 4000, 8000]

# Documented bound for the unity-band skip.
#
# A unity band is mathematically the identity (H(z) == 1 when the float32
# numerator bit-equals the denominator), but the LEGACY recursion is not: its
# two near-cancelling terms leave float32 rounding, so the legacy output differs
# from the input even in steady state. The skip removes exactly that rounding; it
# never adds error of its own.
#
# Measured worst steady-state deviation vs the verbatim legacy recursion,
# relative to the stream peak and non-accumulating:
#   default 8-band production EQ (Q=1), 0 dB ........ 2.8e-4
#   60 Hz / Q=10, 0 dB (worst swept case) ........... 1.11e-3
#   worst of 4000 random freq/Q/0 dB configs ........ 1.4e-3
# The bound below leaves ~2x headroom over the worst measured case.
#
# This bound is NOT the gain-change regime. On a non-unity -> unity transition
# the band's delay line still holds the previous boosted filter's output
# (x1 != y1), so the skip is disabled and the legacy recursion is run verbatim
# until the line is consistent again — the legacy ring-out is reproduced
# BIT-FOR-BIT (see test_eq_unity_skip_bit_identical_across_gain_transition).
_UNITY_SKIP_REL_TOL = 3e-3


def _adversarial_stream(rng, blocks=30, scale=1.0):
    """zeros, DC, impulses, noise, sine, denormal-ish, extreme magnitudes."""
    parts = []
    for blk in range(blocks):
        m = blk % 8
        if m == 0:
            x = np.zeros(480, np.float32)
        elif m == 1:
            x = np.full(480, 0.7 * scale, np.float32)
        elif m == 2:
            x = np.zeros(480, np.float32)
            x[(blk * 37) % 480] = 1.0 * scale
        elif m == 3:
            x = (rng.standard_normal(480) * 1e2 * scale).astype(np.float32)
        elif m == 4:
            x = (rng.standard_normal(480) * 1e-2 * scale).astype(np.float32)
        elif m == 5:
            x = (np.sin(np.arange(480) * 0.08) * 0.9 * scale).astype(np.float32)
        elif m == 6:
            x = np.full(480, 1e-30, np.float32)
        else:
            x = (rng.standard_normal(480) * scale).astype(np.float32)
        parts.append(x)
    return parts


def _resonant_stream(freq, blocks, amp=0.9, sr=48000):
    """A continuous sine sitting exactly on the band centre (max resonance)."""
    t = np.arange(480 * blocks) / sr
    xx = (np.sin(2.0 * np.pi * freq * t) * amp).astype(np.float32)
    return [xx[i * 480:(i + 1) * 480].copy() for i in range(blocks)]


def test_eq_all_unity_bands_are_exact_identity():
    """PF-perf-1: a 0 dB peaking band skipped is a bit-exact pass-through."""
    eq = dsp.EQProcessor()  # default: all eight bands at 0 dB
    for f in eq._filters:
        assert f._unity is True
    rng = np.random.default_rng(1)
    cases = [
        np.zeros(480, np.float32),
        np.full(480, 0.5, np.float32),
        (np.arange(480) == 0).astype(np.float32),
        rng.standard_normal(480).astype(np.float32),
        (rng.standard_normal(480) * 1e6).astype(np.float32),
        np.full(480, 1e-30, np.float32),
        (np.sin(np.arange(480) * 0.5) * 0.9).astype(np.float32),
    ]
    for x in cases:
        out = eq.process(x.copy())
        assert np.array_equal(out, x)  # exactly the input, every block


def test_eq_unity_skip_bit_identical_across_gain_transition():
    """PF-perf-1 verifier bug: a non-unity -> unity toggle must not bypass.

    The band is driven into resonance at a boosted gain (so the skip is never
    taken before the toggle, and the optimised and legacy states are identical),
    then set to exactly 0 dB. The optimised path MUST reproduce the legacy
    recursion's ring-out bit-for-bit over the whole transition — before the fix
    it returned the raw input immediately, producing a multi-block click.
    """
    for freq, q, boost in ((1000.0, 10.0, 12.0), (60.0, 10.0, 12.0),
                           (250.0, 4.0, -12.0), (1000.0, 1.0, 6.0)):
        stream = _resonant_stream(freq, 12)
        gains = [boost] * 3 + [0.0] * 9  # boosted first, THEN exactly unity
        opt = dsp.BiquadPeak(freq, 0.0, q)
        ref = _RefBiquadPeak(freq, 0.0, q)
        o, r = [], []
        for x, g in zip(stream, gains):
            opt.set_params(freq, g, q)
            ref.set_params(freq, g, q)
            # copy() a retained output: a non-unity band returns a view into its
            # reused _out_buf.
            o.append(np.array(opt.process(x.copy()), dtype=np.float64))
            r.append(np.array(ref.process(x.copy()), dtype=np.float64))
        o = np.concatenate(o)
        r = np.concatenate(r)
        assert np.array_equal(o, r)                    # whole run, bit-for-bit
        tb = 3 * 480                                   # first block after the toggle
        assert np.array_equal(o[tb:tb + 480], r[tb:tb + 480])


def test_eq_processor_transition_bit_identical():
    """PF-perf-1 verifier bug, through the reachable EQProcessor path.

    All eight bands are boosted (so no skip is taken and the optimised cascade
    state equals the legacy cascade state), then every band is set to exactly
    0 dB via set_eq_bands-style updates. The full cascade must stay
    bit-identical across the toggle — the exact path a user hits when resetting
    the EQ to flat while audio is playing."""
    freqs = _DEFAULT_FREQS
    stream = _resonant_stream(1000.0, 12)
    gains = [12.0] * 3 + [0.0] * 9
    opt = dsp.EQProcessor(bands=[{"freq": f, "gain": 12.0, "q": 1.0} for f in freqs])
    ref = [_RefBiquadPeak(f, 12.0, 1.0) for f in freqs]
    o, r = [], []
    for x, g in zip(stream, gains):
        for i, f in enumerate(freqs):
            opt.set_band(i, f, g, 1.0)
            ref[i].set_params(f, g, 1.0)
        o.append(opt.process(x.copy()).copy())  # copy: bands return reused views
        r.append(_ref_eq(ref, x.copy()))
    assert np.array_equal(np.concatenate(o), np.concatenate(r))


def test_eq_unity_skip_static_deviation_is_bounded():
    """PF-perf-1: in steady unity the skip differs from legacy only by the
    legacy recursion's own removed float32 rounding, within the documented bound.

    Covers the production default bands, the worst swept low-freq/high-Q case,
    a single zero-gain band beside boosted ones, and a unity-start resonant
    toggle (the skip IS taken before the toggle here, so the toggle must not add
    a spike beyond the steady-state rounding)."""
    rng = np.random.default_rng(11)
    cases = [
        [(f, 0.0, 1.0) for f in _DEFAULT_FREQS],
        [(60.0, 0.0, 10.0)] + [(f, 0.0, 1.0) for f in _DEFAULT_FREQS[1:]],
        [(f, g, 1.0) for f, g in zip(_DEFAULT_FREQS, [0, 0, 6, 0, -4, 0, 0, 0])],
    ]

    for bands in cases:
        opt = dsp.EQProcessor(
            bands=[{"freq": f, "gain": g, "q": q} for f, g, q in bands])
        ref = [_RefBiquadPeak(f, g, q) for f, g, q in bands]
        stream = _adversarial_stream(rng)
        opt_out, ref_out, all_in = [], [], []
        for x in stream:
            opt_out.append(opt.process(x.copy()).copy())
            ref_out.append(_ref_eq(ref, x.copy()))
            all_in.append(x)

        # Unity-start resonant toggle: skip is taken while flat, +6 dB builds
        # resonance, then back to unity. No spike is allowed beyond the bound.
        t = np.arange(480 * 20) / 48000.0
        sine = (np.sin(2 * np.pi * 1000 * t) * 0.9).astype(np.float32)
        for blk_i in range(20):
            blk = sine[blk_i * 480:(blk_i + 1) * 480].copy()
            g = 6.0 if 6 <= blk_i < 12 else 0.0
            opt.set_band(4, _DEFAULT_FREQS[4], g, 1.0)
            ref[4].set_params(_DEFAULT_FREQS[4], g, 1.0)
            opt_out.append(opt.process(blk.copy()).copy())
            ref_out.append(_ref_eq(ref, blk.copy()))
            all_in.append(blk)

        got = np.concatenate(opt_out)
        exp = np.concatenate(ref_out)
        peak = float(np.max(np.abs(np.concatenate(all_in))))
        assert np.max(np.abs(got - exp)) <= _UNITY_SKIP_REL_TOL * max(peak, 1.0), bands


def test_eq_disabled_is_passthrough():
    """Processor-off is an untouched, identical pass-through (per-band zero-gain
    but enabled is covered by test_eq_all_unity_bands_are_exact_identity)."""
    rng = np.random.default_rng(3)
    x = (rng.standard_normal(480) * 0.3).astype(np.float32)
    eq = dsp.EQProcessor(enabled=False)
    assert eq.process(x) is x  # no copy, no work at all



def test_multiband_disabled_is_passthrough():
    """PF-perf-1: a disabled multiband compressor does zero crossover work."""
    rng = np.random.default_rng(4)
    x = (rng.standard_normal(480) * 0.3).astype(np.float32)
    mb = dsp.MultibandCompressor(enabled=False)
    assert mb.process(x) is x


# ─── PF-perf-2 — preallocated FFT noise-reduction scratch ───────────
#
# Reference: the pre-PF-perf-2 `process` body, verbatim.

class _RefAmbientNR:
    N = 1024
    HOP = 480
    BINS = N // 2 + 1

    def __init__(self, level=0.5, over_factor=1.6, floor_down=0.20,
                 floor_up=0.003, gain_smooth=0.5, enabled=False):
        self.enabled = enabled
        self._level = float(np.clip(level, 0.0, 1.0))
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

    def process(self, block):
        if not self.enabled or self._level <= 0.001:
            return block
        if block.ndim > 1:
            block = block[:, 0]
        if len(block) != self.HOP:
            return block
        self._inwin[:-self.HOP] = self._inwin[self.HOP:]
        self._inwin[-self.HOP:] = block
        X = np.fft.rfft(self._inwin * self._win)
        mag = np.abs(X)
        if self._floor is None:
            self._floor = mag.copy()
        else:
            self._floor = np.where(
                mag < self._floor,
                (1.0 - self._down) * self._floor + self._down * mag,
                (1.0 - self._up) * self._floor + self._up * mag,
            )
        sub = np.maximum(mag - self._over * self._floor, 0.0) / np.maximum(mag, 1e-9)
        g = (1.0 - self._level) + self._level * sub
        self._gain_s = self._gsm * self._gain_s + (1.0 - self._gsm) * g
        Y = X * self._gain_s
        frame = np.fft.irfft(Y, n=self.N)
        self._ola += frame * self._win
        self._wsum += self._win * self._win
        out = self._ola[:self.HOP] / np.maximum(self._wsum[:self.HOP], 1e-8)
        self._ola[:-self.HOP] = self._ola[self.HOP:]
        self._ola[-self.HOP:] = 0.0
        self._wsum[:-self.HOP] = self._wsum[self.HOP:]
        self._wsum[-self.HOP:] = 0.0
        return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


def _nr_stream(rng, blocks=120):
    parts = []
    for k in range(blocks):
        m = k % 12
        if m == 0:
            x = np.zeros(480, np.float32)
        elif m == 1:
            x = np.full(480, 0.7, np.float32)
        elif m == 2:
            x = np.zeros(480, np.float32)
            x[k % 480] = 1.0
        elif m == 3:
            x = (rng.standard_normal(480) * 1e6).astype(np.float32)
        elif m == 4:
            x = (rng.standard_normal(480) * 1e-7).astype(np.float32)
        elif m == 5:
            x = np.full(480, 1e30, np.float32)
        elif m == 6:
            x = np.full(480, np.nan, np.float32)
        elif m == 7:
            x = np.full(480, np.inf, np.float32)
        elif m == 8:
            x = np.full(480, -1e30, np.float32)
        else:
            x = (rng.standard_normal(480) * 0.3).astype(np.float32)
        parts.append(x)
    return parts


def test_ambient_nr_bit_identical_to_reference():
    """PF-perf-2: the preallocated-scratch body is bit-for-bit the old body."""
    for seed in range(4):
        rng = np.random.default_rng(seed)
        opt = dsp.AmbientNoiseReduction(level=0.4, enabled=True)
        ref = _RefAmbientNR(level=0.4, enabled=True)
        # The stream deliberately includes NaN/Inf blocks; both bodies emit the
        # same IEEE warnings, so silence the expected ufunc noise here.
        with np.errstate(all="ignore"):
            for x in _nr_stream(rng):
                a = opt.process(x.copy())
                b = ref.process(x.copy())
                assert a.dtype == b.dtype == np.float32
                assert np.array_equal(a, b, equal_nan=True)


def test_ambient_nr_reuses_preallocated_scratch():
    """PF-perf-2: scratch buffers are allocated once and reused every block."""
    rng = np.random.default_rng(8)
    nr = dsp.AmbientNoiseReduction(level=0.4, enabled=True)
    blocks = _nr_stream(rng, blocks=6)
    nr.process(blocks[0].copy())
    scratch = (nr._winbuf, nr._mag, nr._sub, nr._g, nr._Y, nr._framewin,
               nr._f_a, nr._f_b, nr._f_c, nr._f_d, nr._mask, nr._nmask, nr._out)
    ids = tuple(id(b) for b in scratch)
    for x in blocks[1:]:
        out = nr.process(x.copy())
        assert out is not nr._out  # owned result, not an aliased scratch view
        assert tuple(id(b) for b in scratch) == ids  # never reallocated


def _peak_traced_bytes(obj, blocks):
    for b in blocks[:10]:
        obj.process(b)
    gc.collect()
    tracemalloc.start()
    tracemalloc.reset_peak()
    try:
        for b in blocks:
            obj.process(b)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_ambient_nr_cuts_peak_allocation_vs_reference():
    """PF-perf-2: preallocation lowers per-block live allocation volume.

    Peak traced memory during a 200-block burst. The reference allocates a
    fresh ~2 KB float32/complex64 temporary for nearly every intermediate; the
    optimised path writes into its scratch buffers. Measured 36668 -> 22888
    bytes (~38% less) on numpy 2.5; assert a strict reduction with headroom.
    """
    rng = np.random.default_rng(5)
    blocks = [(rng.standard_normal(480) * 0.3).astype(np.float32) for _ in range(200)]
    ref_peak = _peak_traced_bytes(_RefAmbientNR(level=0.4, enabled=True), blocks)
    opt_peak = _peak_traced_bytes(
        dsp.AmbientNoiseReduction(level=0.4, enabled=True), blocks)
    assert opt_peak < ref_peak * 0.85, (ref_peak, opt_peak)
