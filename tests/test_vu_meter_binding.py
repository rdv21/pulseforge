#!/usr/bin/env python3
"""Headless tests for VU meter source binding (BUG: channel meters reading the mic).

Two defects are covered:

1. ``MonitorProcess._redirect_to_monitor`` matched its pw-cat with a SUBSTRING
   test over the whole ``pactl list source-outputs`` block. A block belonging to
   a DIFFERENT stream that merely mentions our tag could be chosen, moving the
   wrong stream. It now matches the exact ``application.name`` (mirroring
   ``SoundboardChannel._redirect_to_monitor``).

2. The startup redirect is best-effort (1 s wait, then 3x 0.5 s) and nothing
   ever re-checked it. A monitor is started WITHOUT ``--target`` — PulseAudio
   compat monitor sources cannot be named as a target — so until that move lands
   the stream records the DEFAULT source, and PulseForge sets the default to
   ``pulseforge.mic.processed``. A lost race therefore left a CHANNEL meter
   reading the MIC for the life of the process. ``VUMeterPoller._verify_bindings``
   now re-asserts each binding on a cadence.

Run:  python3 tests/test_vu_meter_binding.py
Exit code 0 = all checks passed.
"""
import sys
import unittest.mock as mock
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from pulseforge.backend.vu_meter import MonitorProcess, VUMeterPoller  # noqa: E402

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


class Result:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


# Two source-outputs. #100 is a DIFFERENT stream (app tag ..._aux) whose block
# happens to mention the game tag; #200 is the game stream itself. A substring
# match picks #100 and moves the wrong stream; an exact match picks #200.
SRC_OUTPUTS_DECOY = """Source Output #100
	Client: 1
	Source: 999
		application.name = "pulseforge_vu_pulseforge_aux"
		media.name = "pulseforge_vu_pulseforge_game"

Source Output #200
	Client: 2
	Source: 111
		application.name = "pulseforge_vu_pulseforge_game"
		media.name = "-"
"""

# One game monitor stream sitting on the MIC source (the bug), plus one already
# correctly on its own monitor.
SRC_OUTPUTS_DRIFTED = """Source Output #300
	Client: 3
	Source: 900
		application.name = "pulseforge_vu_pulseforge_game"

Source Output #301
	Client: 4
	Source: 901
		application.name = "pulseforge_vu_pulseforge_chat"
"""

SHORT_SOURCES = (
    "900\tpulseforge.mic.processed\n"
    "901\tpulseforge_chat.monitor\n"
)


def test_exact_tag_match():
    print("\n-- exact-tag match in _redirect_to_monitor --")
    mon = MonitorProcess("pulseforge_game")
    moved = []

    def fake_run(cmd, **kw):
        if cmd[:3] == ["pactl", "list", "source-outputs"]:
            return Result(stdout=SRC_OUTPUTS_DECOY)
        if cmd[:2] == ["pactl", "move-source-output"]:
            moved.append((cmd[2], cmd[3]))
            return Result(returncode=0)
        return Result()

    with mock.patch("pulseforge.backend.vu_meter.subprocess.run", fake_run):
        ok = mon._redirect_to_monitor()

    check("redirect reported success", ok is True)
    check(
        "moved the EXACT tag block (#200), not the decoy (#100)",
        moved == [("200", "pulseforge_game.monitor")],
        f"moved={moved}",
    )


def test_watchdog_rebinds_drifted_monitor():
    print("\n-- _verify_bindings re-binds a metre stuck on the mic --")
    poller = VUMeterPoller()
    game = MonitorProcess("pulseforge_game")
    chat = MonitorProcess("pulseforge_chat")
    poller._monitors = {10: game, 11: chat}

    moved = []

    def fake_run(cmd, **kw):
        if cmd[:3] == ["pactl", "list", "source-outputs"]:
            return Result(stdout=SRC_OUTPUTS_DRIFTED)
        if cmd[:3] == ["pactl", "list", "short"]:
            return Result(stdout=SHORT_SOURCES)
        if cmd[:2] == ["pactl", "move-source-output"]:
            moved.append((cmd[2], cmd[3]))
            return Result(returncode=0)
        return Result()

    with mock.patch("pulseforge.backend.vu_meter.subprocess.run", fake_run):
        poller._verify_bindings()

    check(
        "drifted game stream was re-bound to its own monitor",
        ("300", "pulseforge_game.monitor") in moved,
        f"moved={moved}",
    )
    check(
        "correctly-bound chat stream was left alone",
        not any(idx == "301" for idx, _ in moved),
        f"moved={moved}",
    )
    check(
        "no spurious moves beyond the one drifted stream",
        len(moved) == 1,
        f"moved={moved}",
    )


def test_watchdog_noop_when_healthy():
    print("\n-- _verify_bindings is a no-op when all bindings are correct --")
    poller = VUMeterPoller()
    poller._monitors = {10: MonitorProcess("pulseforge_chat")}

    healthy = """Source Output #400
	Client: 5
	Source: 901
		application.name = "pulseforge_vu_pulseforge_chat"
"""
    moved = []

    def fake_run(cmd, **kw):
        if cmd[:3] == ["pactl", "list", "source-outputs"]:
            return Result(stdout=healthy)
        if cmd[:3] == ["pactl", "list", "short"]:
            return Result(stdout=SHORT_SOURCES)
        if cmd[:2] == ["pactl", "move-source-output"]:
            moved.append(cmd)
            return Result(returncode=0)
        return Result()

    with mock.patch("pulseforge.backend.vu_meter.subprocess.run", fake_run):
        poller._verify_bindings()

    check("no move issued for a healthy binding", moved == [], f"moved={moved}")


if __name__ == "__main__":
    test_exact_tag_match()
    test_watchdog_rebinds_drifted_monitor()
    test_watchdog_noop_when_healthy()
    print(f"\n{_pass} passed, {_fail} failed")
    sys.exit(1 if _fail else 0)
