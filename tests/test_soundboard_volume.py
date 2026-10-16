#!/usr/bin/env python3
"""Headless tests for SPEC-2 soundboard volume (editor gain + master + preview routing).

No application start, no PipeWire, no ffmpeg. Run with:  python3 tests/test_soundboard_volume.py
Exit code 0 = all assertions passed.
"""
import os
import sys
import tempfile
import wave

from pathlib import Path

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pulseforge.backend import soundboard as sb  # noqa: E402
from pulseforge.backend.soundboard import AudioClip, SoundboardBackend  # noqa: E402

SR = 48000
_results = []


def check(name, cond, detail=""):
    ok = bool(cond)
    _results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    return ok


def make_clip(peak=0.5, seconds=0.1, trim=False):
    n = int(SR * seconds)
    t = np.arange(n) / SR
    samples = (peak * np.sin(2 * np.pi * 440 * t)).astype(np.float32).reshape(-1, 1)
    clip = AudioClip(channel="game", samples=samples, sample_rate=SR, duration=seconds)
    clip.trim_start = 0.0
    clip.trim_end = seconds
    return clip


def wav_peak(path):
    with wave.open(path, "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    data = np.frombuffer(frames, dtype=np.int16)
    return int(data.max()), int(data.min())


def main():
    tmp = tempfile.mkdtemp(prefix="sb_vol_test_")

    def cfg(name):
        return Path(tmp) / name

    # ── 1. normalize produces −1 dBFS peak and returns/updates the gain ──
    backend = SoundboardBackend(config_dir=cfg("n1"))
    clip = make_clip(peak=0.5)
    backend._current_clip = clip
    returned = backend.normalize_clip()
    target = 10 ** (-1 / 20)
    check("normalize peak ≈ 0.8913 (−1 dBFS)", abs(clip.peak() - target) < 1e-3,
          f"peak={clip.peak():.4f}")
    check("normalize returns applied gain", abs(returned - target / 0.5) < 1e-3,
          f"gain={returned:.4f}")
    check("readout gain updated after normalize",
          abs(backend.get_clip_gain() - returned) < 1e-6,
          f"get_clip_gain={backend.get_clip_gain():.4f}")

    # ── 2. normalize both directions ──
    hot = make_clip(peak=1.5)
    backend._current_clip = hot
    g_hot = backend.normalize_clip()
    check("hot clip (1.5) gets gain < 1", g_hot < 1.0, f"gain={g_hot:.4f}")

    quiet = make_clip(peak=0.1)
    backend._current_clip = quiet
    g_quiet = backend.normalize_clip()
    check("quiet clip (0.1) gets gain > 1", g_quiet > 1.0, f"gain={g_quiet:.4f}")

    # normalize no-op on empty/zero peak
    empty = AudioClip(channel="game", samples=np.zeros((100, 1), np.float32),
                      sample_rate=SR, duration=0.1)
    empty.trim_end = 0.1
    backend._current_clip = empty
    g_empty = backend.normalize_clip()
    check("normalize no-op on zero peak", g_empty == backend.get_clip_gain(),
          f"gain={g_empty}")

    # ── 3. clipping detection via set_clip_gain ──
    c06 = make_clip(peak=0.6)
    backend._current_clip = c06
    backend.set_clip_gain(2.0)
    st = backend.get_clip_clip_state()
    check("0.6-peak @ 2.0x reports clipping", st["clipping"] is True and c06.is_clipping(),
          f"peak={st['peak']:.3f}")
    c03 = make_clip(peak=0.3)
    backend._current_clip = c03
    backend.set_clip_gain(2.0)
    st2 = backend.get_clip_clip_state()
    check("0.3-peak @ 2.0x reports NOT clipping",
          st2["clipping"] is False and not c03.is_clipping(),
          f"peak={st2['peak']:.3f}")

    # set_clip_gain clamping
    backend.set_clip_gain(9.0)
    check("set_clip_gain clamps to 2.0", backend.get_clip_gain() == 2.0)
    backend.set_clip_gain(-1.0)
    check("set_clip_gain clamps to 0.0", backend.get_clip_gain() == 0.0)

    # ── 4. _export_clip_wav scales with gain and clamps (no wraparound) ──
    exp_clip = make_clip(peak=0.5)
    backend._current_clip = exp_clip
    backend.set_clip_gain(1.0)
    p_unity = os.path.join(tmp, "unity.wav")
    backend._export_clip_wav(exp_clip, p_unity)
    umax, umin = wav_peak(p_unity)
    backend.set_clip_gain(0.5)
    p_half = os.path.join(tmp, "half.wav")
    backend._export_clip_wav(exp_clip, p_half)
    hmax, hmin = wav_peak(p_half)
    check("WAV int16 peak scales with gain (unity > half)",
          umax > hmax and abs(umax - 2 * hmax) <= 2,
          f"unity={umax} half={hmax}")

    backend.set_clip_gain(2.0)  # 0.5 * 2.0 = 1.0 → clamp to full scale
    p_boost = os.path.join(tmp, "boost.wav")
    backend._export_clip_wav(exp_clip, p_boost)
    bmax, bmin = wav_peak(p_boost)
    check("boosted-to-clip clamps to full scale (no wraparound)",
          bmax == 32767 and bmin >= -32768,
          f"max={bmax} min={bmin}")

    # ── 5. master volume persists across save/load round-trip ──
    cfgdir = cfg("persist")
    b1 = SoundboardBackend(config_dir=cfgdir)
    b1.set_master_volume(0.42)
    b2 = SoundboardBackend(config_dir=cfgdir)
    check("master volume persists across save/load",
          abs(b2.get_master_volume() - 0.42) < 1e-9,
          f"loaded={b2.get_master_volume()}")
    check("master volume default is 1.0",
          SoundboardBackend(config_dir=cfg("fresh")).get_master_volume() == 1.0)

    # ── 6. preview routing: gaming only, never stream ──
    captured = []

    class DummyProc:
        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            pass

        def kill(self):
            pass

    def fake_popen(cmd, *a, **k):
        captured.append(list(cmd))
        return DummyProc()

    orig_popen = sb.subprocess.Popen
    sb.subprocess.Popen = fake_popen
    try:
        pv = SoundboardBackend(config_dir=cfg("preview"))
        pv._current_clip = make_clip(peak=0.5)
        # Default output_target is pulseforge_gaming, which normally dual-routes
        # to gaming + stream — the preview must NOT take that path.
        pv.play_clip_preview()
    finally:
        sb.subprocess.Popen = orig_popen

    targets = []
    for cmd in captured:
        if "--target" in cmd:
            targets.append(cmd[cmd.index("--target") + 1])
    check("preview issued at least one pw-play command", len(captured) >= 1,
          f"cmds={len(captured)}")
    check("preview targets ONLY pulseforge_gaming",
          targets and all(t == "pulseforge_gaming" for t in targets),
          f"targets={targets}")
    check("--target pulseforge_stream never present in a preview",
          "pulseforge_stream" not in targets, f"targets={targets}")

    # ── 7. master volume is applied to normal play_sound (--volume) ──
    captured2 = []
    sb.subprocess.Popen = lambda cmd, *a, **k: (captured2.append(list(cmd)), DummyProc())[1]
    try:
        pv2 = SoundboardBackend(config_dir=cfg("playvol"))
        pv2.assign_sound(0, 0, "/tmp/nonexistent.wav", "x")
        pv2.set_master_volume(0.5)
        pv2.play_sound(0, 0)
    finally:
        sb.subprocess.Popen = orig_popen
    vols = [c[c.index("--volume") + 1] for c in captured2 if "--volume" in c]
    check("play_sound passes --volume <master>", vols and all(abs(float(v) - 0.5) < 1e-9 for v in vols),
          f"vols={vols}")

    # ── summary ──
    passed = sum(1 for _, ok, _ in _results if ok)
    total = len(_results)
    print(f"\n{'=' * 48}")
    print(f"SUMMARY: {passed}/{total} checks passed")
    print(f"{'=' * 48}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
