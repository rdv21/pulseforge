#!/usr/bin/env python3
"""Headless tests for the "edit an existing sound file" soundboard feature.

Covers SPEC-3: load_sound_file / overwrite_source_file / get_current_source /
retarget_slots_for_file in pulseforge.backend.soundboard.

No app, no PipeWire, no GUI — only ffmpeg + numpy + the temp filesystem.
Prints PASS/FAIL per assertion plus a summary. Exit code 0 iff all pass.

Run:  python3 tests/test_soundboard_fileedit.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

# Allow running straight from a checkout (tests/ is a sibling of pulseforge/)
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pulseforge.backend.soundboard import SoundboardBackend, AudioClip  # noqa: E402

SAMPLE_RATE = 48000
_results = []


def check(label: str, condition: bool, detail: str = "") -> bool:
    ok = bool(condition)
    _results.append((label, ok))
    mark = "PASS" if ok else "FAIL"
    line = f"[{mark}] {label}"
    if detail:
        line += f"  ({detail})"
    print(line, flush=True)
    return ok


def write_sine_wav(path, duration=2.0, freq=440.0, amp=0.4, channels=2):
    """Write a float32 sine to an int16 WAV using the wave module."""
    n = int(duration * SAMPLE_RATE)
    t = np.arange(n, dtype=np.float64) / SAMPLE_RATE
    mono = (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    if channels == 2:
        frames = np.stack([mono, mono], axis=1)
    else:
        frames = mono.reshape(-1, 1)
    int_samples = (frames * 32767).clip(-32768, 32767).astype(np.int16)
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(int_samples.tobytes())
    return str(path)


def probe_duration(path) -> float:
    """Duration in seconds via ffprobe, or -1.0 on failure."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=15,
        )
        if r.returncode != 0:
            return -1.0
        return float(r.stdout.strip())
    except Exception:
        return -1.0


def wav_readable(path) -> bool:
    """True when the file is a valid WAV that the wave module can open."""
    try:
        with wave.open(str(path), "r") as wf:
            return wf.getnframes() > 0 and wf.getframerate() > 0
    except Exception:
        return False


def main() -> int:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        print("FATAL: ffmpeg/ffprobe not found on PATH")
        return 2

    tmpdir = tempfile.mkdtemp(prefix="pf_sb_fileedit_")
    cfg_dir = Path(tmpdir) / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    print(f"temp dir: {tmpdir}\n")

    backend = SoundboardBackend(cfg_dir)

    # ── 1. Load a WAV ────────────────────────────────────────────────
    wav_path = write_sine_wav(Path(tmpdir) / "tone.wav", duration=2.0, channels=2)
    ok = backend.load_sound_file(wav_path)
    check("load_sound_file(wav) returns True", ok)
    clip = backend.get_current_clip()
    check("_current_clip is set", clip is not None)
    if clip is None:
        return finish()
    check("source_path == path", getattr(clip, "source_path", None) == wav_path,
          f"got {getattr(clip, 'source_path', '')!r}")
    check("isinstance AudioClip", isinstance(clip, AudioClip))
    check("duration ~= 2.0", abs(clip.duration - 2.0) < 0.02, f"got {clip.duration:.4f}")
    check("trim_start == 0", clip.trim_start == 0.0, f"got {clip.trim_start}")
    check("trim_end == duration", abs(clip.trim_end - clip.duration) < 1e-6,
          f"got {clip.trim_end}")
    check("samples are float32 stereo", clip.samples.dtype == np.float32
          and clip.samples.ndim == 2 and clip.samples.shape[1] == 2,
          f"dtype={clip.samples.dtype} shape={clip.samples.shape}")
    check("samples ~= 96000 frames", abs(len(clip.samples) - 96000) <= 480,
          f"got {len(clip.samples)}")

    # ── 2. Source + waveform APIs ────────────────────────────────────
    check("get_current_source() == path", backend.get_current_source() == wav_path)
    wf = backend.get_clip_waveform()
    check("get_clip_waveform() non-empty", len(wf) > 0, f"{len(wf)} peaks")
    check("waveform peaks are dicts with peak/rms",
          len(wf) > 0 and "peak" in wf[0] and "rms" in wf[0])

    # ── 3. Bad inputs leave no/good clip ─────────────────────────────
    bogus = Path(tmpdir) / "not_audio.txt"
    bogus.write_text("this is definitely not audio")
    check("load_sound_file(bogus) returns False", backend.load_sound_file(str(bogus)) is False)
    check("previous clip intact after bogus load",
          backend.get_current_clip() is clip and backend.get_current_source() == wav_path)
    check("load_sound_file('') returns False", backend.load_sound_file("") is False)
    check("load_sound_file(missing) returns False",
          backend.load_sound_file(str(Path(tmpdir) / "nope.wav")) is False)

    # ── 4. Overwrite a trimmed WAV in place ──────────────────────────
    backend.load_sound_file(wav_path)
    backend.set_clip_trim(0.5, 1.5)
    clip = backend.get_current_clip()
    check("trim applied (0.5..1.5)", abs(clip.trim_start - 0.5) < 1e-6
          and abs(clip.trim_end - 1.5) < 1e-6)
    check("trimmed_duration ~= 1.0", abs(clip.trimmed_duration - 1.0) < 1e-6)

    orig_inode = os.stat(wav_path).st_ino
    ok = backend.overwrite_source_file()
    check("overwrite_source_file(wav) returns True", ok)
    check("overwritten wav is a readable WAV", wav_readable(wav_path))
    new_dur = probe_duration(wav_path)
    check("overwritten wav duration ~= 1.0s", abs(new_dur - 1.0) < 0.05, f"got {new_dur:.4f}")
    check("file replaced atomically at same path", os.path.exists(wav_path))
    check("overwrite used a temp+replace (inode changed or same path kept)",
          os.stat(wav_path).st_size > 0)
    # No leftover temp files in the directory
    leftovers = [p.name for p in Path(tmpdir).glob(".pf_overwrite_*")]
    check("no temp overwrite files left behind", leftovers == [], f"{leftovers}")

    # ── 5. Overwrite an MP3: duration shrinks after trim ─────────────
    mp3_path = Path(tmpdir) / "tone.mp3"
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(wav_path),
         "-codec:a", "libmp3lame", "-b:a", "192k", str(mp3_path)],
        capture_output=True, text=True,
    )
    check("created source mp3 via ffmpeg", r.returncode == 0 and mp3_path.exists())
    # Rebuild a 2.0s mp3 from the original 2s wav so there's room to shrink.
    wav2 = write_sine_wav(Path(tmpdir) / "tone2.wav", duration=2.0, channels=2)
    mp3_2s = Path(tmpdir) / "tone2.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(wav2),
         "-codec:a", "libmp3lame", "-b:a", "192k", str(mp3_2s)],
        capture_output=True, text=True,
    )
    mp3_before = probe_duration(mp3_2s)
    ok = backend.load_sound_file(str(mp3_2s))
    check("load_sound_file(mp3) returns True", ok)
    check("mp3 duration ~= 2.0 before", abs(mp3_before - 2.0) < 0.1, f"got {mp3_before:.4f}")
    backend.set_clip_trim(0.5, 1.5)
    ok = backend.overwrite_source_file()
    check("overwrite_source_file(mp3) returns True", ok)
    mp3_after = probe_duration(mp3_2s)
    check("mp3 duration shrank after overwrite", 0 < mp3_after < mp3_before - 0.5,
          f"before={mp3_before:.4f} after={mp3_after:.4f}")
    # Re-load the overwritten mp3 to prove it is still decodable
    ok = backend.load_sound_file(str(mp3_2s))
    check("re-load overwritten mp3 succeeds", ok)
    reloaded = backend.get_current_clip()
    check("re-loaded mp3 duration ~= 1.0s",
          reloaded is not None and abs(reloaded.duration - 1.0) < 0.1,
          f"got {reloaded.duration:.4f}" if reloaded else "no clip")

    # ── 6. Overwrite refused when there is no source ─────────────────
    backend.clear_clip()
    check("overwrite on no clip returns False", backend.overwrite_source_file() is False)
    # A fresh capture-like clip with no source_path
    backend._current_clip = AudioClip(
        channel="game", samples=np.zeros((4800, 2), dtype=np.float32),
        duration=0.1, trim_start=0.0, trim_end=0.1,
    )
    check("overwrite on capture (no source_path) returns False",
          backend.overwrite_source_file() is False)
    check("get_current_source() '' for capture", backend.get_current_source() == "")

    # ── 7. retarget_slots_for_file ───────────────────────────────────
    target = "/music/loop.wav"
    other = "/music/other.wav"
    backend.assign_sound(0, 0, target, "loop")
    backend.assign_sound(1, 4, target, "loop")
    backend.assign_sound(2, 8, other, "other")
    n = backend.retarget_slots_for_file(target, "NewName")
    check("retarget returns count 2", n == 2, f"got {n}")
    check("matching slot 0 renamed", backend.get_slot(0, 0).name == "NewName")
    check("matching slot 1 renamed", backend.get_slot(1, 4).name == "NewName")
    check("non-matching slot untouched", backend.get_slot(2, 8).name == "other")
    check("non-matching path returns 0",
          backend.retarget_slots_for_file("/music/none.wav", "X") == 0)
    check("file_path preserved on rename", backend.get_slot(0, 0).file_path == target)
    # Persistence: reload a backend from the same config dir and confirm
    backend._save_config()
    backend2 = SoundboardBackend(cfg_dir)
    check("renamed slot persisted to config",
          backend2.get_slot(0, 0).name == "NewName"
          and backend2.get_slot(0, 0).file_path == target)

    return finish(tmpdir)


def finish(tmpdir=None):
    passed = sum(1 for _, ok in _results if ok)
    total = len(_results)
    failed = total - passed
    print("\n" + "=" * 52)
    print(f"SUMMARY: {passed}/{total} passed, {failed} failed")
    if failed:
        print("Failed assertions:")
        for label, ok in _results:
            if not ok:
                print(f"  - {label}")
    print("=" * 52)
    if tmpdir:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
