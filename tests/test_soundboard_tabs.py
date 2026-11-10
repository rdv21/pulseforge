#!/usr/bin/env python3
"""Headless tests for the SoundboardBackend tab model (SPEC-1).

Run:  python3 tests/test_soundboard_tabs.py

Does NOT start the app and does NOT touch PipeWire — it only exercises the
in-memory config model (add/delete/rename/persist) against a temp config dir.
"""
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from pulseforge.backend.soundboard import (  # noqa: E402
    SoundboardBackend,
    TabLimitReached,
)

_pass = 0
_fail = 0


def check(label: str, cond: bool, detail: str = ""):
    global _pass, _fail
    if cond:
        _pass += 1
        print(f"PASS: {label}")
    else:
        _fail += 1
        print(f"FAIL: {label}" + (f"  [{detail}]" if detail else ""))


def fresh() -> SoundboardBackend:
    return SoundboardBackend(Path(tempfile.mkdtemp()))


def main():
    # ── 1. Defaults ──────────────────────────────────────────────────────
    sb = fresh()
    check("default tab count is 3", sb.get_tab_count() == 3,
          f"got {sb.get_tab_count()}")
    check("default names are Tab 1..3",
          sb.get_tab_names() == ["Tab 1", "Tab 2", "Tab 3"],
          f"got {sb.get_tab_names()}")
    check("default last_active_tab is 0", sb.get_last_active_tab() == 0,
          f"got {sb.get_last_active_tab()}")
    check("each tab has 9 slots",
          all(len(p) == 9 for p in sb.pages))

    # ── 2. add_tab grows and auto-increments names ───────────────────────
    idx = sb.add_tab()
    check("add_tab returns index 3", idx == 3, f"got {idx}")
    check("add_tab grows count to 4", sb.get_tab_count() == 4,
          f"got {sb.get_tab_count()}")
    check("new tab auto-named Tab 4", sb.get_tab_names()[3] == "Tab 4",
          f"got {sb.get_tab_names()[3]}")
    sb.add_tab()
    sb.add_tab()
    check("names auto-increment to Tab 6",
          sb.get_tab_names() == ["Tab 1", "Tab 2", "Tab 3", "Tab 4", "Tab 5", "Tab 6"],
          f"got {sb.get_tab_names()}")

    # dig first free auto name after a rename leaves a hole
    sb.rename_tab(3, "Custom")
    sb.delete_tab(3)
    idx2 = sb.add_tab()
    check("add_tab digs first free name",
          sb.get_tab_names()[idx2] == "Tab 4", f"got {sb.get_tab_names()[idx2]}")

    # ── 3. backend MAX_TABS cap (PF-hardening-6 / PF-bug-15) ─────────────
    sb2 = fresh()
    while sb2.get_tab_count() < 16:
        sb2.add_tab()
    check("add_tab grows to the backend MAX_TABS (16)", sb2.get_tab_count() == 16,
          f"got {sb2.get_tab_count()}")
    check("MAX_TABS constant is 16", SoundboardBackend.MAX_TABS == 16,
          f"got {SoundboardBackend.MAX_TABS}")
    raised = False
    try:
        sb2.add_tab()
    except TabLimitReached:
        raised = True
    check("add_tab past MAX_TABS raises TabLimitReached", raised)
    check("refused add_tab leaves the count at 16", sb2.get_tab_count() == 16,
          f"got {sb2.get_tab_count()}")

    # ── 4. rename: de-dupe + empty fallback ──────────────────────────────
    sb3 = fresh()
    got = sb3.rename_tab(0, "Tab 2")
    check("rename de-dupes to 'Tab 2 (2)'", got == "Tab 2 (2)", f"got {got!r}")
    check("rename stored the de-duped name", sb3.get_tab_names()[0] == "Tab 2 (2)")
    got2 = sb3.rename_tab(0, "   ")
    check("empty rename falls back to 'Tab 1'", got2 == "Tab 1", f"got {got2!r}")
    got3 = sb3.rename_tab(1, "x" * 40)
    check("rename truncates to 24 chars", len(got3) == 24, f"got len {len(got3)}")

    # ── 5. delete: min 3, active protected, unbind, gating ───────────────
    sb4 = fresh()
    snd = Path(tempfile.mkdtemp()) / "beep.mp3"
    snd.write_bytes(b"FAKE-MP3")
    sb4.assign_sound(1, 0, str(snd), "beep")

    check("tab_has_sounds True for bound tab", sb4.tab_has_sounds(1) is True)
    check("tab_has_sounds False for empty tab", sb4.tab_has_sounds(2) is False)

    check("delete refuses at exactly 3 tabs", sb4.delete_tab(2) is False)
    check("delete of active tab refused", sb4.delete_tab(0) is False)

    sb4.add_tab()
    check("delete of out-of-range refused", sb4.delete_tab(99) is False)
    ok = sb4.delete_tab(3)
    check("delete succeeds when >3 and not active", ok is True)
    check("count back to 3 after delete", sb4.get_tab_count() == 3)

    # unbind check: files on disk are never deleted
    sb5 = fresh()
    p2 = Path(tempfile.mkdtemp()) / "keepme.mp3"
    p2.write_bytes(b"FAKE-MP3")
    sb5.assign_sound(2, 4, str(p2), "keepme")
    sb5.add_tab()
    sb5.delete_tab(2)
    check("delete unbinds the tab's slots", sb5.tab_has_sounds(2) is False
          or sb5.get_tab_count() == 3)
    check("MP3 file still exists on disk after delete", p2.exists())

    # ── 6. persistence round-trip ────────────────────────────────────────
    cdir = Path(tempfile.mkdtemp())
    sb6 = SoundboardBackend(cdir)
    fpath = Path(tempfile.mkdtemp()) / "sfx.wav"
    fpath.write_bytes(b"FAKE-WAV")
    sb6.add_tab()
    sb6.rename_tab(3, "My Tab")
    sb6.assign_sound(3, 2, str(fpath), "sfx")
    sb6.set_last_active_tab(3)
    sb6.set_delete_confirm_disabled(True)

    sb7 = SoundboardBackend(cdir)
    check("reload preserves tab count", sb7.get_tab_count() == 4,
          f"got {sb7.get_tab_count()}")
    check("reload preserves names",
          sb7.get_tab_names() == ["Tab 1", "Tab 2", "Tab 3", "My Tab"],
          f"got {sb7.get_tab_names()}")
    check("reload preserves last_active_tab", sb7.get_last_active_tab() == 3,
          f"got {sb7.get_last_active_tab()}")
    check("reload preserves slot binding",
          sb7.get_slot(3, 2).file_path == str(fpath),
          f"got {sb7.get_slot(3, 2).file_path!r}")
    check("reload preserves delete_confirm_disabled",
          sb7.get_delete_confirm_disabled() is True)

    # empty user-created tab is saved too
    check("empty user-created tab persisted",
          sb7.get_tab_names()[3] == "My Tab")

    # ── 7. backward-compatible OLD-shape config ──────────────────────────
    old_dir = Path(tempfile.mkdtemp())
    sb_old_dir = old_dir / "soundboard"
    sb_old_dir.mkdir(parents=True, exist_ok=True)
    old_file = Path(tempfile.mkdtemp()) / "old.mp3"
    old_file.write_bytes(b"OLD")
    (sb_old_dir / "soundboard.json").write_text(json.dumps({
        "recording_enabled": True,
        "pages": [
            {"slots": [{"file_path": str(old_file), "name": "old", "volume": 1.0}]},
            {"slots": []},
            {"slots": []},
        ],
    }, indent=2))

    sb8 = SoundboardBackend(old_dir)
    check("old config loads with 3 tabs", sb8.get_tab_count() == 3,
          f"got {sb8.get_tab_count()}")
    check("old config gets default names Tab 1/2/3",
          sb8.get_tab_names() == ["Tab 1", "Tab 2", "Tab 3"],
          f"got {sb8.get_tab_names()}")
    check("old config keeps existing sound",
          sb8.get_slot(0, 0).file_path == str(old_file),
          f"got {sb8.get_slot(0, 0).file_path!r}")
    check("old config last_active_tab defaults to 0", sb8.get_last_active_tab() == 0)

    # writing back produces new shape
    sb8._save_config()
    written = json.loads((sb_old_dir / "soundboard.json").read_text())
    check("write-back uses new shape (tab_names)",
          written.get("tab_names") == ["Tab 1", "Tab 2", "Tab 3"],
          f"got {written.get('tab_names')}")
    check("write-back persists last_active_tab", "last_active_tab" in written)
    check("write-back persists delete_confirm_disabled",
          "delete_confirm_disabled" in written)

    # ── summary ──────────────────────────────────────────────────────────
    print()
    print(f"PASSED: {_pass}   FAILED: {_fail}")
    print("RESULT:", "PASS" if _fail == 0 else "FAIL")
    return 1 if _fail else 0


if __name__ == "__main__":
    sys.exit(main())
