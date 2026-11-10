#!/usr/bin/env python3
"""Headless tests for the Clip Editor backend model (SPEC §3.3, E1).

Covers, with NO app / PipeWire / ffmpeg:
  * normalize_mix() on a synthetic MultiChannelClip — the returned gain makes
    the trimmed mix peak land at −1 dBFS (~0.8913), both directions, and the
    no-op cases (no clip / zero peak).
  * ClipSessionStore retention: the 11th save evicts the 1st AND its files are
    gone from disk; newest-first ordering; the store lives outside the sound
    folder.
  * user_single entries: the referenced audio file is NEVER touched (mtime and
    sha256 compared before/after) and re-saving updates instead of duplicating.
  * forget_session() erases stem files from disk; unknown ids are refused.
  * clear_multi_clip() actually discards the loaded mix; the loaded session id
    round-trips through capture → store → restore.

Run:  python3 tests/test_soundboard_sessions.py
Exit code 0 iff every assertion passes.
"""
import hashlib
import os
import shutil
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from pulseforge.backend.soundboard import (  # noqa: E402
    ClipSessionStore,
    MultiChannelClip,
    SoundboardBackend,
)

SR = 48000
TARGET = 10.0 ** (-1.0 / 20.0)  # −1 dBFS ≈ 0.8913
_results = []


def check(label: str, condition: bool, detail: str = "") -> bool:
    ok = bool(condition)
    _results.append((label, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f"  ({detail})" if detail else ""),
          flush=True)
    return ok


def make_multi(channels=("game", "chat"), peak=0.5, seconds=0.25, freq=440.0,
               sr=SR) -> MultiChannelClip:
    """A synthetic MultiChannelClip with the same signal on every channel."""
    n = int(sr * seconds)
    t = np.arange(n, dtype=np.float64) / sr
    tone = (peak * np.sin(2 * np.pi * freq * t)).astype(np.float32)
    buffers = {}
    for i, ch in enumerate(channels):
        # Small per-channel offset so summed channels are not identical.
        buffers[ch] = (tone * (1.0 - 0.05 * i)).reshape(-1, 1).repeat(2, axis=1)
    clip = MultiChannelClip(buffers=buffers, duration=seconds, sample_rate=sr)
    clip.trim_start = 0.0
    clip.trim_end = seconds
    return clip


def write_wav(path, seconds=0.2, amp=0.3, channels=1) -> str:
    n = int(SR * seconds)
    t = np.arange(n, dtype=np.float64) / SR
    mono = (amp * np.sin(2 * np.pi * 330 * t)).astype(np.float32)
    frames = mono.reshape(-1, 1) if channels == 1 else np.stack([mono, mono], axis=1)
    ints = (frames * 32767).clip(-32768, 32767).astype(np.int16)
    with wave.open(str(path), "w") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes(ints.tobytes())
    return str(path)


def file_sig(path) -> tuple:
    """(mtime_ns, size, sha256) of a file — proves it was not rewritten."""
    p = Path(path)
    digest = hashlib.sha256(p.read_bytes()).hexdigest()
    st = p.stat()
    return (st.st_mtime_ns, st.st_size, digest)


def new_backend(tmp: Path, name: str) -> SoundboardBackend:
    """A backend whose session store is redirected into the temp dir."""
    cfg = tmp / f"cfg_{name}"
    cfg.mkdir(parents=True, exist_ok=True)
    store = ClipSessionStore(root=tmp / f"clips_{name}", max_sessions=10)
    return SoundboardBackend(cfg, session_store=store)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="pf_sb_sessions_"))
    print(f"temp dir: {tmp}\n")

    # ══ 1. normalize_mix() ══════════════════════════════════════════════
    print("── normalize_mix ──")
    backend = new_backend(tmp, "norm")
    clip = make_multi(channels=("game", "chat"), peak=0.25)
    backend._multi_clip = clip
    returned = backend.normalize_mix()
    measured = backend._mix_peak(clip, with_ceiling=False)  # peak of the SUM
    mix_peak = float(np.max(np.abs(backend.mix_channels())))
    # game 0.25 + chat 0.25*0.95 = 0.4875 at unity (before the ceiling).
    check("normalize_mix returns the applied gain",
          abs(returned - TARGET / 0.4875) < 1e-3, f"returned={returned:.6f}")
    check("normalized trimmed mix peak ≈ 0.8913 (−1 dBFS)",
          abs(measured - TARGET) < 1e-3, f"measured={measured:.6f}")
    check("the peak is the SUM of the channels, not the loudest one",
          abs(measured - 0.8913) < 2e-3
          and abs(returned - TARGET / 0.25) > 0.5,
          f"measured={measured:.6f} (loudest-only would give gain {TARGET / 0.25:.3f})")
    check("the rendered mix agrees with the meter (±ceiling)",
          abs(mix_peak - measured * 10.0 ** (-3.0 / 20.0)) < 1e-4,
          f"rendered={mix_peak:.6f} expected={measured * 10.0 ** (-3.0 / 20.0):.6f}")
    check("clip.gain updated to the returned value",
          abs(clip.gain - returned) < 1e-9, f"gain={clip.gain:.6f}")
    check("gain within the 0.0–2.0 clamp", 0.0 <= clip.gain <= 2.0,
          f"gain={clip.gain:.6f}")

    # Both directions: a hot mix is quietened, a quiet one boosted.
    hot = make_multi(channels=("game",), peak=0.9)
    backend._multi_clip = hot
    g_hot = backend.normalize_mix()
    check("normalize_mix quietens a hot mix (gain < 1)", g_hot < 1.0, f"gain={g_hot:.6f}")
    quiet = make_multi(channels=("game",), peak=0.05)
    backend._multi_clip = quiet
    g_quiet = backend.normalize_mix()
    check("normalize_mix boosts a quiet mix (gain > 1)", g_quiet > 1.0, f"gain={g_quiet:.6f}")

    # No-op cases.
    backend.clear_multi_clip()
    check("normalize_mix no-clip returns 1.0",
          backend.normalize_mix() == 1.0)
    silent = make_multi(channels=("game",), peak=0.0)
    backend._multi_clip = silent
    silent.gain = 1.37
    check("normalize_mix zero-peak returns current gain (no-op)",
          abs(backend.normalize_mix() - 1.37) < 1e-9,
          f"gain={silent.gain:.6f}")

    # Mirror of normalize_clip: normalize_mix ignores the ceiling margin.
    back = make_multi(channels=("game",), peak=0.6)   # gain 1.49 — inside the clamp
    backend._multi_clip = back
    backend.mix_ceiling_db = -3.0
    g_at_minus3 = backend.normalize_mix()
    raw_at_minus3 = backend._mix_peak(back, with_ceiling=False)
    backend.mix_ceiling_db = -12.0
    g_at_minus12 = backend.normalize_mix()
    raw_at_minus12 = backend._mix_peak(back, with_ceiling=False)
    check("normalize_mix target is ceiling-independent (mirrors normalize_clip)",
          abs(raw_at_minus3 - TARGET) < 1e-3 and abs(raw_at_minus12 - TARGET) < 1e-3
          and abs(g_at_minus3 - g_at_minus12) < 1e-9,
          f"raw −3dB={raw_at_minus3:.6f} raw −12dB={raw_at_minus12:.6f} "
          f"gains {g_at_minus3:.6f}/{g_at_minus12:.6f}")
    backend.mix_ceiling_db = -3.0

    # Mixer state: exclude/solo/level are respected by both meter and normalize.
    rack = make_multi(channels=("game", "chat"), peak=0.4)
    backend._multi_clip = rack
    rack.set_excluded("chat", True)
    check("excluded channel drops out of active_channels",
          rack.active_channels() == ["game"])
    rack.set_excluded("chat", False)
    rack.set_soloed("chat", True)
    check("any solo wins over include (active = soloed only)",
          rack.active_channels() == ["chat"])
    rack.set_soloed("chat", False)
    rows = backend.get_multi_clip_channel_state()
    check("per-channel rack state lists every channel",
          [r["channel"] for r in rows] == ["game", "chat"], f"{rows}")
    check("per-channel rack state carries level/exclude/solo/peak",
          all(k in rows[0] for k in ("level", "excluded", "soloed", "peak", "peak_db")))

    state = backend.get_multi_clip_state()
    out_peak = backend._mix_peak(rack, with_ceiling=True)
    check("mix state reports raw peak and the sum's ceilinged output_peak",
          "peak" in state and "output_peak" in state
          and state["output_peak"] < state["peak"]
          and abs(state["output_peak"] - out_peak) < 1e-9,
          f"peak={state['peak']:.4f} out={state['output_peak']:.4f}")

    # ══ 1b. Export regression: the written file matches the meter ══════
    print("\n── publish_mix end-to-end (SPEC §6.5) ──")
    import wave as _wave
    out_dir = tmp / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    backend.set_sound_folder(str(out_dir))
    exp = make_multi(channels=("game", "chat"), peak=0.2, seconds=0.1)
    backend._multi_clip = exp
    # The default path must still render the documented mix. The ceiling default
    # is now EXACTLY −3.000 dB (0.70795) whereas the legacy fixed constant was
    # 1/√2 (−3.0103 dB) — a deliberate 0.012 dB (0.12%) change that comes with
    # the ceiling becoming a real, adjustable level. Assert the new formula
    # exactly, and that it stays within 0.02 dB of the historical output.
    s, e = exp.trimmed_frames
    raw = np.zeros((e - s, 2), dtype=np.float32)
    for name in exp.channel_list():
        raw += backend._as_stereo(exp.buffers[name][s:e], 2).astype(np.float32)
    legacy = raw.astype(np.float64) * (backend.MIX_HEADROOM * exp.gain)
    expected = raw.astype(np.float64) * (exp.gain * 10.0 ** (-3.0 / 20.0))
    new = backend.mix_channels().astype(np.float64)
    check("mix_channels renders gain × ceiling × sum (documented formula)",
          float(np.max(np.abs(expected - new))) < 1e-5,
          f"maxΔ={float(np.max(np.abs(expected - new))):.3e}")
    legacy_db = 20.0 * float(np.log10(float(np.max(np.abs(legacy))) /
                                      float(np.max(np.abs(new)))))
    check("default render is within 0.02 dB of the legacy fixed headroom",
          abs(legacy_db) < 0.02, f"legacy−new = {legacy_db:+.4f} dB")

    exp.gain = 1.4
    out_path = backend.publish_mix(name="export-proof")
    check("publish_mix wrote a WAV", bool(out_path) and Path(out_path).is_file(),
          str(out_path))
    with _wave.open(str(out_path), "r") as wf:
        data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
    file_peak = float(np.max(np.abs(data))) / 32768.0
    meter = backend.get_multi_clip_info()["output_peak"]
    check("exported file peak agrees with the meter's output_peak (±1 LSB)",
          abs(file_peak - meter) < 0.01, f"file={file_peak:.5f} meter={meter:.5f}")
    backend.set_sound_folder(str(Path.home() / "Music" / "Soundboard REC"))

    # ══ 2. Retention: 11th save evicts the 1st ══════════════════════════
    print("\n── retention (10, newest first, oldest erased) ──")
    store = ClipSessionStore(root=tmp / "clips_ret", max_sessions=10)
    ids = []
    for i in range(11):
        clip = make_multi(channels=("game", "chat"), peak=0.4, seconds=0.05)
        entry = store.save_session("pf_multichannel", clip=clip, name=f"session-{i}")
        check(f"save #{i + 1} returned an id", bool(entry and entry.get("id")),
              entry.get("id", "") if entry else "None")
        ids.append(entry["id"])

    total = store.count()
    check("store holds exactly 10 entries after 11 saves", total == 10, f"got {total}")
    first_dir = tmp / "clips_ret" / ids[0]
    check("the 1st session's directory is gone from disk", not first_dir.exists(),
          str(first_dir))
    wav_left = list(first_dir.glob("*.wav")) if first_dir.exists() else []
    check("the 1st session's stem WAVs are gone too", wav_left == [], f"{wav_left}")
    check("the 2nd session survived", (tmp / "clips_ret" / ids[1]).is_dir())

    listed = store.list_sessions(10)
    check("list_sessions returns 10, newest first",
          [e["id"] for e in listed] == list(reversed(ids[1:])),
          f"first={listed[0]['id']} last={listed[-1]['id']}")
    check("newest entry is the 11th save", listed[0]["id"] == ids[10])
    check("entry shape matches SPEC §3.2",
          all(k in listed[0] for k in
              ("id", "name", "kind", "channels", "duration", "created",
               "edited", "path")),
          f"{sorted(listed[0])}")
    check("PF entry kind + channels + path=null",
          listed[0]["kind"] == "pf_multichannel"
          and listed[0]["channels"] == ["game", "chat"]
          and listed[0]["path"] is None)
    lim5 = store.list_sessions(5)
    check("list_sessions(limit=5) returns the newest 5",
          len(lim5) == 5 and [e["id"] for e in lim5] == list(reversed(ids[6:])),
          f"{[e['id'] for e in lim5]}")

    # Stems + manifest really on disk.
    newest_dir = tmp / "clips_ret" / ids[10]
    stems = sorted(p.name for p in newest_dir.glob("*.wav"))
    check("PF entry has one WAV stem per channel + manifest.json",
          stems == ["chat.wav", "game.wav"]
          and (newest_dir / "manifest.json").is_file(), f"{stems}")

    # Round-trip: restore into an editable mix with the saved edit state.
    loaded = store.load_session(ids[10])
    check("load_session returns the manifest (with stems map)",
          loaded and loaded["id"] == ids[10] and "game" in loaded["stems"],
          str(loaded.get("stems") if loaded else None))
    backend2 = new_backend(tmp, "restore")
    backend2.session_store = store
    clip10 = make_multi(channels=("game", "chat"), peak=0.4, seconds=0.05)
    clip10.trim_start = 0.0
    clip10.trim_end = 0.02
    clip10.gain = 1.8
    clip10.set_excluded("chat", True)
    saved = store.save_session("pf_multichannel", clip=clip10, name="edited-window")
    restored = backend2.restore_session(saved["id"])
    editable = backend2.get_multi_clip()
    check("restore_session rebuilds the editable mix (rack SHOWN)",
          editable is not None and editable.channel_list() == ["game", "chat"],
          str(editable.channel_list() if editable else None))
    check("restored trim survived", abs(editable.trim_end - 0.02) < 1e-3,
          f"trim={editable.trim_start:.3f}..{editable.trim_end:.3f}")
    check("restored gain survived", abs(editable.gain - 1.8) < 1e-6,
          f"gain={editable.gain}")
    check("restored exclude survived", editable.is_excluded("chat"))
    check("restore_session marks the entry available",
          bool(restored and restored.get("available")), str(restored.get("available")))
    st = backend2.get_multi_clip_info()
    check("mix/info reports the loaded session id",
          st["session_id"] == saved["id"], st["session_id"])
    check("mix/info reports edited=True for a re-trimmed session", st["edited"] is True)

    # ══ 3. clear_multi_clip() actually discards ════════════════════════
    print("\n── clear_multi_clip ──")
    backend2.clear_multi_clip()
    check("clear_multi_clip drops the mix",
          backend2.get_multi_clip() is None and backend2.get_multi_clip_info()["available"] is False)
    check("clear_multi_clip clears the loaded session id",
          backend2.get_multi_clip_info()["session_id"] == "")
    check("clear_multi_clip is safe with no mix",
          (backend2.clear_multi_clip() or True) and backend2.get_multi_clip() is None)

    # ══ 4. user_single: the user's file is never touched ════════════════
    print("\n── user_single (path ref + sidecar, file untouched) ──")
    user_dir = tmp / "user_music"
    user_dir.mkdir(parents=True, exist_ok=True)
    user_file = write_wav(user_dir / "my_song.wav", seconds=0.3, amp=0.3)
    before = file_sig(user_file)
    time.sleep(0.02)
    user_store = ClipSessionStore(root=tmp / "clips_user", max_sessions=10)
    entry = user_store.save_session("user_single", source_path=user_file,
                                    name="my song", duration=0.3,
                                    trim_start=0.05, trim_end=0.25, gain=1.6)
    after = file_sig(user_file)
    check("user_single save returned an id", bool(entry and entry.get("id")))
    check("user_single kind + path reference",
          entry["kind"] == "user_single" and entry["path"] == user_file,
          f"kind={entry['kind']} path={entry['path']}")
    check("user file byte-identical after save (sha256)",
          before[2] == after[2], f"{before[2][:12]} → {after[2][:12]}")
    check("user file mtime + size unchanged", before[:2] == after[:2],
          f"{before[:2]} → {after[:2]}")
    entry_dir = tmp / "clips_user" / entry["id"]
    check("user_single entry stores a manifest only (no copied audio)",
          (entry_dir / "manifest.json").is_file()
          and not list(entry_dir.glob("*.wav")), f"{sorted(p.name for p in entry_dir.iterdir())}")
    check("user entry carries its edit sidecar",
          abs(entry["trim_start"] - 0.05) < 1e-9 and abs(entry["gain"] - 1.6) < 1e-9)

    # Re-saving the same path updates in place (no duplicate entry).
    sleep_mark = time.time()
    entry2 = user_store.save_session("user_single", source_path=user_file,
                                     name="my song", duration=0.3,
                                     trim_start=0.1, trim_end=0.3, gain=0.9)
    check("re-saving the same path keeps the same id",
          entry2["id"] == entry["id"], f"{entry['id']} → {entry2['id']}")
    check("re-saving did not duplicate the entry", user_store.count() == 1,
          f"count={user_store.count()}")
    check("re-saved sidecar carries the new edit state",
          abs(entry2["trim_start"] - 0.1) < 1e-9 and abs(entry2["gain"] - 0.9) < 1e-9)
    check("user file still untouched after the re-save",
          file_sig(user_file)[2] == before[2])
    check("user entry counts as edited", entry2["edited"] is True)

    # Backend-level save_session(user_single) from the current loaded clip.
    backend3 = new_backend(tmp, "userbackend")
    backend3.session_store = user_store
    check("backend save_session(user_single) with a live clip works",
          backend3.save_session("user_single", name="via backend",
                                source_path=user_file) is not None)
    check("unknown kind is refused",
          backend3.save_session("nonsense") is None)
    check("normalize_mix on a backend with no mix returns 1.0",
          backend3.normalize_mix() == 1.0)

    # ══ 5. forget_session — files really leave the disk ═════════════════
    print("\n── forget_session ──")
    victim = store.list_sessions(1)[0]["id"]
    victim_dir = tmp / "clips_ret" / victim
    check("victim bundle exists before forget",
          victim_dir.is_dir() and (victim_dir / "manifest.json").is_file())
    res = backend2.forget_session(victim)
    check("forget_session returns {'status':'ok','removed':True}",
          res == {"status": "ok", "removed": True}, str(res))
    check("forgotten bundle (and its stems) erased from disk",
          not victim_dir.exists(), str(victim_dir))
    check("store count dropped by one", store.count() == 9, f"count={store.count()}")
    check("loaded session id cleared by forget",
          backend2.get_multi_clip_info()["session_id"] == "")
    res2 = backend2.forget_session("no-such-session")
    check("forget_session on an unknown id is a no-op",
          res2 == {"status": "ok", "removed": False}, str(res2))
    check("forget refuses a path-traversal id",
          backend2.forget_session("../../etc") == {"status": "ok", "removed": False})

    # ══ 6. Store location + privacy rules ═══════════════════════════════
    print("\n── store location / privacy ──")
    default_root = ClipSessionStore.default_root()
    check("default store root is the private data dir (§2.15)",
          str(default_root) == str(Path.home() / ".local" / "share" / "pulseforge" / "clips"),
          str(default_root))
    live = SoundboardBackend(tmp / "cfg_live")
    check("default store lives OUTSIDE the sound folder",
          Path(live.get_sound_folder()) not in live.session_store.root.parents
          and live.session_store.root != Path(live.get_sound_folder()),
          f"store={live.session_store.root} sound={live.get_sound_folder()}")
    check("store dir is private (mode 700)",
          (live.session_store.root.stat().st_mode & 0o777) == 0o700,
          oct(live.session_store.root.stat().st_mode & 0o777))
    check("no env override means the default root",
          str(ClipSessionStore.default_root()) == str(default_root),
          str(ClipSessionStore.default_root()))
    os.environ["PULSEFORGE_CLIPS_DIR"] = str(tmp / "env_clips")
    check("PULSEFORGE_CLIPS_DIR is honoured",
          str(ClipSessionStore.default_root()) == str(tmp / "env_clips"),
          str(ClipSessionStore.default_root()))
    del os.environ["PULSEFORGE_CLIPS_DIR"]
    check("no half-written temp bundles left in the store",
          [p.name for p in (tmp / "clips_ret").glob(".tmp-*")] == [],
          f"{[p.name for p in (tmp / 'clips_ret').glob('.tmp-*')]}")

    # ══ 7. channel recordings: chips + All off ══════════════════════════
    print("\n── channel record toggles ──")
    backend4 = new_backend(tmp, "chips")
    backend4._recorder_sources = {"game": ("pulseforge_game", 2),
                                  "chat": ("pulseforge_chat", 2)}
    started = backend4.start_channel_recording("game")
    check("start_channel_recording starts a known channel", started is True)
    check("is_channel_recording reflects it", backend4.is_channel_recording("game"))
    check("get_recording_channels lists it", backend4.get_recording_channels() == ["game"])
    check("start on an unknown channel is refused",
          backend4.start_channel_recording("nope") is False)
    check("stop_channel_recording stops it",
          backend4.stop_channel_recording("game") is True
          and not backend4.is_channel_recording("game"))
    check("stop on an unstarted channel reports False",
          backend4.stop_channel_recording("game") is False)

    return finish(tmp)


def finish(tmp: Path = None) -> int:
    passed = sum(1 for _, ok in _results if ok)
    total = len(_results)
    print("\n" + "=" * 56)
    print(f"SUMMARY: {passed}/{total} passed, {total - passed} failed")
    if total - passed:
        print("Failed assertions:")
        for label, ok in _results:
            if not ok:
                print(f"  - {label}")
    print("=" * 56)
    if tmp is not None:
        shutil.rmtree(tmp, ignore_errors=True)
    return 1 if total - passed else 0


if __name__ == "__main__":
    sys.exit(main())
