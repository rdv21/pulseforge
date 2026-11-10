"""Wave 3 performance workstream — numerical-identity tests.

Each test proves one vectorisation/allocation optimisation produces the SAME
result as the code it replaced, using only pure functions (no PipeWire, no app
services). Findings are referenced by id (PF-perf-*).
"""
from __future__ import annotations

import struct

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
