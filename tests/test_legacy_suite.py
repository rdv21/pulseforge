"""Pytest bridge for the hand-rolled `tests/test_soundboard_*.py` legacy scripts.

Those scripts are standalone programs: each defines a local `check()` helper,
prints PASS/FAIL lines, and exits via `sys.exit(main())`. Rewriting them risks
the very behaviour they guard, so this module instead runs each one in a
subprocess and asserts a zero exit code — which lets `pytest` (and therefore
`make gate`) cover them unchanged.

New tests should be written as normal pytest functions in their own files.
This shim exists only for the legacy scripts and should be deleted once they
are converted.

Scripts that are not present yet (still on an unmerged branch) are skipped
rather than failed, so this stays green on `main` and on feature branches.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from conftest import LEGACY_SCRIPTS, REPO_ROOT, TESTS_DIR

# The legacy scripts only exercise in-memory models and must not touch
# PipeWire. Cap runtime so a regression that deadlocks fails fast instead of
# stalling CI.
TIMEOUT_SECONDS = 180


def _present() -> list[Path]:
    return [TESTS_DIR / name for name in LEGACY_SCRIPTS if (TESTS_DIR / name).is_file()]


@pytest.mark.parametrize("script", _present(), ids=lambda p: p.name)
def test_legacy_script(script: Path) -> None:
    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=TIMEOUT_SECONDS,
        cwd=str(REPO_ROOT),
    )
    if proc.returncode != 0:
        pytest.fail(
            f"{script.name} exited {proc.returncode}\n"
            f"--- stdout (tail) ---\n{proc.stdout[-4000:]}\n"
            f"--- stderr (tail) ---\n{proc.stderr[-4000:]}"
        )
