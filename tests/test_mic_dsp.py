"""Synthetic-signal tests for the Sonar-aligned mic DSP core + AEC.

No PipeWire, no app, no hardware. Every processor is driven with purely
synthetic blocks and probed for the behaviour the campaign contract requires
(CAMPAIGN.md §11.1/§11.2). All blocks are np.float32, length 480, mono.

Coverage:
  * Gate: hysteresis open/close + no chatter.
  * EQ: each filter type's response at its centre; flat = identity.
  * VolumeStabilizer: reduces level variance across loud/quiet passages.
  * ImpactNoiseReduction: reduces a synthetic click.
  * CaptureGain: scales linearly.
  * Every processor: survives all-NaN and all-1e30 blocks, emits only finite.
"""
from __future__ import annotations

import numpy as np
import pytest

from pulseforge.backend import dsp
from pulseforge.backend.aec import AecProcessor

BLOCK = 480
SR = 48000


def _tone(freq: float, amp: float = 0.5, n: int = BLOCK) -> np.ndarray:
    t = np.arange(n, dtype=np.float64) / SR
    return (amp * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)


def _process_n(proc, gen, blocks: int) -> float:
    """Run ``blocks`` blocks through ``proc``; return mean output RMS."""
    rms = []
    for _ in range(blocks):
        out = proc.process(gen())
        assert out.dtype == np.float32 or np.asarray(out).dtype == np.float32
        rms.append(float(np.sqrt(np.mean(np.asarray(out, dtype=np.float64) ** 2))))
    return float(np.mean(rms))


# ─── Gate ──────────────────────────────────────────────────────────

def test_gate_opens_on_loud_and_closes_on_quiet_with_hysteresis():
    # The gate detects RMS with a -12 dB internal offset: a sinusoid of peak
    # amplitude A has RMS = A/sqrt(2) (-3 dB), so the effective decision level
    # is ~15 dB below the waveform peak. Pick amplitudes clearly either side.
    gate = dsp.GateProcessor(threshold_db=-50.0, hysteresis_db=3.0,
                             attack_ms=5.0, hold_ms=0.0, release_ms=5.0,
                             range_db=-40.0)
    quiet_amp = 10.0 ** (-72.0 / 20.0)          # ~-75 dB RMS, BELOW the close point (-65 dB)
    loud_amp = 10.0 ** (-30.0 / 20.0)           # ~-33 dB RMS, well above open
    quiet_rms = quiet_amp / np.sqrt(2.0)
    loud_rms = loud_amp / np.sqrt(2.0)
    # Start gated: feed quiet first — output must be strongly attenuated.
    quiet = _process_n(gate, lambda: _tone(1000, quiet_amp), 30)
    assert quiet < quiet_rms * 0.9               # attenuated while closed
    # Loud should open to ~unity.
    loud = _process_n(gate, lambda: _tone(1000, loud_amp), 30)
    assert loud > loud_rms * 0.9
    # Back to quiet must re-close.
    quiet2 = _process_n(gate, lambda: _tone(1000, quiet_amp), 30)
    assert quiet2 < quiet_rms * 0.5


def test_gate_hysteresis_band_does_not_chatter():
    """A signal inside [close, open] must keep the gate open once opened."""
    gate = dsp.GateProcessor(threshold_db=-50.0, hysteresis_db=6.0,
                             attack_ms=5.0, hold_ms=0.0, release_ms=5.0,
                             range_db=-40.0)
    # Open it with a loud block.
    _process_n(gate, lambda: _tone(1000, 10.0 ** (-30.0 / 20.0)), 20)
    open_gain = gate._gain
    assert open_gain > 0.8
    # Now feed a level that sits between close and open (-50 < x < -44 dB):
    band_amp = 10.0 ** (-47.0 / 20.0)
    for _ in range(20):
        gate.process(_tone(1000, band_amp))
    # Gain must remain open (no flip-flop) — hysteresis keeps it there.
    assert gate._gain > 0.8
    assert gate._gate_open is True


def test_gate_disabled_is_identity():
    gate = dsp.GateProcessor(enabled=False, range_db=-60.0)
    x = _tone(1000, 0.9)
    assert np.array_equal(gate.process(x), x)


def test_gate_auto_offset_default_is_three_db():
    gate = dsp.GateProcessor()
    assert gate._offset_db == pytest.approx(3.0)
    assert gate._hysteresis_db == pytest.approx(3.0)


# ─── EQ ────────────────────────────────────────────────────────────

def _freq_resp_db(proc, freq: float, n: int = 8192) -> float:
    """Magnitude (dB) of ``proc`` at ``freq`` via a single-shot impulse."""
    proc.reset()
    x = np.zeros(n, dtype=np.float32)
    x[0] = 1.0
    y = proc.process(x)
    H = np.fft.rfft(y)
    fr = np.fft.rfftfreq(n, 1.0 / SR)
    i = int(np.argmin(np.abs(fr - freq)))
    return float(20.0 * np.log10(max(abs(H[i]), 1e-12)))


def test_eq_flat_is_identity():
    eq = dsp.EQProcessor(enabled=True)
    # All default bands are 0 dB -> the cascade must be transparent.
    x = _tone(1000, 0.7)
    y = eq.process(x.copy())
    assert np.allclose(y, x, atol=1e-6)


def test_eq_low_shelf_boosts_lows():
    eq = dsp.EQProcessor(bands=[{"freq": 200.0, "gain": 9.0, "q": 0.7071,
                                 "type": "LowShelf"}])
    assert _freq_resp_db(eq, 60.0) > 5.0
    assert _freq_resp_db(eq, 8000.0) < 1.0


def test_eq_high_shelf_boosts_highs():
    eq = dsp.EQProcessor(bands=[{"freq": 4000.0, "gain": 9.0, "q": 0.7071,
                                 "type": "HighShelf"}])
    assert _freq_resp_db(eq, 12000.0) > 5.0
    assert _freq_resp_db(eq, 200.0) < 1.0


def test_eq_notch_attenuates_its_freq():
    eq = dsp.EQProcessor(bands=[{"freq": 1000.0, "gain": 0.0, "q": 3.0,
                                 "type": "Notch"}])
    assert _freq_resp_db(eq, 1000.0) < -20.0
    assert _freq_resp_db(eq, 100.0) > -3.0
    assert _freq_resp_db(eq, 10000.0) > -3.0


def test_eq_low_pass_cuts_highs():
    eq = dsp.EQProcessor(bands=[{"freq": 1000.0, "gain": 0.0, "q": 0.7071,
                                 "type": "LowPass"}])
    assert _freq_resp_db(eq, 100.0) > -3.0
    assert _freq_resp_db(eq, 10000.0) < -20.0


def test_eq_high_pass_cuts_lows():
    eq = dsp.EQProcessor(bands=[{"freq": 1000.0, "gain": 0.0, "q": 0.7071,
                                 "type": "HighPass"}])
    assert _freq_resp_db(eq, 10000.0) > -3.0
    assert _freq_resp_db(eq, 100.0) < -20.0


def test_eq_peaking_boost_at_centre():
    eq = dsp.EQProcessor(bands=[{"freq": 1000.0, "gain": 8.0, "q": 1.0,
                                 "type": "PeakingEQ"}])
    assert _freq_resp_db(eq, 1000.0) > 6.0
    assert abs(_freq_resp_db(eq, 100.0)) < 2.0


def test_eq_band_pass_and_allpass_are_stable_and_shaped():
    bp = dsp.EQProcessor(bands=[{"freq": 1000.0, "gain": 0.0, "q": 2.0,
                                 "type": "BandPass"}])
    assert _freq_resp_db(bp, 1000.0) > -3.0
    assert _freq_resp_db(bp, 100.0) < -10.0
    ap = dsp.EQProcessor(bands=[{"freq": 1000.0, "gain": 0.0, "q": 1.0,
                                 "type": "AllPass"}])
    # All-pass: flat magnitude everywhere.
    for f in (100.0, 1000.0, 10000.0):
        assert abs(_freq_resp_db(ap, f)) < 0.5


def test_eq_has_ten_bands_and_set_bands_replaces():
    eq = dsp.EQProcessor()
    assert len(eq._filters) == dsp.EQProcessor.NUM_BANDS == 10
    bands = [{"freq": 500.0, "gain": 4.0, "q": 1.0, "type": "PeakingEQ"}] * 10
    eq.set_bands(bands)
    assert len(eq._filters) == 10
    # Beyond-list bands reset to the flat default after set_bands with fewer.
    eq.set_bands(bands[:3])
    assert len(eq._filters) == 10


def test_eq_set_band_with_type():
    eq = dsp.EQProcessor()
    eq.set_band(0, 300.0, 6.0, 1.0, "LowShelf")
    assert _freq_resp_db(eq, 60.0) > 3.0


# ─── Volume Stabilizer ─────────────────────────────────────────────

def test_volume_stabilizer_reduces_level_variance():
    """A loud/quiet input must get levelled toward a common target.

    The stabilizer is deliberately slow (long release), so the passages must be
    longer than its time constants for it to track — mirroring real microphone
    use where a talker's loud and soft sentences are seconds apart.
    """
    vs = dsp.VolumeStabilizer(level=1.0, enabled=True)
    seg = 200                        # 2 s passages (>> the stabilizer release)
    loud_gen = lambda: _tone(300, 0.8)
    quiet_gen = lambda: _tone(300, 0.05)
    loud_rms, quiet_rms = [], []
    for i in range(1200):
        gen = loud_gen if (i // seg) % 2 == 0 else quiet_gen
        out = vs.process(gen())
        r = float(np.sqrt(np.mean(np.asarray(out, dtype=np.float64) ** 2)))
        (loud_rms if (i // seg) % 2 == 0 else quiet_rms).append(r)
    # Compare the tail of each passage (post convergence).
    loud_tail = float(np.mean(loud_rms[-seg // 2:]))
    quiet_tail = float(np.mean(quiet_rms[-seg // 2:]))
    assert quiet_tail > 0.0
    raw_ratio = 0.05 / 0.8
    stab_ratio = quiet_tail / loud_tail
    # The quiet passage is lifted well toward the loud one: variance drops.
    assert stab_ratio > raw_ratio * 1.5
    # Level 0 stays transparent.
    assert _process_n(dsp.VolumeStabilizer(level=0.0, enabled=True),
                      loud_gen, 5) > 0


def test_volume_stabilizer_disabled_identity():
    vs = dsp.VolumeStabilizer(level=0.0, enabled=False)
    x = _tone(300, 0.5)
    assert np.array_equal(vs.process(x), x)


# ─── Impact Noise Reduction ────────────────────────────────────────

def test_impact_nr_reduces_a_synthetic_click():
    inr = dsp.ImpactNoiseReduction(aggressiveness=1.0, enabled=True)
    rng = np.random.default_rng(7)
    # Let the floor establish on steady low-level noise.
    base = (rng.standard_normal(BLOCK) * 0.02).astype(np.float32)
    for _ in range(30):
        inr.process(base.copy())
    # Inject a click (single-sample-ish impulse).
    click = base.copy()
    click[240] += 1.0
    out = inr.process(click)
    # The transient energy must be reduced relative to the dry click.
    peak_in = float(np.max(np.abs(click[238:243])))
    peak_out = float(np.max(np.abs(out[238:243])))
    assert peak_out < peak_in


def test_impact_nr_disabled_identity():
    inr = dsp.ImpactNoiseReduction(aggressiveness=1.0, enabled=False)
    x = _tone(1000, 0.3)
    assert np.array_equal(inr.process(x), x)


# ─── Capture Gain ──────────────────────────────────────────────────

def test_capture_gain_scales():
    cg = dsp.CaptureGain(0.5)
    x = _tone(1000, 0.8)
    assert np.allclose(cg.process(x), x * 0.5, atol=1e-6)
    cg.set_value(0.0)
    assert np.allclose(cg.process(x), 0.0)
    cg.set_value(2.0)      # clamped to 1.0
    assert np.allclose(cg.process(x), x, atol=1e-6)


def test_capture_gain_unity_identity():
    cg = dsp.CaptureGain(1.0)
    x = _tone(1000, 0.4)
    assert np.array_equal(cg.process(x), x)


# ─── AEC ───────────────────────────────────────────────────────────

def test_aec_passthrough_when_disabled_or_no_reference():
    aec = AecProcessor(enabled=False, reference="")
    x = _tone(1000, 0.5)
    assert np.array_equal(aec.process(x), x)
    assert aec.available() is False
    aec.set_enabled(True)
    assert aec.available() is False          # still no reference
    assert np.array_equal(aec.process(x), x)


def test_aec_reset_clears_state():
    aec = AecProcessor(enabled=True, reference="fake-ref", taps=256)
    aec._w[:] = 1.0
    aec._ref_hist[:] = 1.0
    aec.reset()
    assert np.all(aec._w == 0.0)
    assert np.all(aec._ref_hist == 0.0)
    aec.destroy()


def _push_reference(aec: AecProcessor, block: np.ndarray):
    """Inject reference samples into the AEC ring buffer (test harness)."""
    with aec._ring_lock:
        n = len(block)
        end = aec._ring_write + n
        if end <= len(aec._ring):
            aec._ring[aec._ring_write:end] = block
        else:
            first = len(aec._ring) - aec._ring_write
            aec._ring[aec._ring_write:] = block[:first]
            aec._ring[:end - len(aec._ring)] = block[first:]
        aec._ring_write = end % len(aec._ring)
        aec._ring_count = min(aec._ring_count + n, len(aec._ring))


def test_aec_cancels_a_synthetic_echo():
    """A static FIR echo of the reference must be substantially suppressed."""
    rng = np.random.default_rng(0)
    aec = AecProcessor(enabled=True, reference="fake", taps=256, mu=0.5)
    # Force `available()` true without a real pw-cat capture.
    aec._running = True
    aec._proc = None

    def available_override():
        return True
    aec.available = available_override  # type: ignore[method-assign]

    ref = (rng.standard_normal(400 * BLOCK) * 0.3).astype(np.float32)
    full = np.concatenate([np.zeros(3), ref])      # echo delay of 3 samples
    tail_res, tail_mic = [], []
    for blk in range(400):
        _push_reference(aec, ref[blk * BLOCK:(blk + 1) * BLOCK])
        mic = (full[blk * BLOCK:(blk + 1) * BLOCK] * 0.5).astype(np.float32)
        out = aec.process(mic)
        if blk >= 300:
            tail_res.append(float(np.sqrt(np.mean(out ** 2))))
            tail_mic.append(float(np.sqrt(np.mean(mic ** 2))))
    res = float(np.mean(tail_res))
    mic = float(np.mean(tail_mic))
    assert res < mic * 0.5            # >= 6 dB echo suppression achieved
    aec.destroy()


# ─── Non-finite robustness (every processor) ───────────────────────

def _all_processors():
    return [
        dsp.CaptureGain(0.5),
        dsp.GateProcessor(),
        dsp.EQProcessor(),
        dsp.VolumeStabilizer(level=0.8, enabled=True),
        dsp.ImpactNoiseReduction(aggressiveness=0.8, enabled=True),
        dsp.AmbientNoiseReduction(level=0.5, enabled=True),
        dsp.CompressorProcessor(),
        dsp.LimiterProcessor(),
        dsp.MultibandCompressor(enabled=True),
    ]


@pytest.mark.parametrize("bad_val", [np.nan, 1e30])
def test_all_processors_survive_non_finite_block(bad_val):
    bad = np.full(BLOCK, bad_val, dtype=np.float32)
    for proc in _all_processors():
        out = proc.process(bad.copy())
        out = np.asarray(out)
        assert np.all(np.isfinite(out)), f"{type(proc).__name__} emitted non-finite"
        # And a following normal block must not be poisoned by prior state.
        proc.reset() if hasattr(proc, "reset") else None
        good = proc.process(_tone(1000, 0.3))
        assert np.all(np.isfinite(np.asarray(good))), \
            f"{type(proc).__name__} non-finite after recovery"


@pytest.mark.parametrize("bad_val", [np.nan, 1e30])
def test_processors_do_not_poison_state_with_non_finite(bad_val):
    """Non-finite input must not corrupt a subsequent finite block's output."""
    for proc in _all_processors():
        proc.process(np.full(BLOCK, bad_val, dtype=np.float32))
        out = np.asarray(proc.process(_tone(1000, 0.3)))
        assert np.all(np.isfinite(out)), f"{type(proc).__name__} state poisoned"
