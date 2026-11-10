"""PF-bug-2 — clamp/persist round-trip for the DeepVQE / ambient-NR levels.

Model-level only: it drives the real `PulseForgeBridge` slot methods against a
stub, so no PipeWire, no Qt event loop and no live app are needed. `save_config`
is patched out so the test never touches the user's config on disk.
"""
from __future__ import annotations

import pytest

from pulseforge import main as pf_main


class _Chain:
    """Minimal stand-in for NativeMicChain: records the clamped values passed in."""

    def __init__(self):
        class _DV:
            available = True

        self._deepvqe = _DV()
        self.calls = []

    def set_deepvqe(self, **kw):
        self.calls.append(("deepvqe", kw))

    def set_ambient_nr(self, **kw):
        self.calls.append(("ambient_nr", kw))


class _Bridge:
    """Just enough surface for the two slots + getMicSettings read-back."""

    def __init__(self):
        self._config = {}
        self._mic_chain = _Chain()


@pytest.fixture(autouse=True)
def _no_disk(tmp_path, monkeypatch):
    # The slots call config.save_config(self._config); keep it off the real disk.
    monkeypatch.setattr(pf_main.config, "save_config", lambda *a, **k: None)
    monkeypatch.setattr(pf_main.config, "load_config", lambda *a, **k: {})


@pytest.mark.parametrize("raw,clamped", [
    (1.5, 1.0), (-0.5, 0.0), (5.0, 1.0), (0.4, 0.4),
])
def test_deepvqe_strength_persists_clamped_value(raw, clamped):
    b = _Bridge()
    pf_main.PulseForgeBridge.setDeepvqeStrength(b, raw)

    # The DSP chain got the clamped value...
    assert b._mic_chain.calls == [("deepvqe", {"strength": clamped})]
    # ...and so did the persisted config (the PF-bug-2 regression was storing raw).
    assert b._config["mic"]["deepvqe"]["strength"] == clamped
    # GET /api/mic/settings reads back the same, clamped, percentage.
    assert pf_main.PulseForgeBridge.getMicSettings(b)["deepvqe"]["strength"] == int(clamped * 100)


@pytest.mark.parametrize("raw,clamped", [
    (1.5, 1.0), (-0.5, 0.0), (5.0, 1.0), (0.4, 0.4),
])
def test_ambient_nr_level_persists_clamped_value(raw, clamped):
    b = _Bridge()
    pf_main.PulseForgeBridge.setAmbientNrLevel(b, raw)

    assert b._mic_chain.calls == [("ambient_nr", {"level": clamped})]
    assert b._config["mic"]["ambient_nr"]["level"] == clamped
    assert pf_main.PulseForgeBridge.getMicSettings(b)["ambient_nr"]["level"] == int(clamped * 100)


def test_levels_are_independent_and_in_range_is_a_no_op():
    b = _Bridge()
    pf_main.PulseForgeBridge.setDeepvqeStrength(b, 0.25)
    pf_main.PulseForgeBridge.setAmbientNrLevel(b, 0.75)
    settings = pf_main.PulseForgeBridge.getMicSettings(b)
    assert settings["deepvqe"]["strength"] == 25
    assert settings["ambient_nr"]["level"] == 75
