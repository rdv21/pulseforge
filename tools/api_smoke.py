#!/usr/bin/env python3
"""api_smoke.py — read-only API route smoke guard for PulseForge.

WHY THIS EXISTS
---------------
A build regression silently DELETED a two-line method
(`is_recording_enabled`) from `pulseforge/backend/soundboard.py` while an
unrelated method was inserted a few lines away. The route
GET `/api/soundboard/recording` then dispatched to a bridge slot that called
the now-missing method and the request 500'd with an `AttributeError` (the
generic `{"error": "Unknown endpoint: ..."}` shape), and nobody noticed until
it was caught by hand. This script is the repeatable guard so that:

  * a dropped/renamed handler method, or
  * a broken GET route (non-200, or a 500 "Unknown endpoint" masquerading as
    a real answer),

is caught automatically instead of shipping.

WHAT IT DOES
------------
1. ROUTE SMOKE (live): derives the read-route list from the actual route names
   in `pulseforge/backend/web_server.py` (every `path == "/api/..."` guarded by
   `method == "GET"`), so new routes are added in exactly one place — the
   server. It then GETs each against the RUNNING app (default
   http://127.0.0.1:8765) and reports any non-200 (or a 500
   "Unknown endpoint" body) as FAIL, with the response body.

2. STATIC BRIDGE GUARD (no app needed): scans `pulseforge/main.py` for every
   `self._soundboard.<name>(` call and asserts each `<name>` is `def`-ined in
   `pulseforge/backend/soundboard.py`. This is *exactly* the class of bug that
   shipped (a bridge slot calling a method that no longer exists) and it is
   caught without starting the app.

SAFETY
------
Read-only. GET only — never POST. Never touches a user file or pad. Never
restarts the app. Static guard is pure text inspection.

USAGE
-----
    python3 tools/api_smoke.py                 # sweep live app + static guard
    python3 tools/api_smoke.py --base-url URL  # override app base URL
    python3 tools/api_smoke.py --repo PATH     # override repo root
    python3 tools/api_smoke.py --static-only   # skip the live sweep (no app)

`make gate` runs `--static-only`, because that needs no running app and CI has
none. The live sweep is for manual/local use against a running PulseForge.

Exit status: 0 if every route and every bridge call is OK, 1 on any FAIL.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BASE_URL = "http://127.0.0.1:8765"

# Routes that are GET-shaped on the wire but intentionally NOT 200. Each entry
# is (expected_code, reason). They still FAIL on any other code. Keep this list
# tiny and documented: a non-200 that is not listed here is a FAIL.
EXPECTED_EXCEPTIONS = {
    "/api/host/open-file": (
        405,
        "POST-only host dialog; GET deliberately returns 405, not a 500 "
        "(see web_server.py, CLIP-EDITOR REDESIGN §10A)",
    ),
}

ROUTE_RE = re.compile(r'path\s*==\s*"(/api/[^"]+)"\s*and\s+method\s*==\s*"GET"')
CALL_RE = re.compile(r"self\._soundboard\.([A-Za-z_]\w*)\s*\(")
DEF_RE = re.compile(r"^\s*def\s+([A-Za-z_]\w*)\s*\(", re.MULTILINE)


def _looks_like_repo(path: Path) -> bool:
    return (path / "pulseforge" / "backend" / "web_server.py").is_file()


def find_repo(explicit: str | None) -> Path:
    """Locate the PulseForge repo root.

    Vendored at `<repo>/tools/api_smoke.py`, so the default is the parent of
    this file's directory. `--repo` and `$PULSEFORGE_REPO` still override, and
    we fall back to the CWD for odd invocations.
    """
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if _looks_like_repo(p):
            return p
        raise SystemExit(f"--repo {p} has no pulseforge/backend/web_server.py")

    candidates: list[Path] = []
    env = os.environ.get("PULSEFORGE_REPO")
    if env:
        candidates.append(Path(env).expanduser())
    candidates.append(Path(__file__).resolve().parent.parent)  # tools/ -> repo
    candidates += [Path.cwd(), Path.cwd() / "sonar-linux"]

    for c in candidates:
        if _looks_like_repo(c):
            return c.resolve()
    raise SystemExit(
        "could not locate repo root (no pulseforge/backend/web_server.py); "
        "pass --repo PATH or set PULSEFORGE_REPO"
    )


def derive_get_routes(web_server: Path) -> list[str]:
    """Return sorted unique GET routes from web_server.py, in file order."""
    seen: list[str] = []
    for m in ROUTE_RE.finditer(web_server.read_text(encoding="utf-8")):
        route = m.group(1)
        if route not in seen:
            seen.append(route)
    return seen


def run_route_smoke(base_url: str, routes: list[str]) -> list[tuple[str, int, str]]:
    """GET each route; return (route, code, body) for non-OK ones only.

    Returns a list of failures. `code` is 0 when the request could not even be
    made (connection refused / timeout).
    """
    failures: list[tuple[str, int, str]] = []
    print(f"── ROUTE SMOKE (live: {base_url}) ──")
    for route in routes:
        url = base_url.rstrip("/") + route
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                code = resp.status
                body = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            code = exc.code
            body = exc.read().decode("utf-8", "replace")
        except Exception as exc:  # connection refused, DNS, timeout, ...
            code = 0
            body = f"{type(exc).__name__}: {exc}"

        expect = EXPECTED_EXCEPTIONS.get(route)
        ok = code == 200
        if not ok and expect and code == expect[0]:
            ok = True  # documented intentional non-200

        # A 500 whose body is the generic "Unknown endpoint" marker is the
        # exact masquerade we are guarding against — never OK.
        if code == 500 and "Unknown endpoint" in body:
            ok = False

        snippet = " ".join(body.split())[:200]
        if ok:
            label = f"OK {code} {route}"
            if expect:
                label += f" (expected {expect[0]}: {expect[1]})"
            print("  " + label)
        else:
            print(f"  FAIL {code} {route} {snippet}")
            failures.append((route, code, snippet))
    return failures


def run_static_guard(repo: Path) -> list[str]:
    """Scan main.py bridge slots vs soundboard.py method definitions.

    Returns a list of missing method names (FAILs).
    """
    main_py = repo / "pulseforge" / "main.py"
    sb_py = repo / "pulseforge" / "backend" / "soundboard.py"
    print("── STATIC BRIDGE GUARD (main.py -> soundboard.py) ──")
    if not main_py.is_file() or not sb_py.is_file():
        print(f"  FAIL missing source file (main.py={main_py.is_file()}, "
              f"soundboard.py={sb_py.is_file()})")
        return ["<source file missing>"]

    calls: list[str] = []
    for m in CALL_RE.finditer(main_py.read_text(encoding="utf-8")):
        name = m.group(1)
        if name not in calls:
            calls.append(name)
    defined = set(DEF_RE.findall(sb_py.read_text(encoding="utf-8")))

    missing = [c for c in calls if c not in defined]
    print(f"  scanned {len(calls)} distinct self._soundboard.<name>() call(s) "
          f"against {len(defined)} method def(s)")
    if missing:
        for name in missing:
            print(f"  FAIL {name}() called in main.py but not defined in soundboard.py")
    else:
        print(f"  OK all {len(calls)} bridge slot call(s) resolve to a defined method")
    return missing


def main() -> int:
    ap = argparse.ArgumentParser(description="PulseForge API route smoke guard")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL,
                    help=f"running app base URL (default {DEFAULT_BASE_URL})")
    ap.add_argument("--repo", default=None, help="repo root")
    ap.add_argument("--static-only", action="store_true",
                    help="run only the static bridge guard (no app needed)")
    args = ap.parse_args()

    repo = find_repo(args.repo)
    print(f"repo: {repo}")

    static_fails = run_static_guard(repo)

    route_fails: list[tuple[str, int, str]] = []
    if not args.static_only:
        web_server = repo / "pulseforge" / "backend" / "web_server.py"
        routes = derive_get_routes(web_server)
        print(f"derived {len(routes)} GET route(s) from {web_server.name}")
        route_fails = run_route_smoke(args.base_url, routes)

    print("── SUMMARY ──")
    print(f"  routes FAIL: {len(route_fails)}")
    print(f"  bridge FAIL: {len(static_fails)}")
    if route_fails or static_fails:
        print("  RESULT: FAIL")
        return 1
    print("  RESULT: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
