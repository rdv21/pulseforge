#!/usr/bin/env python3
"""Headless tests for SoundboardBackend.move_tab — page reorder (SPEC POPOUT §3.1).

Covers: both parallel arrays move together; a page keeps its clips (the whole
slot-list object travels); last_active_tab follows the moved page (or shifts to
keep the SAME page active); out-of-range is refused with no change; from == to
is a no-op; MIN 3 / MAX 16 are NOT enforced by reorder.

Run:  python3 tests/test_soundboard_move.py
Exit code 0 = all checks passed.
"""
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from pulseforge.backend.soundboard import SoundboardBackend  # noqa: E402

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


def load_with_pages(n: int) -> SoundboardBackend:
    """Build a board with ``n`` pages WITHOUT add_tab (may exceed MAX_TABS).

    add_tab() refuses past MAX_TABS=16 (PF-hardening-6 / PF-bug-15), but a board
    loaded from an older/imported config can legitimately hold more, and reorder
    must keep working on it. Written straight to the config file.
    """
    cfg = Path(tempfile.mkdtemp())
    sb_dir = cfg / "soundboard"
    sb_dir.mkdir(parents=True, exist_ok=True)
    pages = [{"slots": [{} for _ in range(9)]} for _ in range(n)]
    (sb_dir / "soundboard.json").write_text(json.dumps({
        "pages": pages,
        "tab_names": [f"Tab {i + 1}" for i in range(n)],
    }))
    return SoundboardBackend(cfg)


def names(sb) -> list:
    return sb.get_tab_names()


def main():
    # ── 1. reorder moves pages AND names together ────────────────────────
    sb = fresh()
    for i in range(3):  # grow to 6 named pages
        sb.add_tab()
    for i, n in enumerate(["A", "B", "C", "D", "E", "F"]):
        sb.rename_tab(i, n)
    check("setup: 6 named pages", names(sb) == ["A", "B", "C", "D", "E", "F"], str(names(sb)))

    ok = sb.move_tab(0, 2)
    check("move_tab(0,2) returns True", ok is True)
    check("names reorder 0->2", names(sb) == ["B", "C", "A", "D", "E", "F"], str(names(sb)))
    check("page count unchanged", sb.get_tab_count() == 6, str(sb.get_tab_count()))

    ok = sb.move_tab(5, 1)
    check("move_tab(5,1) returns True", ok is True)
    check("names reorder 5->1", names(sb) == ["B", "F", "C", "A", "D", "E"], str(names(sb)))

    # ── 2. a page keeps its clips (the slot-list object travels) ─────────
    sb2 = fresh()
    for _ in range(3):
        sb2.add_tab()
    for i, n in enumerate(["P0", "P1", "P2", "P3", "P4", "P5"]):
        sb2.rename_tab(i, n)
    # distinct clip on every page, index 0 and index 4
    for i in range(6):
        sb2.assign_sound(i, 0, f"/tmp/sound_{i}.mp3", f"clip{i}")
        sb2.assign_sound(i, 4, f"/tmp/other_{i}.mp3", f"other{i}")

    moved_page = sb2.pages[0]        # identity of page "P0"
    ok = sb2.move_tab(0, 4)
    check("clips: move(0,4) returns True", ok is True)
    check("clips: name order", names(sb2) == ["P1", "P2", "P3", "P4", "P0", "P5"], str(names(sb2)))
    check("clips: moved page is the SAME slot-list object",
          sb2.pages[4] is moved_page)
    check("clips: travelled clip still on P0/page 4 slot 0",
          sb2.pages[4][0].file_path == "/tmp/sound_0.mp3"
          and sb2.pages[4][0].name == "clip0",
          f"{sb2.pages[4][0].file_path!r}")
    check("clips: travelled second clip intact",
          sb2.pages[4][4].name == "other0")
    check("clips: no other page was corrupted",
          [sb2.pages[i][0].name for i in range(6)] ==
          ["clip1", "clip2", "clip3", "clip4", "clip0", "clip5"],
          str([sb2.pages[i][0].name for i in range(6)]))
    check("clips: 9 slots preserved per page",
          all(len(p) == 9 for p in sb2.pages))

    # ── 3. last_active_tab follows the moved page ────────────────────────
    # (a) moving the ACTIVE page carries the pointer with it
    sb3 = fresh()
    for _ in range(3):
        sb3.add_tab()
    sb3.set_last_active_tab(0)
    ok = sb3.move_tab(0, 2)
    check("active: move of active page allowed", ok is True)
    check("active: pointer followed the page to its new index",
          sb3.get_last_active_tab() == 2, str(sb3.get_last_active_tab()))
    check("active: current_page kept in sync",
          sb3.current_page == 2, str(sb3.current_page))

    # (b) active page sits BETWEEN from and to -> shifts so the SAME page stays active
    sb4 = fresh()
    for _ in range(3):
        sb4.add_tab()
    for i, n in enumerate(["A", "B", "C", "D", "E", "F"]):
        sb4.rename_tab(i, n)
    sb4.set_last_active_tab(2)          # "C"
    sb4.move_tab(0, 4)                  # A -> index 4; C slides 2 -> 1
    check("active: between-page shifted down", sb4.get_last_active_tab() == 1,
          str(sb4.get_last_active_tab()))
    check("active: SAME page ('C') is still the active one",
          names(sb4)[sb4.get_last_active_tab()] == "C",
          str(names(sb4)))

    # (c) reverse direction: to <= active < from -> shifts up
    sb5 = fresh()
    for _ in range(3):
        sb5.add_tab()
    for i, n in enumerate(["A", "B", "C", "D", "E", "F"]):
        sb5.rename_tab(i, n)
    sb5.set_last_active_tab(2)          # "C"
    sb5.move_tab(5, 1)                  # F -> index 1; C slides 2 -> 3
    check("active: between-page shifted up (reverse)", sb5.get_last_active_tab() == 3,
          str(sb5.get_last_active_tab()))
    check("active: SAME page ('C') still active (reverse)",
          names(sb5)[sb5.get_last_active_tab()] == "C", str(names(sb5)))

    # (d) active page outside the move window never changes identity
    sb6 = fresh()
    for _ in range(3):
        sb6.add_tab()
    for i, n in enumerate(["A", "B", "C", "D", "E", "F"]):
        sb6.rename_tab(i, n)
    sb6.set_last_active_tab(5)          # "F"
    sb6.move_tab(0, 3)
    check("active: untouched page keeps its index", sb6.get_last_active_tab() == 5,
          str(sb6.get_last_active_tab()))
    check("active: untouched page keeps its identity",
          names(sb6)[5] == "F", str(names(sb6)))

    # ── 4. out-of-range is refused, nothing changes ──────────────────────
    sb7 = fresh()
    for i, n in enumerate(["A", "B", "C"]):
        sb7.rename_tab(i, n)
    sb7.assign_sound(1, 2, "/tmp/x.mp3", "x")
    sb7.set_last_active_tab(1)
    for bad in ((0, 3), (3, 0), (-1, 1), (1, -1), (99, 0), (0, 99)):
        before = names(sb7)
        ok = sb7.move_tab(*bad)
        check(f"refuse out-of-range {bad}", ok is False, f"got {ok}")
        check(f"refuse {bad} changes nothing",
              names(sb7) == before and sb7.get_last_active_tab() == 1
              and sb7.pages[1][2].name == "x",
              str(names(sb7)))

    # ── 5. from == to is a no-op success ─────────────────────────────────
    sb8 = fresh()
    for i, n in enumerate(["A", "B", "C"]):
        sb8.rename_tab(i, n)
    sb8.set_last_active_tab(2)
    before = names(sb8)
    ok = sb8.move_tab(1, 1)
    check("no-op move returns True", ok is True, f"got {ok}")
    check("no-op move changes nothing",
          names(sb8) == before and sb8.get_last_active_tab() == 2, str(names(sb8)))

    # ── 6. reorder is always allowed (MIN 3 / MAX 16 do not apply) ───────
    sb9 = fresh()
    check("at MIN_TABS (3) a move is allowed",
          sb9.get_tab_count() == 3 and sb9.move_tab(0, 2) is True)
    # Built from a config, not add_tab: add_tab now caps at 16, but an
    # oversized (older/imported) board must still reorder.
    sb10 = load_with_pages(23)            # 23 pages — far past MAX 16
    check("past MAX 16 (23 pages) a move is still allowed",
          sb10.get_tab_count() == 23 and sb10.move_tab(0, 22) is True)
    check("past MAX 16 the order actually changed",
          sb10.get_tab_names()[-1] == "Tab 1", str(sb10.get_tab_names()[-1]))

    # ── 7. persists (prove a write by reading it back) ───────────────────
    cfg = Path(tempfile.mkdtemp())
    a = SoundboardBackend(cfg)
    for i, n in enumerate(["One", "Two", "Three"]):
        a.rename_tab(i, n)
    a.assign_sound(0, 0, "/tmp/keep.mp3", "keep")
    a.set_last_active_tab(0)
    a.move_tab(0, 2)
    raw = json.loads((cfg / "soundboard" / "soundboard.json").read_text())
    check("persist: tab_names order written",
          raw.get("tab_names") == ["Two", "Three", "One"], str(raw.get("tab_names")))
    check("persist: last_active_tab written", raw.get("last_active_tab") == 2,
          str(raw.get("last_active_tab")))
    b = SoundboardBackend(cfg)
    check("persist: order round-trips", b.get_tab_names() == ["Two", "Three", "One"],
          str(b.get_tab_names()))
    check("persist: active round-trips", b.get_last_active_tab() == 2,
          str(b.get_last_active_tab()))
    check("persist: clip stayed bound to its page",
          b.pages[2][0].name == "keep", b.pages[2][0].name)

    print()
    print(f"PASSED: {_pass}   FAILED: {_fail}")
    print("RESULT:", "PASS" if _fail == 0 else "FAIL")
    return 1 if _fail else 0


if __name__ == "__main__":
    sys.exit(main())
