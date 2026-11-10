#!/usr/bin/env python3
"""api_smoke.py — API route + bridge smoke guard for PulseForge.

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
  * a `web_server.py` call into a bridge slot that no longer exists, or
  * a client `fetch` target in the web panel that no route serves,

is caught automatically instead of shipping.

WHAT IT DOES
------------
1. ROUTE SMOKE (live): derives the read-route list from the actual route names
   in `pulseforge/backend/web_server.py` (every `path == "/api/..."` guarded by
   `method == "GET"`), so new routes are added in exactly one place — the
   server. It then GETs each against the RUNNING app (default
   http://127.0.0.1:8765) and reports any non-200 (or a 500
   "Unknown endpoint" body) as FAIL, with the response body.

2. STATIC BRIDGE GUARD (no app needed) — four checks, all pure text inspection:

   a. main.py -> soundboard.py: every `self._soundboard.<name>(` call is a
      `def`-ined method in `soundboard.py`. This is *exactly* the class of bug
      that shipped.

   b. web_server.py -> main.py: every `bridge.<name>(` / `self._bridge.<name>(`
      call into the QML bridge is a `def` on `PulseForgeBridge` in `main.py`.
      This is the largest drift surface (~87 call sites) and was previously
      unguarded.

   c. getattr feature-detection: the `getattr(bridge, "<name>")` /
      `getattr(sb, "<name>")` probes in `web_server.py` are resolved against
      `main.py` / `soundboard.py` when they are statically resolvable (a public
      method or class attribute). Private (`_`-prefixed) attributes are skipped
      and reported: their presence is a runtime concern, not a static contract.

   d. route + client cross-check (the write surface): every declared route in
      `web_server.py` is well-formed and unique, its branch terminates, and
      every `/api/...` target used by the web panel (`pulseforge/web/js/**` and
      `index.html`) corresponds to a real server route — including the HTTP
      method where the call site names one (`getR`/`postR`/`quietGet`/`.get`/
      `.post`). Dynamic `/api/.../` prefixes built by string concatenation are
      reported and skipped.

      This cross-check is ONE-DIRECTIONAL by design: a *client* target with no
      server route is a FAIL, but a *server* route that no client literal calls
      is only reported as INFO (the PF-bug-12 "dead/duplicate route" class) and
      never blocks the gate.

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

# `getattr(<obj>, "<name>")` probes whose target name is deliberately absent and
# handled by an explicit fallback. Each entry documents WHY, so a reviewer can
# see this is a reviewed, pre-existing mismatch — never a way to hide new drift:
# any probe name NOT listed here still FAILs. See PF-architecture-6 / PF-bug-7.
EXPECTED_ABSENT_PROBES = {
    "bridge.stopAllSounds": (
        "PulseForgeBridge has no `stopAllSounds` slot and never did (the probe "
        "arrived with the WP-J routes in web_server.py). /api/soundboard/stop-all "
        "probes it and falls back to `sb.stop_all_sounds()`, so the request is "
        "correct — but the probe is dead. Recorded as the real pre-existing "
        "mismatch the extended guard surfaced; kept explicit (not deleted) so the "
        "guard stays green without masking any other probe drift."
    ),
    "sb.load_stems": (
        "SoundboardBackend has no `load_stems`; that method lives on "
        "ClipSessionStore (`sb.session_store.load_stems`). Surfaced once the "
        "oracle was class-scoped (a whole-module def find previously masked it). "
        "The /api/clip/load fallback probes it only when `open_session` is absent "
        "(it is present), so the branch is dead legacy code, not a live bug. "
        "Recorded as the real pre-existing mismatch the tightened guard surfaced."
    ),
}

ROUTE_RE = re.compile(r'path\s*==\s*"(/api/[^"]+)"\s*and\s+method\s*==\s*"GET"')
# Any declared route (used for the write-route integrity + client cross-check).
ROUTE_ANY_RE = re.compile(
    r'path\s*==\s*"(/api/[^"]+)"\s+and\s+method\s*==\s*"(GET|POST|PUT)"'
)
CALL_RE = re.compile(r"self\._soundboard\.([A-Za-z_]\w*)\s*\(")
DEF_RE = re.compile(r"^\s*def\s+([A-Za-z_]\w*)\s*\(", re.MULTILINE)
# A REAL instance attribute: `self.<name> =`. Set inside a method, so any
# indentation. Deliberately NOT a bare `name =`: a local variable or a
# defaulted parameter must never make a renamed slot look defined.
SELF_ATTR_RE = re.compile(r"^\s*self\.([A-Za-z_]\w*)\s*(?::[^=\n]+)?=", re.MULTILINE)
# A REAL class-level attribute: `NAME = ...` indented exactly one level (4
# spaces) — a direct member of a top-level class body, never a function-local.
CLASS_ATTR_RE = re.compile(r"^ {4}([A-Za-z_]\w*)\s*(?::[^=\n]+)?=", re.MULTILINE)
# Calls into the QML bridge, whether via the local `bridge` name or `self._bridge`.
BRIDGE_CALL_RE = re.compile(r"(?:self\._)?bridge\.([A-Za-z_]\w*)\s*\(")
# `getattr(<target>, "<name>")` feature probes, single- OR double-quoted.
GETATTR_RE = re.compile(
    r"""getattr\(\s*([A-Za-z_][\w.]*)\s*,\s*(?:"([A-Za-z_]\w*)"|'([A-Za-z_]\w*)')"""
)
# `getattr(<target>, <bare-name>[,)]` — a non-literal (dynamic) probe. We cannot
# resolve the name statically, so we report and skip it rather than ignore it.
GETATTR_DYNAMIC_RE = re.compile(
    r"""getattr\(\s*([A-Za-z_][\w.]*)\s*,\s*([A-Za-z_]\w*)\s*[,)]"""
)
# A literal `/api/...` string in the web panel, single- OR double-quoted.
JS_LITERAL_RE = re.compile(r"""["'](/api/[^"']*)["']""")
# A literal route immediately named with its HTTP method at the call site.
JS_CALL_RE = re.compile(
    r"""\b(getR|postR|putR|quietGet|get|post|put)\s*\(\s*["'](/api/[^"']*)["']"""
)
JS_METHODS = {
    "getR": "GET",
    "postR": "POST",
    "putR": "PUT",
    "quietGet": "GET",  # mic-settings.js local wrapper (4 live call sites)
    "get": "GET",
    "post": "POST",
    "put": "PUT",
}
# The QML bridge class lives only in main.py; slots are its 4-space defs.
BRIDGE_CLASS = "PulseForgeBridge"
# The backend the bridge slots call into.
SOUNDBOARD_CLASS = "SoundboardBackend"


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


# ─── source slicing / text helpers ──────────────────────────────────────────

def class_body(text: str, class_name: str) -> str | None:
    """Return the source of a top-level class body (defs + attributes only)."""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if re.match(r"^class\s+" + re.escape(class_name) + r"\b", line):
            start = i
            break
    if start is None:
        return None
    end = len(lines)
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if line and not line[0].isspace():
            end = i
            break
    return "\n".join(lines[start:end])


def defined_methods(text: str) -> set[str]:
    """Every `def <name>(` in `text`."""
    return set(DEF_RE.findall(text))


def class_attribute_names(body: str) -> set[str]:
    """Real attributes a static reader can see exist on a class body.

    Only `self.<name> = ...` (instance attributes) and class-level
    `<name> = ...` members (exactly one indent level). Deliberately NOT an
    arbitrary `name =`: a local variable or a defaulted parameter must never
    make a renamed slot look defined.
    """
    return set(SELF_ATTR_RE.findall(body)) | set(CLASS_ATTR_RE.findall(body))


def class_member_names(body: str) -> set[str]:
    """Methods (`def`) plus real attributes of a class body."""
    return defined_methods(body) | class_attribute_names(body)


def derive_get_routes(web_server: Path) -> list[str]:
    """Return sorted unique GET routes from web_server.py, in file order."""
    seen: list[str] = []
    for m in ROUTE_RE.finditer(web_server.read_text(encoding="utf-8")):
        route = m.group(1)
        if route not in seen:
            seen.append(route)
    return seen


def derive_route_pairs(web_server_text: str) -> list[tuple[str, str]]:
    """Return every declared (path, method), in file order, duplicates included."""
    return [(m.group(1), m.group(2)) for m in ROUTE_ANY_RE.finditer(web_server_text)]


# ─── live route smoke ────────────────────────────────────────────────────────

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


# ─── static check (a): main.py bridge slots -> soundboard.py methods ─────────

def check_soundboard_slots(repo: Path) -> list[str]:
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
    # STRICT (restored): a `self._soundboard.<name>()` call must resolve to a real
    # `def` in soundboard.py. Attributes/assignments are NOT accepted here — the
    # original guard was defs-only and this check must not be weakened.
    sb_text = sb_py.read_text(encoding="utf-8")
    defined = defined_methods(sb_text)

    missing = [c for c in calls if c not in defined]
    print(f"  scanned {len(calls)} distinct self._soundboard.<name>() call(s) "
          f"against {len(defined)} method def(s)")
    if missing:
        for name in missing:
            print(f"  FAIL {name}() called in main.py but not defined in soundboard.py")
    else:
        print(f"  OK all {len(calls)} soundboard slot call(s) resolve")
    return [f"soundboard:{n}" for n in missing]


# ─── static check (b): web_server.py bridge calls -> main.py slots ───────────

def check_bridge_slots(repo: Path) -> list[str]:
    web_py = repo / "pulseforge" / "backend" / "web_server.py"
    main_py = repo / "pulseforge" / "main.py"
    print("── STATIC BRIDGE GUARD (web_server.py -> main.py slots) ──")
    if not web_py.is_file() or not main_py.is_file():
        print(f"  FAIL missing source file (web_server.py={web_py.is_file()}, "
              f"main.py={main_py.is_file()})")
        return ["<source file missing>"]

    calls: list[str] = []
    for m in BRIDGE_CALL_RE.finditer(web_py.read_text(encoding="utf-8")):
        name = m.group(1)
        if name not in calls:
            calls.append(name)

    body = class_body(main_py.read_text(encoding="utf-8"), BRIDGE_CLASS) or ""
    # Real slots/attributes only: defs + `self.x =` + class-level `X =`.
    defined = class_member_names(body)

    missing = [c for c in calls if c not in defined]
    print(f"  scanned {len(calls)} distinct bridge.<name>() call(s) in "
          f"web_server.py against {len(defined)} {BRIDGE_CLASS} slot/attr name(s)")
    if missing:
        for name in missing:
            print(f"  FAIL bridge.{name}() called in web_server.py but no such "
                  f"slot/attribute on {BRIDGE_CLASS} in main.py")
    else:
        print(f"  OK all {len(calls)} web_server -> bridge slot call(s) resolve")
    return [f"bridge:{n}" for n in missing]


# ─── static check (c): getattr feature-detection probes ─────────────────────

def check_getattr_probes(repo: Path) -> list[str]:
    web_py = repo / "pulseforge" / "backend" / "web_server.py"
    main_py = repo / "pulseforge" / "main.py"
    sb_py = repo / "pulseforge" / "backend" / "soundboard.py"
    print("── STATIC FEATURE-DETECT GUARD (web_server.py getattr probes) ──")
    if not web_py.is_file() or not main_py.is_file() or not sb_py.is_file():
        print("  FAIL missing source file")
        return ["<source file missing>"]

    main_body = class_body(main_py.read_text(encoding="utf-8"), BRIDGE_CLASS) or ""
    main_names = class_member_names(main_body)
    sb_text = sb_py.read_text(encoding="utf-8")
    sb_body = class_body(sb_text, SOUNDBOARD_CLASS) or ""
    sb_names = class_member_names(sb_body)

    targets = {
        "bridge": ("main.py", main_names),
        "self._bridge": ("main.py", main_names),
        "sb": ("soundboard.py", sb_names),
        "self._soundboard": ("soundboard.py", sb_names),
    }

    web_text = web_py.read_text(encoding="utf-8")
    missing: list[str] = []
    skipped: list[str] = []
    probes = GETATTR_RE.findall(web_text)
    for target, dq, sq in probes:
        name = dq or sq
        if target not in targets:
            skipped.append(f"{target}.{name} (unknown target)")
            continue
        label, names = targets[target]
        key = f"{target}.{name}"
        # A `_`-prefixed name is a private attribute, not a static contract:
        # presence is a runtime concern, so we report and skip it.
        if name.startswith("_"):
            skipped.append(f"{target}.{name} (private attribute — not statically guaranteed)")
            continue
        # A reviewed, deliberately-absent probe with a documented fallback.
        if key in EXPECTED_ABSENT_PROBES:
            skipped.append(f"{key} (expected-absent; see EXPECTED_ABSENT_PROBES)")
            continue
        if name not in names:
            missing.append(f"{target}.{name} not found in {label}")

    # Non-literal probes: the name is not statically resolvable. Report them so a
    # `getattr(bridge, var)` never disappears into the blind spot.
    dynamic = GETATTR_DYNAMIC_RE.findall(web_text)
    for target, expr in dynamic:
        skipped.append(f"{target}.<{expr}> (dynamic name — not statically resolvable)")

    print(f"  scanned {len(probes)} literal getattr probe(s) + "
          f"{len(dynamic)} dynamic probe(s): "
          f"{len(probes) - len(skipped) - len(missing)} resolved, "
          f"{len(skipped)} skipped (non-static), {len(missing)} missing")
    for s in skipped:
        print(f"  SKIP {s}")
    for m in missing:
        print(f"  FAIL {m}")
    if not missing and not skipped:
        print("  OK all feature-detected names resolve statically")
    return missing


# ─── static check (d): route integrity + client/server cross-check ──────────

def check_routes_and_client(repo: Path) -> list[str]:
    web_py = repo / "pulseforge" / "backend" / "web_server.py"
    print("── STATIC ROUTE + CLIENT CROSS-CHECK (web_server.py <-> web panel) ──")
    if not web_py.is_file():
        print(f"  FAIL missing {web_py}")
        return ["<source file missing>"]

    text = web_py.read_text(encoding="utf-8")
    lines = text.splitlines()
    pairs = derive_route_pairs(text)
    path_set = {p for p, _ in pairs}
    pair_set = set(pairs)

    # (d1) well-formed + unique (path, method) declarations.
    failures: list[str] = []
    seen: set[tuple[str, str]] = set()
    for pair in pairs:
        if pair in seen:
            failures.append(f"duplicate route {pair[1]} {pair[0]}")
        seen.add(pair)

    # (d2) every declared branch terminates (return/raise) — a stub route that
    # falls through with no response is the empty-handler class of bug.
    decl_lines: list[tuple[int, str, str]] = []
    for i, line in enumerate(lines):
        m = ROUTE_ANY_RE.search(line)
        if m:
            decl_lines.append((i, m.group(1), m.group(2)))
    for idx, (i, path, method) in enumerate(decl_lines):
        end = decl_lines[idx + 1][0] if idx + 1 < len(decl_lines) else len(lines)
        body = "\n".join(lines[i:end])
        if "return" not in body and "raise" not in body:
            failures.append(f"empty handler: {method} {path} (branch never returns/raises)")

    # (d3) client targets vs server routes.
    js_files = sorted((repo / "pulseforge" / "web").rglob("*.js"))
    index = repo / "pulseforge" / "web" / "index.html"
    sources = [f.read_text(encoding="utf-8") for f in js_files]
    if index.is_file():
        sources.append(index.read_text(encoding="utf-8"))
    blob = "\n".join(sources)

    literals: list[str] = []
    for m in JS_LITERAL_RE.finditer(blob):
        if m.group(1) not in literals:
            literals.append(m.group(1))
    dynamic = [l for l in literals if l.endswith("/")]
    unknown = [l for l in literals if not l.endswith("/") and l not in path_set]

    method_sites = 0
    method_mismatch: list[str] = []
    for m in JS_CALL_RE.finditer(blob):
        fn, path = m.group(1), m.group(2)
        if path.endswith("/") or path not in path_set:
            continue
        method_sites += 1
        method = JS_METHODS[fn]
        if (path, method) not in pair_set:
            method_mismatch.append(f"{method} {path} used by {fn}() has no such server route")

    failures += [f"client target {p} has no server route" for p in unknown]
    failures += method_mismatch

    print(f"  {len(pairs)} declared route(s) ({sum(1 for _, m in pairs if m == 'GET')} GET, "
          f"{sum(1 for _, m in pairs if m == 'POST')} POST, "
          f"{sum(1 for _, m in pairs if m == 'PUT')} PUT) across "
          f"{len(js_files) + (1 if index.is_file() else 0)} web source(s)")
    print(f"  {len(literals)} distinct /api/ literal(s): "
          f"{len(literals) - len(dynamic) - len(unknown)} matched, "
          f"{len(dynamic)} dynamic prefix(es) skipped, {len(unknown)} unknown; "
          f"{method_sites} method-typed call site(s) checked")
    for p in dynamic:
        print(f"  SKIP dynamic prefix {p!r} (built by concatenation)")
    # (d4) INFORMATIONAL ONLY. This cross-check is one-directional: a client
    # target with no server route FAILs, but a server route no client calls is
    # reported here and never fails the gate (the PF-bug-12 "dead/duplicate
    # route" class). Prefer flagging for review, not blocking.
    referenced = {l for l in literals if l in path_set}
    for prefix in dynamic:
        referenced |= {p for p in path_set if p.startswith(prefix)}
    server_only = sorted(path_set - referenced)
    print(f"  INFO {len(server_only)} server route(s) matched by no client "
          f"literal (one-directional cross-check; not a FAIL)"
          + (": " + ", ".join(server_only) if server_only else ""))
    for msg in failures:
        print(f"  FAIL {msg}")
    if not failures:
        print("  OK every declared route is unique/terminating and every client "
              "target maps to a real route")
    return failures


def run_static_guard(repo: Path) -> list[str]:
    """Run all static checks; return FAIL descriptions (empty == OK)."""
    failures: list[str] = []
    failures += check_soundboard_slots(repo)
    failures += check_bridge_slots(repo)
    failures += check_getattr_probes(repo)
    failures += check_routes_and_client(repo)
    return failures


def main() -> int:
    ap = argparse.ArgumentParser(description="PulseForge API route smoke guard")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL,
                    help=f"running app base URL (default {DEFAULT_BASE_URL})")
    ap.add_argument("--repo", default=None, help="repo root")
    ap.add_argument("--static-only", action="store_true",
                    help="run only the static guards (no app needed)")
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
    print(f"  static FAIL: {len(static_fails)}")
    if route_fails or static_fails:
        print("  RESULT: FAIL")
        return 1
    print("  RESULT: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
