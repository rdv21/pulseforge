"""Shared pytest bootstrap for the PulseForge test suite.

Two jobs:

1. Make the repository root importable as the `pulseforge` package, so tests
   can `import pulseforge.backend...` without an install step (the package is
   laid out flat at the repo root).
2. Keep the legacy standalone `tests/test_soundboard_*.py` scripts out of
   pytest's direct collection. Those are full programs (each prints PASS/FAIL
   and exits non-zero on failure) and are run as subprocesses by
   `tests/test_legacy_suite.py`, which is the single source of truth for the
   list below.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

TESTS_DIR = Path(__file__).resolve().parent

# Legacy standalone scripts. `tests/test_legacy_suite.py` imports this list.
LEGACY_SCRIPTS = [
    "test_soundboard_fileedit.py",
    "test_soundboard_move.py",
    "test_soundboard_output.py",
    "test_soundboard_sessions.py",
    "test_soundboard_tabs.py",
    "test_soundboard_volume.py",
]

# Do not import the legacy scripts directly — run them as subprocesses instead.
collect_ignore = [name for name in LEGACY_SCRIPTS if (TESTS_DIR / name).is_file()]
