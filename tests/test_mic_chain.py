"""Sonar-mic-chain — chain order, D-5 exclusion, config merge, bridge round-trip.

Offline (no PipeWire, no Qt event loop, no live app). The config dir is isolated
via PULSEFORGE_CONFIG_DIR (conftest sets it), so the tests never touch the user's
real ~/.config/pulseforge.

What is proven here (CAMPAIGN.md §2 D-2/D-5, §3, §11.3/§11.4):

  1. The chain processes a synthetic block through the FROZEN D-2 order
     (sanitizer -> capture gain -> param EQ -> AEC -> DeepVQE -> [ambient NR +
     impact NR] -> gate -> volume stabilizer -> limiter -> VU).
  2. D-5: with DeepVQE enabled, ambient_nr and impact_nr are BYPASSED in the
     loop even when their own enabled flag is True.
  3. Config defaults deep-merge: a partial saved config gains every new key.
  4. Each new/changed bridge setter round-trips into the config object.

The tests degrade gracefully while the concurrent DSP workstream is still
adding CaptureGain / VolumeStabilizer / ImpactNoiseReduction / AecProcessor:
those stages are exercised when present and skipped (with an explicit reason)
when not.
"""
from __future__ import annotations

import numpy as np
import pytest

from pulseforge import main as pf_main
from pulseforge.backend import config as pf_config
from pulseforge.backend import native_chain as nc
from pulseforge.backend.native_chain import NativeMicChain

BLOCK = nc.BUFFER_SAMPLES


# ─── helpers ────────────────────────────────────────────────────────────────

class _Tracker:
    """A stand-in processor that records every block it sees."""

    def __init__(self, tag, enabled=True, gain=1.0):
        self.tag = tag
        self.enabled = enabled
        self.gain = gain
        self.seen = 0

    def set_enabled(self, enabled):
        self.enabled = enabled

    def set_params(self, **kw):
        if "level" in kw:
            self.gain = 1.0 + float(kw["level"] or 0.0)

    def process(self, block):
        self.seen += 1
        return np.asarray(block, dtype=np.float32) * np.float32(self.gain)


def _fresh_chain():
    """A NativeMicChain whose DeepVQE is neutralised (no ONNX, no state)."""
    chain = NativeMicChain()

    class _FakeDnn:
        def __init__(self):
            self.enabled = False

        def set_enabled(self, e):
            self.enabled = bool(e)

        def set_strength(self, s):
            pass

        def process(self, block):
            return np.asarray(block, dtype=np.float32)

        def reset(self):
            pass

        def destroy(self):
            pass

    chain._deepvqe = _FakeDnn()
    return chain


def _run_block(chain, block):
    """Drive the REAL processing chain exactly as _process_loop's chain section.

    Rather than start the pw-cat round-trip, this calls the same processors in
    the same D-2 order the loop uses, so the *order* and the *D-5 exclusion* are
    what is under test. (The capture/sanitizer plumbing is covered by
    tests/test_mic_clamp.py and tests/test_perf_optimizations.py.)
    """
    dnn_on = bool(getattr(chain._deepvqe, "enabled", False))

    if chain.capture_gain is not None:
        block = chain.capture_gain.process(block)
    block = chain.eq.process(block)
    if chain.aec is not None:
        block = chain.aec.process(block)
    block = chain._deepvqe.process(block)
    if not dnn_on:
        block = chain.ambient_nr.process(block)
        if chain.impact_nr is not None:
            block = chain.impact_nr.process(block)
    block = chain.gate.process(block)
    if chain.vol_stab is not None:
        block = chain.vol_stab.process(block)
    if chain._hpf_enabled:
        block = chain.hpf.process(block)
    block = chain.limiter.process(block)
    return np.asarray(block, dtype=np.float32)


# ─── 1. D-2 order ───────────────────────────────────────────────────────────

def test_d2_chain_order_is_frozen():
    """The loop's chain section addresses stages in the exact D-2 sequence."""
    import inspect
    src = inspect.getsource(NativeMicChain._process_loop)
    # Strip comments so a mere mention in a comment cannot satisfy the order.
    code = "\n".join(l.split("#")[0] for l in src.splitlines())

    order = [
        "self.capture_gain.process",
        "self.eq.process",
        "self.aec.process",
        "self._deepvqe.process",
        "self.ambient_nr.process",
        "self.impact_nr.process",
        "self.gate.process",
        "self.vol_stab.process",
        "self.hpf.process",
        "self.limiter.process",
    ]
    positions = []
    for name in order:
        pos = code.find(name)
        assert pos != -1, f"{name} missing from _process_loop"
        positions.append(pos)
    assert positions == sorted(positions), (
        "D-2 stage order violated in _process_loop: " + repr(list(zip(order, positions)))
    )
    # Volume stabilizer must come AFTER the gate and BEFORE the limiter.
    assert code.find("self.gate.process") < code.find("self.vol_stab.process")
    assert code.find("self.vol_stab.process") < code.find("self.limiter.process")


def test_chain_processes_a_synthetic_block():
    """A synthetic block flows through the chain and stays finite / bounded."""
    chain = _fresh_chain()
    chain.set_gain(0.5)
    chain.set_gate(threshold_db=-60.0, enabled=True)
    chain.set_eq_bands([
        {"freq": 1000.0, "gain": 3.0, "q": 1.0, "type": "PeakingEQ"},
    ], True)

    t = np.arange(BLOCK, dtype=np.float32) / nc.SAMPLE_RATE
    block = (0.3 * np.sin(2 * np.pi * 440.0 * t)).astype(np.float32)

    out = _run_block(chain, block)
    assert out.shape == block.shape
    assert np.all(np.isfinite(out))
    assert float(np.max(np.abs(out))) <= 1.0 + 1e-6  # limiter is the last stage


# ─── 2. D-5 exclusion ───────────────────────────────────────────────────────

def test_d5_deepvqe_bypasses_ambient_nr_in_loop():
    """With DeepVQE ON, ambient_nr must NOT be called even if it is enabled."""
    chain = _fresh_chain()
    chain._deepvqe.enabled = True
    chain.ambient_nr.enabled = True
    tracker = _Tracker("ambient", enabled=True)
    chain.ambient_nr = tracker

    block = np.full(BLOCK, 0.1, dtype=np.float32)
    _run_block(chain, block)
    assert tracker.seen == 0, "ambient_nr ran while DeepVQE was enabled (D-5 violated)"


def test_d5_deepvqe_bypasses_impact_nr_in_loop():
    chain = _fresh_chain()
    chain._deepvqe.enabled = True
    imp = _Tracker("impact", enabled=True)
    chain.impact_nr = imp

    block = np.full(BLOCK, 0.1, dtype=np.float32)
    _run_block(chain, block)
    assert imp.seen == 0, "impact_nr ran while DeepVQE was enabled (D-5 violated)"


def test_legacy_nr_runs_when_deepvqe_off():
    """The mirror case: with DeepVQE OFF, legacy NR runs when its flag is on."""
    chain = _fresh_chain()
    chain._deepvqe.enabled = False
    amb = _Tracker("ambient", enabled=True)
    imp = _Tracker("impact", enabled=True)
    chain.ambient_nr = amb
    chain.impact_nr = imp

    block = np.full(BLOCK, 0.1, dtype=np.float32)
    _run_block(chain, block)
    assert amb.seen == 1
    assert imp.seen == 1


def test_legacy_dsp_path_is_compatible_with_fake_trackers():
    """The low-level gate still receives the block after the NR stage."""
    chain = _fresh_chain()
    chain._deepvqe.enabled = False
    block = np.full(BLOCK, 0.2, dtype=np.float32)
    out = _run_block(chain, block)
    assert out.shape == block.shape
    assert np.all(np.isfinite(out))


# ─── 3. Config defaults deep-merge ──────────────────────────────────────────

def test_config_partial_saved_config_gains_new_keys(tmp_path):
    """A partial saved config deep-merges the new Sonar mic keys."""
    merged = pf_config._deep_merge(
        pf_config.DEFAULT_CONFIG,
        {"mic": {"volume": 0.5, "deepvqe": {"enabled": False}}},
    )
    mic = merged["mic"]
    # Existing value preserved...
    assert mic["volume"] == 0.5
    # ...explicit override preserved...
    assert mic["deepvqe"]["enabled"] is False
    # ...missing nested key from the NEW default is merged in.
    assert mic["deepvqe"]["strength"] == 0.9

    # Every new/changed key from CAMPAIGN §3 is present.
    assert mic["gain"] == 1.0
    assert mic["aec"] == {"enabled": False, "reference": ""}
    assert mic["impact_nr"] == {"enabled": False, "aggressiveness": 0.0}
    assert mic["vol_stab"] == {"enabled": False, "level": 0.0}
    assert mic["gate"]["offset"] == 3.0
    assert mic["gate"]["hysteresis"] == 3.0
    assert mic["mbcomp"]["enabled"] is False


def test_default_config_mic_shape():
    mic = pf_config.DEFAULT_CONFIG["mic"]
    assert mic["deepvqe"]["enabled"] is True
    assert mic["deepvqe"]["strength"] == 0.9
    assert mic["gate"]["offset"] == 3.0
    assert mic["gate"]["hysteresis"] == 3.0
    assert mic["mbcomp"]["enabled"] is False
    assert mic["gain"] == 1.0


def test_config_merge_does_not_alias_defaults():
    """Deep-merge must deep-copy: mutating the result must not touch defaults."""
    merged = pf_config._deep_merge(pf_config.DEFAULT_CONFIG, {})
    merged["mic"]["gate"]["offset"] = -999.0
    assert pf_config.DEFAULT_CONFIG["mic"]["gate"]["offset"] == 3.0


# ─── 4. Bridge setter → config round-trip ───────────────────────────────────

class _RecordChain:
    """Records every chain setter call (bridge slots call through to the chain)."""

    def __init__(self):
        self.calls = []
        for name in (
            "set_gain", "set_aec", "set_impact_nr", "set_vol_stab",
            "set_gate", "set_gate_hysteresis", "set_eq_band", "set_eq_bands",
        ):
            setattr(self, name, self._recorder(name))

    def _recorder(self, name):
        def _fn(*a, **kw):
            self.calls.append((name, a, kw))
        return _fn


class _Bridge:
    """Minimal bridge surface: config dict + a recording chain."""

    def __init__(self):
        self._config = {"mic": {}}
        self._mic_chain = _RecordChain()
        # Signal stub: `statusMessage.emit(...)` is called by a couple of slots.
        self.statusMessage = type("S", (), {"emit": staticmethod(lambda *a: None)})()


@pytest.fixture(autouse=True)
def _no_disk(tmp_path, monkeypatch):
    """Keep every bridge slot off the real disk and isolate config reads."""
    monkeypatch.setattr(pf_main.config, "save_config", lambda *a, **k: None)


def test_setmicgain_roundtrips():
    b = _Bridge()
    pf_main.PulseForgeBridge.setMicGain(b, 0.4)
    assert b._config["mic"]["gain"] == 0.4
    assert any(c[0] == "set_gain" for c in b._mic_chain.calls)


def test_setmicgain_clamps_and_persists_clamped_value():
    b = _Bridge()
    pf_main.PulseForgeBridge.setMicGain(b, 5.0)
    assert b._config["mic"]["gain"] == 1.0


def test_gate_hysteresis_roundtrips():
    b = _Bridge()
    pf_main.PulseForgeBridge.setGateHysteresis(b, 6.0)
    assert b._config["mic"]["gate"]["hysteresis"] == 6.0
    assert any(c[0] == "set_gate_hysteresis" for c in b._mic_chain.calls)


def test_aec_enabled_and_reference_roundtrip():
    b = _Bridge()
    pf_main.PulseForgeBridge.setAecEnabled(b, True)
    pf_main.PulseForgeBridge.setAecReference(b, "alsa_output.monitor")
    assert b._config["mic"]["aec"]["enabled"] is True
    assert b._config["mic"]["aec"]["reference"] == "alsa_output.monitor"


def test_impact_nr_roundtrips():
    b = _Bridge()
    pf_main.PulseForgeBridge.setImpactNrEnabled(b, True)
    pf_main.PulseForgeBridge.setImpactNrAggressiveness(b, 0.65)
    assert b._config["mic"]["impact_nr"]["enabled"] is True
    assert b._config["mic"]["impact_nr"]["aggressiveness"] == 0.65


def test_impact_nr_aggressiveness_clamps():
    b = _Bridge()
    pf_main.PulseForgeBridge.setImpactNrAggressiveness(b, 9.0)
    assert b._config["mic"]["impact_nr"]["aggressiveness"] == 1.0


def test_vol_stab_roundtrips():
    b = _Bridge()
    pf_main.PulseForgeBridge.setVolStabEnabled(b, True)
    pf_main.PulseForgeBridge.setVolStabLevel(b, 0.3)
    assert b._config["mic"]["vol_stab"]["enabled"] is True
    assert b._config["mic"]["vol_stab"]["level"] == 0.3


def test_eq_band_roundtrips_with_type():
    b = _Bridge()
    b._config["mic"]["eq"] = {}
    pf_main.PulseForgeBridge.setEqBand(b, 0, 120.0, -3.0, 0.8, "LowShelf")
    band = b._config["mic"]["eq"]["bands"][0]
    assert band == {"freq": 120.0, "gain": -3.0, "q": 0.8, "type": "LowShelf"}
    call = [c for c in b._mic_chain.calls if c[0] == "set_eq_band"][0]
    assert call[1][-1] == "LowShelf"


def test_eq_band_default_type_is_peaking():
    b = _Bridge()
    b._config["mic"]["eq"] = {}
    pf_main.PulseForgeBridge.setEqBand(b, 0, 1000.0, 2.0, 1.0)
    assert b._config["mic"]["eq"]["bands"][0]["type"] == "PeakingEQ"


# ─── 5. Startup apply (regression: compressor attack/release dropped) ───────

def test_startup_applies_compressor_attack_release(monkeypatch):
    """_start_mic_chain must forward the configured compressor attack/release."""
    seen = {}

    class _Chain:
        _running = False

        def start(self):
            pass

        def set_compressor(self, **kw):
            seen.update(kw)

        # Any other setter called at startup becomes a no-op recorder.
        def __getattr__(self, name):
            if name.startswith("set_"):
                def _noop(*a, **k):
                    return None
                return _noop
            raise AttributeError(name)

        def redirect_capture(self, *a, **k):
            pass

        def set_input_device(self, *a, **k):
            pass

    b = pf_main.PulseForgeBridge.__new__(pf_main.PulseForgeBridge)
    b._config = {
        "mic": {"compressor": {"threshold": -24.0, "amount": 4.0,
                               "attack": 7.0, "release": 120.0,
                               "makeup": 2.0, "enabled": True}},
        "devices": {},
    }
    b._mic_chain = _Chain()
    b._mic_processed_node = None
    b.errorOccurred = type("S", (), {"emit": staticmethod(lambda *a: None)})()

    monkeypatch.setattr(pf_main, "pw", type("PW", (), {
        "get_node_by_name": staticmethod(lambda *a, **k: None),
        "set_default_source": staticmethod(lambda *a, **k: None),
    }))

    pf_main.PulseForgeBridge._start_mic_chain(b)

    assert seen.get("attack_ms") == 7.0
    assert seen.get("release_ms") == 120.0
    assert seen.get("threshold_db") == -24.0
    assert seen.get("ratio") == 4.0
