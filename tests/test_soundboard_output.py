#!/usr/bin/env python3
"""Headless tests for the soundboard output model + sound-folder scan (SPEC §2.1–5, §2.16–19, §3.2–3.3).

No app start, no PipeWire, no ffmpeg: pw-play is replaced by a fake Popen.
Run:  /usr/bin/python3 tests/test_soundboard_output.py
Exit code 0 = all checks passed.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from pulseforge.backend import soundboard as sbm  # noqa: E402
from pulseforge.backend.soundboard import SoundboardBackend  # noqa: E402

_results = []


def check(name, cond, detail=""):
    ok = bool(cond)
    _results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    return ok


def fresh() -> SoundboardBackend:
    return SoundboardBackend(Path(tempfile.mkdtemp()))


class DummyProc:
    """Stand-in for a pw-play child."""

    def __init__(self, alive=True):
        self._alive = alive

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self._alive = False

    def wait(self, timeout=None):
        self._alive = False
        return 0

    def kill(self):
        self._alive = False


class Capture:
    def __init__(self, alive=True):
        self.cmds = []
        self.procs = []
        self._alive = alive

    def __call__(self, cmd, *a, **k):
        self.cmds.append(list(cmd))
        p = DummyProc(self._alive)
        self.procs.append(p)
        return p

    def targets(self):
        out = []
        for cmd in self.cmds:
            if "--target" in cmd:
                out.append(cmd[cmd.index("--target") + 1])
        return out


def with_popen(fn, alive=True):
    """Run fn(capture) with subprocess.Popen faked; restore afterwards."""
    cap = Capture(alive)
    orig = sbm.subprocess.Popen
    sbm.subprocess.Popen = cap
    try:
        fn(cap)
    finally:
        sbm.subprocess.Popen = orig
    return cap


def write_sound(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF0000WAVEfmt ")  # content never inspected
    return str(path)


def main():
    # ── 1. Defaults ──────────────────────────────────────────────────────
    sb = fresh()
    check("default output target is stream", sb.get_output_target() == "pulseforge_stream",
          sb.get_output_target())
    check("default main mix is on", sb.get_main_mix() is True)
    check("default targets are stream+main",
          sb._get_playback_targets() == ["pulseforge_stream", "pulseforge_gaming"],
          str(sb._get_playback_targets()))
    check("default sound folder is PUBLISH_DIR",
          Path(sb.get_sound_folder()) == Path.home() / "Music" / "Soundboard REC",
          sb.get_sound_folder())

    # ── 2. Target matrix (SPEC §2.18) ────────────────────────────────────
    sb.set_output_target("pulseforge_aux")
    check("aux target plays only the aux bus",
          sb._get_playback_targets() == ["pulseforge_aux"],
          str(sb._get_playback_targets()))
    check("aux target ignores main mix (never doubled)",
          sb.get_main_mix() is True and sb._get_playback_targets() == ["pulseforge_aux"])
    sb.set_output_target("pulseforge_stream")
    sb.set_main_mix(False)
    check("stream with main off plays stream only",
          sb._get_playback_targets() == ["pulseforge_stream"],
          str(sb._get_playback_targets()))
    sb.set_main_mix(True)
    check("stream with main on plays stream+main",
          sb._get_playback_targets() == ["pulseforge_stream", "pulseforge_gaming"])

    # Unknown values fall back to stream (tolerant).
    sb.set_output_target("pulseforge_chat")
    check("unknown target falls back to stream", sb.get_output_target() == "pulseforge_stream",
          sb.get_output_target())
    sb.set_output_target("")
    check("empty target falls back to stream", sb.get_output_target() == "pulseforge_stream")

    # ── 3. Persistence ───────────────────────────────────────────────────
    cfg = Path(tempfile.mkdtemp())
    a = SoundboardBackend(cfg)
    a.set_output_target("pulseforge_aux")
    a.set_main_mix(False)
    raw = json.loads((cfg / "soundboard" / "soundboard.json").read_text())
    check("config stores output_target", raw.get("output_target") == "pulseforge_aux",
          str(raw.get("output_target")))
    check("config stores main_mix", raw.get("main_mix") is False, str(raw.get("main_mix")))
    b = SoundboardBackend(cfg)
    check("target round-trips", b.get_output_target() == "pulseforge_aux")
    check("main mix round-trips", b.get_main_mix() is False)

    # ── 4. Legacy migration (SPEC §3.3) ─────────────────────────────────
    for legacy in ("pulseforge_gaming", "pulseforge_game", "pulseforge_chat", "pulseforge_media"):
        d = Path(tempfile.mkdtemp())
        (d / "soundboard").mkdir(parents=True)
        (d / "soundboard" / "soundboard.json").write_text(json.dumps({
            "output_target": legacy, "master_volume": 0.8,
        }))
        m = SoundboardBackend(d)
        check(f"legacy '{legacy}' migrates to stream", m.get_output_target() == "pulseforge_stream",
              m.get_output_target())
        check(f"legacy '{legacy}' forces main mix on", m.get_main_mix() is True)
        check(f"legacy '{legacy}' targets are the old dual route",
              m._get_playback_targets() == ["pulseforge_stream", "pulseforge_gaming"],
              str(m._get_playback_targets()))
        check(f"legacy '{legacy}' keeps other settings", abs(m.get_master_volume() - 0.8) < 1e-9)

    # ── 5. Sound folder get/set ─────────────────────────────────────────
    d = Path(tempfile.mkdtemp())
    folder = d / "deep" / "Soundboard REC"
    sf = SoundboardBackend(d)
    resolved = sf.set_sound_folder(str(folder))
    check("set_sound_folder returns absolute path", os.path.isabs(resolved), resolved)
    check("set_sound_folder creates the directory", Path(resolved).is_dir())
    check("sound folder round-trips",
          SoundboardBackend(d).get_sound_folder() == resolved)
    check("tilde path expands to an absolute home path",
          os.path.isabs(sf.set_sound_folder("~/Music/Soundboard REC~test")))
    check("relative path resolves absolute",
          os.path.isabs(sf.set_sound_folder(str(d.relative_to(d.parent)))))

    # Auto-create on read: delete the dir, get_sound_folder recreates it.
    auto = Path(tempfile.mkdtemp()) / "gone"
    ac = SoundboardBackend(Path(tempfile.mkdtemp()))
    ac.sound_folder = str(auto)
    got = ac.get_sound_folder()
    check("get_sound_folder auto-creates a missing folder", Path(got).is_dir(), got)
    check("config is not required for a fresh folder", got == str(auto))

    # ── 6. Recursive scan + grouping ────────────────────────────────────
    root = Path(tempfile.mkdtemp()) / "Soundboard REC"
    write_sound(root / "airhorn.mp3")
    write_sound(root / "Zebra.wav")
    write_sound(root / "denis" / "boom.ogg")
    write_sound(root / "denis" / "clap.flac")
    write_sound(root / "server-clips" / "nested" / "deep.opus")
    write_sound(root / "server-clips" / "a.WAV")
    (root / ".hidden").mkdir()
    write_sound(root / ".hidden" / "secret.mp3")
    write_sound(root / "notes.txt")
    write_sound(root / "_preview.wav")
    write_sound(root / "_publish.wav")

    sc = SoundboardBackend(Path(tempfile.mkdtemp()))
    sc.set_sound_folder(str(root))
    res = sc.scan_sound_folder()
    folders = res["folders"]
    names = [f["name"] for f in folders]
    check("root group is first and named after the folder", names[0] == "Soundboard REC", str(names))
    check("subfolders are alphabetical after the root",
          names[1:] == sorted(names[1:], key=str.lower), str(names))
    check("nested folders are scanned recursively",
          "nested" in names and "denis" in names and "server-clips" in names, str(names))
    check("cleared is an empty list on a clean scan", res["cleared"] == [], str(res["cleared"]))

    root_files = folders[0]["files"]
    check("root files are alphabetical, case-insensitive",
          [f["name"] for f in root_files] == ["airhorn", "Zebra"],
          str([f["name"] for f in root_files]))
    check("file entries carry stem + absolute path",
          root_files[0]["name"] == "airhorn" and os.path.isabs(root_files[0]["file"]),
          str(root_files[0]))
    check("dotfiles and dotfolders are skipped",
          all(".hidden" not in f["file"] for fo in folders for f in fo["files"]))
    check("scratch WAVs are skipped",
          all("_preview" not in f["name"] and "_publish" not in f["name"]
              for fo in folders for f in fo["files"]))
    check("non-audio extensions are skipped",
          all(not f["file"].endswith(".txt") for fo in folders for f in fo["files"]))
    check("extension matching is case-insensitive",
          any(f["name"] == "a" for fo in folders if fo["name"] == "server-clips"
              for f in fo["files"]))

    # ── 7. Missing-file auto-clear ──────────────────────────────────────
    alive = write_sound(Path(sc.get_sound_folder()) / "alive.mp3")
    doomed = write_sound(Path(sc.get_sound_folder()) / "doomed.mp3")
    sc.assign_sound(0, 0, alive, "alive")
    sc.assign_sound(0, 1, doomed, "doomed")
    sc.assign_sound(1, 4, alive, "alive-2")
    os.unlink(doomed)
    res2 = sc.scan_sound_folder()
    cleared = res2["cleared"]
    check("vanished file is reported once",
          len(cleared) == 1 and cleared[0]["page"] == 0 and cleared[0]["index"] == 1,
          str(cleared))
    check("vanished slot file is gone", sc.get_slot(0, 1).file_path == "")
    check("vanished slot name is gone", sc.get_slot(0, 1).name == "")
    check("existing slot is untouched", sc.get_slot(0, 0).file_path == alive)
    check("existing slot on another page is untouched", sc.get_slot(1, 4).file_path == alive)

    config = json.loads((sc._config_file).read_text())
    check("auto-clear is persisted",
          config["pages"][0]["slots"][1]["file_path"] == "",
          str(config["pages"][0]["slots"][1]))
    check("second scan reports nothing to clear", sc.scan_sound_folder()["cleared"] == [])

    # ── 8. Preview routing + playing state ──────────────────────────────
    pv_cfg = Path(tempfile.mkdtemp())
    pv = SoundboardBackend(pv_cfg)
    pv.set_sound_folder(str(root))
    afile = str(root / "airhorn.mp3")

    def run_stream(cap):
        pv.set_output_target("pulseforge_stream")
        pv.set_main_mix(True)
        pv.set_master_volume(0.4)
        check("preview_sound returns true with live targets", pv.preview_sound(afile) is True)
        check("preview uses current targets",
              sorted(cap.targets()) == ["pulseforge_gaming", "pulseforge_stream"],
              str(cap.targets()))
        check("preview applies master volume",
              all(abs(float(c[c.index("--volume") + 1]) - 0.4) < 1e-9
                  for c in cap.cmds if "--volume" in c), str(cap.cmds))
        check("is_previewing is true while the child lives", pv.is_previewing() is True)
        check("playing_state reports preview only",
              pv.playing_state() == {"playing": [], "preview": True},
              str(pv.playing_state()))
        pv.stop_preview()
        check("stop_preview silences it", pv.is_previewing() is False)
        check("playing_state goes empty after stop_preview",
              pv.playing_state() == {"playing": [], "preview": False})

    with_popen(run_stream)
    check("preview_sound rejects a missing file", pv.preview_sound("/nope/none.wav") is False)

    def run_aux(cap):
        pv.set_output_target("pulseforge_aux")
        pv.preview_sound(afile)
        check("aux preview plays only the aux bus", cap.targets() == ["pulseforge_aux"],
              str(cap.targets()))
        pv.stop_preview()

    with_popen(run_aux)

    # Slot playback state + stop_all.
    def run_slots(cap):
        s2 = SoundboardBackend(Path(tempfile.mkdtemp()))
        s2.assign_sound(0, 0, afile, "airhorn")
        s2.assign_sound(2, 3, afile, "airhorn-2")
        s2.play_sound(0, 0)
        s2.play_sound(2, 3)
        check("get_playing_slots lists both live slots",
              sorted([(p["page"], p["index"]) for p in s2.get_playing_slots()]) == [(0, 0), (2, 3)],
              str(s2.get_playing_slots()))
        check("playing_state carries slots and preview flag",
              s2.playing_state()["playing"] == s2.get_playing_slots()
              and s2.playing_state()["preview"] is False, str(s2.playing_state()))
        s2.preview_sound(afile)
        stopped = s2.stop_all_sounds()
        check("stop_all_sounds counts stopped slots", stopped == 2, str(stopped))
        check("stop_all_sounds also clears the preview", s2.is_previewing() is False)
        check("playing_state is empty immediately after stop-all",
              s2.playing_state() == {"playing": [], "preview": False},
              str(s2.playing_state()))

    with_popen(run_slots)

    # A dead child is reaped out of the playing list.
    def run_dead(cap):
        s3 = SoundboardBackend(Path(tempfile.mkdtemp()))
        s3.assign_sound(0, 0, afile, "airhorn")
        s3.play_sound(0, 0)
        for p in s3.get_slot(0, 0)._procs:
            p._alive = False
        check("finished clip leaves the playing list", s3.get_playing_slots() == [],
              str(s3.get_playing_slots()))
        check("finished procs are reaped", s3.get_slot(0, 0)._procs == [])

    with_popen(run_dead)

    # ── 9. Frozen interface shape ───────────────────────────────────────
    for name in ("set_output_target", "get_output_target", "set_main_mix", "get_main_mix",
                 "get_sound_folder", "set_sound_folder", "scan_sound_folder",
                 "assign_sound", "preview_sound", "stop_preview", "playing_state"):
        check(f"frozen method exists: {name}", callable(getattr(sbm.SoundboardBackend, name, None)))

    passed = sum(1 for _, ok, _ in _results if ok)
    total = len(_results)
    print(f"\n{'=' * 48}")
    print(f"SUMMARY: {passed}/{total} checks passed")
    print(f"{'=' * 48}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
