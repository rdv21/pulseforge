"""Stub bridge for the Sonar-mic-chain test-lab.

Implements the mic API surface (and a permissive fallback) so the REAL
``WebServer`` + REAL ``pulseforge/web/`` UI can be exercised over HTTP without
starting the full PulseForge app (which would collide with the live instance's
PipeWire nodes and read the user's real config).

State is an in-memory dict mirroring ``DEFAULT_CONFIG['mic']`` and is persisted
to the isolated config dir (``PULSEFORGE_CONFIG_DIR``) via the config module, so
"write then read back" and "restart re-applies" can be tested for real.

Only used by ``tools/testlab/serve.py``. Never imported by the app.
"""
from __future__ import annotations

import copy
import threading

from pulseforge.backend import config as _config


def _default_mic() -> dict:
    # The campaign target schema; deep-copied from the real DEFAULT_CONFIG when
    # present so the lab tracks the app, with explicit fallbacks for the NEW
    # keys so the lab works even before Wave 1 lands them.
    base = copy.deepcopy(_config.DEFAULT_CONFIG.get("mic", {}))
    base.setdefault("volume", 1.0)
    base.setdefault("muted", False)
    base.setdefault("monitor", False)
    base.setdefault("processing_enabled", True)
    base.setdefault("gain", 1.0)
    base.setdefault("deepvqe", {"enabled": True, "strength": 0.9})
    base.setdefault("aec", {"enabled": False, "reference": ""})
    base.setdefault("eq", {"enabled": True, "bands": []})
    base.setdefault("hpf", {"enabled": True, "freq": 90.0})
    base.setdefault("ambient_nr", {"enabled": True, "level": 0.4})
    base.setdefault("impact_nr", {"enabled": False, "aggressiveness": 0.0})
    base.setdefault("gate", {"enabled": True, "threshold": -50.0, "attack": 25.0,
                             "hold": 300.0, "release": 200.0, "range": -25.0,
                             "auto_threshold": False, "offset": 3.0, "hysteresis": 3.0})
    base.setdefault("vol_stab", {"enabled": False, "level": 0.0})
    base.setdefault("limiter", {"enabled": True, "ceiling": -1.0})
    base.setdefault("compressor", {"enabled": True, "threshold": -20.0, "amount": 3.0,
                                   "attack": 3.0, "release": 250.0, "makeup": 0.0})
    base.setdefault("mbcomp", {"enabled": False})
    return base


class StubBridge:
    """Minimal, thread-safe stand-in for ``PulseForgeBridge``."""

    def __init__(self):
        self._lock = threading.RLock()
        self._mic = _default_mic()
        # A few non-mic values the boot sequence reads; permissive defaults keep
        # the UI from aborting before the mic pane initialises.
        self._groups = ["master", "game", "chat", "media", "aux"]
        self.appsChanged = _Signal()
        self.micChanged = _Signal()

    # ── persistence ──────────────────────────────────────────────────────
    def persist(self):
        """Write the current mic state into the isolated config.json."""
        try:
            cfg = _config.load_config()
            cfg.setdefault("mic", {})
            cfg["mic"].update(copy.deepcopy(self._mic))
            _config.save_config(cfg)
        except Exception as exc:  # pragma: no cover - lab best effort
            print(f"  testlab: persist failed: {exc}")

    # ── mic state ────────────────────────────────────────────────────────
    def getMicState(self):
        with self._lock:
            return {"processing": bool(self._mic.get("processing_enabled", True)),
                    "monitor": bool(self._mic.get("monitor", False)),
                    "muted": bool(self._mic.get("muted", False)),
                    "volume": float(self._mic.get("volume", 1.0))}

    def getMicSettings(self):
        """Return mic settings in the SAME units as the real bridge
        (main.getMicSettings): `deepvqe.strength` and `ambient_nr.level` are
        sent 0..100 (the client applies SCALE_IN 0.01); `gain`,
        `impact_nr.aggressiveness` and `vol_stab.level` stay in route units
        (0..1). Serving raw 0..1 for strength/level here made UI hydration
        against the lab paint denoise=1 / ambient=0 instead of 90 / 40."""
        with self._lock:
            d = copy.deepcopy(self._mic)
        dv = d.setdefault("deepvqe", {})
        anr = d.setdefault("ambient_nr", {})
        dv["strength"] = int(round(float(dv.get("strength", 0.9)) * 100))
        anr["level"] = int(round(float(anr.get("level", 0.4)) * 100))
        # The real bridge (main.getMicSettings) serves `compressor.ratio` (the UI
        # reads that key), while the config stores the ratio under `amount`.
        comp = d.setdefault("compressor", {})
        if "ratio" not in comp:
            comp["ratio"] = comp.get("amount", 3.0)
        return d

    def setMicProcessingEnabled(self, enabled):
        with self._lock:
            self._mic["processing_enabled"] = bool(enabled)
        self.persist()

    def setMicMonitor(self, enabled):
        with self._lock:
            self._mic["monitor"] = bool(enabled)
        self.persist()

    def setMicVolume(self, v):
        with self._lock:
            self._mic["volume"] = float(v)
        self.persist()

    def setMicMute(self, m):
        with self._lock:
            self._mic["muted"] = bool(m)
        self.persist()

    def setMicStream(self, enabled):
        with self._lock:
            self._mic["stream"] = bool(enabled)
        self.persist()

    def setMicGain(self, value):
        with self._lock:
            self._mic["gain"] = float(value)
        self.persist()

    # generic sub-block setters used by the routes
    def _set_sub(self, block, key, value):
        with self._lock:
            self._mic.setdefault(block, {})
            self._mic[block][key] = value
        self.persist()

    def _get_sub(self, block):
        with self._lock:
            return copy.deepcopy(self._mic.get(block, {}))

    # deepvqe
    def getDeepvqeStatus(self):
        return self._get_sub("deepvqe")

    def setDeepvqeEnabled(self, enabled):
        self._set_sub("deepvqe", "enabled", bool(enabled))

    def setDeepvqeStrength(self, s):
        self._set_sub("deepvqe", "strength", float(s))

    # gate
    def setGateEnabled(self, e):
        self._set_sub("gate", "enabled", bool(e))

    def setGateThreshold(self, v):
        self._set_sub("gate", "threshold", float(v))

    def setGateRange(self, v):
        self._set_sub("gate", "range", float(v))

    def setGateAutoThreshold(self, a):
        self._set_sub("gate", "auto_threshold", bool(a))

    def setGateOffset(self, v):
        self._set_sub("gate", "offset", float(v))

    def setGateAttack(self, v):
        self._set_sub("gate", "attack", float(v))

    def setGateHold(self, v):
        self._set_sub("gate", "hold", float(v))

    def setGateRelease(self, v):
        self._set_sub("gate", "release", float(v))

    def setGateHysteresis(self, v):
        self._set_sub("gate", "hysteresis", float(v))

    # hpf
    def setHpfEnabled(self, e):
        self._set_sub("hpf", "enabled", bool(e))

    def setHpfFreq(self, v):
        self._set_sub("hpf", "freq", float(v))

    # ambient nr
    def setAmbientNrEnabled(self, e):
        self._set_sub("ambient_nr", "enabled", bool(e))

    def setAmbientNrLevel(self, v):
        self._set_sub("ambient_nr", "level", float(v))

    # impact nr
    def setImpactNrEnabled(self, e):
        self._set_sub("impact_nr", "enabled", bool(e))

    def setImpactNrAggressiveness(self, v):
        self._set_sub("impact_nr", "aggressiveness", float(v))

    # volume stabilizer
    def setVolStabEnabled(self, e):
        self._set_sub("vol_stab", "enabled", bool(e))

    def setVolStabLevel(self, v):
        self._set_sub("vol_stab", "level", float(v))

    # aec
    def getAecStatus(self):
        return self._get_sub("aec")

    def setAecEnabled(self, e):
        self._set_sub("aec", "enabled", bool(e))

    def setAecReference(self, ref):
        self._set_sub("aec", "reference", str(ref))

    # mbcomp / limiter / compressor
    def setMbCompEnabled(self, e):
        self._set_sub("mbcomp", "enabled", bool(e))

    def setLimiterEnabled(self, e):
        self._set_sub("limiter", "enabled", bool(e))

    def setLimiterCeiling(self, v):
        self._set_sub("limiter", "ceiling", float(v))

    def setCompEnabled(self, e):
        self._set_sub("compressor", "enabled", bool(e))

    def setCompThreshold(self, v):
        self._set_sub("compressor", "threshold", float(v))

    def setCompRatio(self, v):
        self._set_sub("compressor", "amount", float(v))

    def setCompMakeup(self, v):
        self._set_sub("compressor", "makeup", float(v))

    # eq
    def getEqBands(self):
        with self._lock:
            return copy.deepcopy(self._mic.get("eq", {}).get("bands", []))

    def setEqEnabled(self, e):
        self._set_sub("eq", "enabled", bool(e))

    def setEqBand(self, idx, freq, gain, q, type="PeakingEQ"):
        with self._lock:
            bands = self._mic.setdefault("eq", {}).setdefault("bands", [])
            while len(bands) <= int(idx):
                bands.append({"freq": 1000.0, "gain": 0.0, "q": 1.0, "type": "PeakingEQ"})
            bands[int(idx)] = {"freq": float(freq), "gain": float(gain),
                               "q": float(q), "type": str(type)}
        self.persist()

    def getEqPresets(self):
        # Real preset store (isolated via PULSEFORGE_CONFIG_DIR) so the demo's
        # preset dropdown lists the user's migrated presets.
        try:
            return _config.list_eq_presets()
        except Exception:
            return []

    def loadEqPreset(self, name):
        try:
            preset = _config.load_eq_preset(name)
            if preset and "bands" in preset:
                bands = [{"freq": b.get("freq", 1000.0), "gain": b.get("gain", 0.0),
                          "q": b.get("q", 1.0), "type": b.get("type", "PeakingEQ")}
                         for b in preset["bands"][:10]]
                with self._lock:
                    self._mic.setdefault("eq", {})["bands"] = bands
                self.persist()
            return {"status": "ok", "name": name}
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    def saveEqPreset(self, name):
        try:
            with self._lock:
                bands = copy.deepcopy(self._mic.get("eq", {}).get("bands", []))
            _config.save_eq_preset(name, bands)
            return {"status": "ok", "name": name}
        except Exception as exc:
            return {"status": "error", "error": str(exc)}

    # ── non-mic surface the boot reads (permissive) ──────────────────────
    def getOutputDevices(self):
        # Sample sinks so the AEC monitor dropdown has real entries in the demo.
        return [
            {"name": "Scarlett 2i2", "id": 42,
             "internal": "alsa_output.usb-Focusrite_Scarlett_2i2.analog-stereo", "is_default": True},
            {"name": "Insta360 Link", "id": 43,
             "internal": "alsa_output.usb-Insta360_Link.analog-stereo", "is_default": False},
        ]

    def getChannelGroups(self):
        return list(self._groups)

    def getApps(self):
        return []

    def getPeakVu(self):
        return 0.0

    def getMicPeak(self):
        return 0.0

    def getStatus(self):
        return {"ok": True}

    def __getattr__(self, name):
        # Anything else the routes call: a permissive no-arg callable returning
        # a benign payload, so the UI boots and only the mic surface is asserted.
        def _stub(*_a, **_k):
            if name.startswith("get") and name.endswith("s"):
                return []
            if name.startswith("get"):
                return {}
            return {"status": "ok"}
        return _stub


class _Signal:
    """Tiny stand-in for a Qt signal (connect/emit are no-ops)."""

    def connect(self, *_a, **_k):
        return None

    def emit(self, *_a, **_k):
        return None
