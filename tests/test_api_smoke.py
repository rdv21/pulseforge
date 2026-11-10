"""Static-guard tests for ``tools/api_smoke.py`` (PF-bug-7, PF-architecture-6).

These are pure text-inspection tests: they build a tiny throwaway "repo" under
``tmp_path`` and prove each static check FAILS on a planted mismatch and PASSES
on a clean tree. The live HTTP sweep is not exercised here (it needs a running
app); ``--static-only`` is what ``make gate`` runs.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tools import api_smoke

REPO_ROOT = Path(__file__).resolve().parent.parent


# ─── minimal fixture repo ────────────────────────────────────────────────────

MAIN_PY = """\
class PulseForgeBridge(QObject):
    def playSound(self, page, index):
        pass

    def getSoundboardSlots(self, page):
        return []

    def stopAllSounds(self):
        pass
"""

SOUNDBOARD_PY = """\
class SoundboardBackend:
    def play_sound(self):
        pass

    def stop_all_sounds(self):
        pass
"""

WEB_SERVER_PY = """\
def handle(path, method):
    if path == "/api/soundboard/play" and method == "POST":
        bridge.playSound(0, 0)
        return {"status": "ok"}
    if path == "/api/soundboard/slots" and method == "GET":
        return {"slots": bridge.getSoundboardSlots(0)}
    return None
"""

WEB_JS = """\
postR("/api/soundboard/play", {});
getR("/api/soundboard/slots");
"""


def make_repo(tmp_path: Path, *, main_py: str = MAIN_PY,
              web_server_py: str = WEB_SERVER_PY,
              web_js: str = WEB_JS,
              soundboard_py: str = SOUNDBOARD_PY) -> Path:
    repo = tmp_path / "repo"
    (repo / "pulseforge" / "backend").mkdir(parents=True)
    (repo / "pulseforge" / "web" / "js").mkdir(parents=True)
    (repo / "pulseforge" / "main.py").write_text(main_py)
    (repo / "pulseforge" / "backend" / "soundboard.py").write_text(soundboard_py)
    (repo / "pulseforge" / "backend" / "web_server.py").write_text(web_server_py)
    (repo / "pulseforge" / "web" / "js" / "panel.js").write_text(web_js)
    return repo


# ─── clean tree ──────────────────────────────────────────────────────────────

def test_static_guard_passes_on_clean_fixture(tmp_path):
    repo = make_repo(tmp_path)
    assert api_smoke.run_static_guard(repo) == []


def test_static_guard_passes_on_real_repo():
    """The live repository must pass — this is what keeps `make gate` green."""
    assert api_smoke.run_static_guard(REPO_ROOT) == []


def test_bridge_calls_are_actually_derived(tmp_path):
    """Sanity: the fixture has the bridge calls we think it does."""
    repo = make_repo(tmp_path)
    calls = api_smoke.BRIDGE_CALL_RE.findall(
        (repo / "pulseforge" / "backend" / "web_server.py").read_text())
    assert sorted(set(calls)) == ["getSoundboardSlots", "playSound"]


# ─── check (b): web_server.py -> main.py bridge slots ────────────────────────

def test_unknown_bridge_slot_is_caught(tmp_path):
    """A web_server call to a bridge method main.py does not define FAILs."""
    repo = make_repo(tmp_path, web_server_py=WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        'bridge.playSound(0, 0)\n        bridge.renamedSlot()'))
    fails = api_smoke.check_bridge_slots(repo)
    assert fails == ["bridge:renamedSlot"]


def test_renamed_bridge_slot_is_caught(tmp_path):
    """Dropping/renaming a slot in main.py FAILs the web_server guard."""
    repo = make_repo(tmp_path, main_py=MAIN_PY.replace(
        "def getSoundboardSlots", "def getSoundboardSlotsRenamed"))
    fails = api_smoke.check_bridge_slots(repo)
    assert fails == ["bridge:getSoundboardSlots"]


def test_self_bridge_call_is_scanned(tmp_path):
    """`self._bridge.<name>(` call sites are scanned too."""
    repo = make_repo(tmp_path, web_server_py=WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        'self._bridge.playSound(0, 0)\n        self._bridge.ghost()'))
    fails = api_smoke.check_bridge_slots(repo)
    assert fails == ["bridge:ghost"]


def test_bridge_check_not_masked_by_local_assignment(tmp_path):
    """N1: a local variable / defaulted param of the same name must NOT make a
    renamed bridge slot look defined (the oracle is defs + real class attrs)."""
    main_py = MAIN_PY.replace("def getSoundboardSlots", "def getSoundboardSlotsRenamed")
    main_py = main_py.replace(
        "    def playSound(self, page, index):\n        pass",
        "    def playSound(self, page, index):\n"
        "        getSoundboardSlots = None  # unrelated local, same spelling\n"
        "        pass")
    repo = make_repo(tmp_path, main_py=main_py)
    assert api_smoke.check_bridge_slots(repo) == ["bridge:getSoundboardSlots"]


def test_bridge_defaulted_param_does_not_mask(tmp_path):
    """N1: a defaulted parameter of the same spelling must not mask a rename."""
    main_py = MAIN_PY.replace("def getSoundboardSlots", "def getSoundboardSlotsRenamed")
    main_py = main_py.replace(
        "    def playSound(self, page, index):",
        "    def playSound(self, page, index, getSoundboardSlots=None):")
    repo = make_repo(tmp_path, main_py=main_py)
    assert api_smoke.check_bridge_slots(repo) == ["bridge:getSoundboardSlots"]


def test_bridge_real_class_attribute_resolves(tmp_path):
    """A real class-level attribute is a valid member (not a masking case)."""
    main_py = MAIN_PY.replace(
        "class PulseForgeBridge(QObject):",
        "class PulseForgeBridge(QObject):\n    legacyAlias = None")
    web = WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        'bridge.playSound(0, 0)\n        bridge.legacyAlias()')
    repo = make_repo(tmp_path, main_py=main_py, web_server_py=web)
    assert api_smoke.check_bridge_slots(repo) == []


# ─── check (a): main.py -> soundboard.py (existing check, regression-guarded) ─

def test_soundboard_slot_rename_is_caught(tmp_path):
    main_py = MAIN_PY.replace(
        "def playSound(self, page, index):",
        "def playSound(self, page, index):\n        self._soundboard.vanished()")
    repo = make_repo(tmp_path, main_py=main_py)
    fails = api_smoke.check_soundboard_slots(repo)
    assert fails == ["soundboard:vanished"]


def test_soundboard_check_is_strict_defs_only(tmp_path):
    """N5 restored: an assignment of the same name must NOT satisfy a
    `self._soundboard.<name>()` call — the soundboard check is defs-only."""
    main_py = ("class PulseForgeBridge(QObject):\n"
               "    def use(self):\n"
               "        self._soundboard.play_sound()\n")
    soundboard_py = ("class SoundboardBackend:\n"
                     "    play_sound = None  # class attr, NOT a def\n"
                     "    def play_sound_renamed(self):\n"
                     "        pass\n")
    repo = make_repo(tmp_path, main_py=main_py, soundboard_py=soundboard_py)
    assert api_smoke.check_soundboard_slots(repo) == ["soundboard:play_sound"]


# ─── check (c): getattr feature-detect probes ────────────────────────────────

def test_unknown_getattr_probe_is_caught(tmp_path):
    repo = make_repo(tmp_path, web_server_py=WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        'bridge.playSound(0, 0)\n        '
        'probe = getattr(bridge, "ghostSlot", None)'))
    fails = api_smoke.check_getattr_probes(repo)
    assert any("ghostSlot" in f for f in fails)


def test_private_getattr_probe_is_skipped(tmp_path):
    repo = make_repo(tmp_path, web_server_py=WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        'bridge.playSound(0, 0)\n        '
        'cfg = getattr(bridge, "_config", None)'))
    assert api_smoke.check_getattr_probes(repo) == []


def test_expected_absent_probe_is_skipped(tmp_path):
    """The documented `bridge.stopAllSounds` probe does not FAIL the guard."""
    repo = make_repo(tmp_path, web_server_py=WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        'bridge.playSound(0, 0)\n        '
        'sa = getattr(bridge, "stopAllSounds", None)'))
    assert api_smoke.check_getattr_probes(repo) == []
    assert "bridge.stopAllSounds" in api_smoke.EXPECTED_ABSENT_PROBES


def test_sb_getattr_probe_is_checked(tmp_path):
    repo = make_repo(tmp_path, web_server_py=WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        'bridge.playSound(0, 0)\n        '
        'fn = getattr(sb, "no_such_backend_method", None)'))
    fails = api_smoke.check_getattr_probes(repo)
    assert any("no_such_backend_method" in f for f in fails)


def test_single_quoted_getattr_probe_is_caught(tmp_path):
    """N2: `getattr(bridge, 'ghost')` with single quotes must be visible."""
    repo = make_repo(tmp_path, web_server_py=WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        "bridge.playSound(0, 0)\n        "
        "p = getattr(bridge, 'ghostSingleQuoted', None)"))
    fails = api_smoke.check_getattr_probes(repo)
    assert any("ghostSingleQuoted" in f for f in fails)


def test_dynamic_getattr_probe_is_reported_not_failed(tmp_path, capsys):
    """A non-literal probe name cannot be resolved; it is reported, not failed."""
    repo = make_repo(tmp_path, web_server_py=WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        'bridge.playSound(0, 0)\n        '
        'p = getattr(bridge, some_runtime_name, None)'))
    assert api_smoke.check_getattr_probes(repo) == []
    out = capsys.readouterr().out
    assert "dynamic name" in out
    assert "some_runtime_name" in out


def test_getattr_probe_masked_by_wrong_class_is_caught(tmp_path):
    """N1: a def in an UNRELATED class must not satisfy an sb probe (class-scoped)."""
    soundboard_py = ("class ClipSessionStore:\n"
                     "    def forget_session(self, sid):\n"
                     "        return None\n"
                     "\n"
                     "class SoundboardBackend:\n"
                     "    def play_sound(self):\n"
                     "        pass\n")
    web = WEB_SERVER_PY.replace(
        'bridge.playSound(0, 0)',
        'bridge.playSound(0, 0)\n        '
        'fn = getattr(sb, "forget_session", None)')
    repo = make_repo(tmp_path, soundboard_py=soundboard_py, web_server_py=web)
    fails = api_smoke.check_getattr_probes(repo)
    assert any("forget_session" in f for f in fails)


# ─── check (d): route integrity + client cross-check ─────────────────────────

def test_client_target_without_route_is_caught(tmp_path):
    repo = make_repo(tmp_path, web_js=WEB_JS + 'postR("/api/ghost/route", {});\n')
    fails = api_smoke.check_routes_and_client(repo)
    assert any("ghost/route" in f for f in fails)


def test_client_method_mismatch_is_caught(tmp_path):
    """GET used client-side on a POST-only route is a FAIL."""
    repo = make_repo(tmp_path, web_js='getR("/api/soundboard/play");\n')
    fails = api_smoke.check_routes_and_client(repo)
    assert any("GET /api/soundboard/play" in f for f in fails)


def test_quietget_method_mismatch_is_caught(tmp_path):
    """N3: `quietGet(...)` (4 live sites) must be method-typed, not bypassed."""
    repo = make_repo(tmp_path, web_js='quietGet("/api/soundboard/play");\n')
    fails = api_smoke.check_routes_and_client(repo)
    assert any("GET /api/soundboard/play" in f for f in fails)
    assert any("quietGet" in f for f in fails)


def test_single_quoted_client_literal_is_caught(tmp_path):
    """N3: a single-quoted ghost target must be visible to the cross-check."""
    repo = make_repo(tmp_path, web_js=WEB_JS + "postR('/api/ghost/singleQuoted');\n")
    fails = api_smoke.check_routes_and_client(repo)
    assert any("ghost/singleQuoted" in f for f in fails)


def test_server_only_route_is_informational_not_fail(tmp_path, capsys):
    """N4: the cross-check is one-directional — a server route no client calls
    is reported as INFO and must NOT fail the gate."""
    ws = WEB_SERVER_PY.replace(
        "    return None\n",
        '    if path == "/api/ghost/serverOnly" and method == "POST":\n'
        '        return {"status": "ok"}\n    return None\n')
    repo = make_repo(tmp_path, web_server_py=ws)
    assert api_smoke.check_routes_and_client(repo) == []
    out = capsys.readouterr().out
    assert "server route(s) matched by no client literal" in out
    assert "/api/ghost/serverOnly" in out


def test_dynamic_prefix_literal_is_skipped(tmp_path):
    repo = make_repo(tmp_path, web_js=WEB_JS + 'post("/api/mic/" + k, {});\n')
    assert api_smoke.check_routes_and_client(repo) == []


def test_duplicate_route_is_caught(tmp_path):
    dup = WEB_SERVER_PY.replace(
        '    return None\n',
        '    if path == "/api/soundboard/play" and method == "POST":\n'
        '        return {"status": "ok"}\n    return None\n')
    repo = make_repo(tmp_path, web_server_py=dup)
    fails = api_smoke.check_routes_and_client(repo)
    assert any("duplicate route" in f for f in fails)


def test_empty_handler_is_caught(tmp_path):
    empty = WEB_SERVER_PY.replace(
        '        return {"status": "ok"}\n',
        '        pass\n')
    repo = make_repo(tmp_path, web_server_py=empty)
    fails = api_smoke.check_routes_and_client(repo)
    assert any("empty handler" in f for f in fails)


# ─── exit-code contract ──────────────────────────────────────────────────────

def test_static_only_exit_code_nonzero_on_failure(tmp_path, monkeypatch):
    """main() returns 1 when any static check FAILs, 0 on the real clean tree."""
    repo = make_repo(tmp_path, web_js=WEB_JS + 'postR("/api/ghost/route");\n')
    monkeypatch.setattr(api_smoke, "find_repo", lambda explicit: repo)
    monkeypatch.setattr("sys.argv", ["api_smoke.py", "--static-only"])
    assert api_smoke.main() == 1
