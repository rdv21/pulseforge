# Adversarial verification — gate-strength (PF-architecture-6, PF-bug-7)

- **Worktree:** `/home/snow/.local/share/opencode/worktree/3746ed/fix-gate-strength`
- **Branch:** `fix/gate-strength` · **Base:** `feature/ui-port` · **Commit:** `95abdd7`
- **Verifier stance:** adversarial; falsify until proven. All destructive work done in
  `/tmp/vg0` (pristine copy) and `/tmp/vgt` (per-test mutated copies). Worktree left clean
  (`git status --porcelain` empty after `make gate`).

## Verdict

| Claim | Verdict |
|---|---|
| **PF-architecture-6** — static guard covers `web_server.py -> main.py` bridge slots + `getattr` probes | **UPHELD (with must-fix nits)** |
| **PF-bug-7** — write-route + client/server cross-check (119 routes / 95 literals / 51 method sites) | **UPHELD (with must-fix nits)** |
| **Overall** | **PASS-WITH-NITS** |

The checks are **not cosmetic**: every canonical planted drift (rename, ghost client route,
ghost getattr, duplicate route, wrong-method call) fails the gate with exit 1, and the clean
tree is green. `make gate` passes end-to-end. However the resolution oracle is over-broad and
several syntaxes/surfaces are silently outside the net. None of the holes bite the current
tree (verified: no present-day masking, all counts exact), so this is PASS-WITH-NITS, not FAIL.

---

## 1. Planted-mismatch results (copy of repo in `/tmp/vgt`, `python3 tools/api_smoke.py --static-only`)

| # | Planted drift | Caught? | Evidence |
|---|---|---|---|
| a | rename `getSoundboardSlots` def in `main.py`; `web_server.py` still calls it | **YES** exit 1 | `FAIL bridge.getSoundboardSlots() … no such slot/attribute on PulseForgeBridge` |
| b1 | add server-only `POST /api/ghost/planted` that no client calls | **NO** exit 0 | *by design* — cross-check is client→server only (see nit N4) |
| b2 | client `postR("/api/ghost/client-only")` with no server route | **YES** exit 1 | `FAIL client target /api/ghost/client-only has no server route` |
| c | `getattr(bridge, "nopeSlot", None)` probe | **YES** exit 1 | `FAIL bridge.nopeSlot not found in main.py` |
| d | duplicate `POST /api/soundboard/play` | **YES** exit 1 | `FAIL duplicate route POST /api/soundboard/play` |
| e | client `getR()` on POST-only `/api/soundboard/play` | **YES** exit 1 | `FAIL GET /api/soundboard/play used by getR() has no such server route` |
| f | rename a bridge slot **+ a local variable of the same name** elsewhere in the class | **NO** exit 0 | oracle over-broad — see nit N1 |
| g | `getattr(bridge, 'singleQuotedGhost', None)` (single quotes) | **NO** exit 0 | `GETATTR_RE` requires double quotes — see nit N2 |
| h | `bridge.plantedGhostSlot()` + a local `plantedGhostSlot = 1` in the class | **NO** exit 0 | same oracle hole as N1 |
| i | `quietGet("/api/soundboard/play")` (GET wrapper) on a POST-only route | **NO** exit 0 | `quietGet` absent from `JS_CALL_RE` — see nit N3 |
| j | `postR('/api/ghost/singleQuoted')` (single-quoted literal) | **NO** exit 0 | `JS_LITERAL_RE` requires double quotes — see nit N3 |

The exact five requested classes (a, b2, c, d, e) all have teeth. The failures to catch (f, g,
h, i, j) are the must-fix nits below.

## 2. False positives / SKIPs

- **Clean tree is green.** `--static-only` on the untouched tree: `routes FAIL: 0`, `static FAIL: 0`,
  `RESULT: OK`, exit 0. `make gate` → `gate passed`, exit 0.
- **The 2 dynamic-prefix SKIPs are legitimate.**
  - `/api/soundboard/channel/` → `capture.js:128` builds `.../channel/` + (`start`|`stop`); both
    suffixes exist as real routes.
  - `/api/mic/` → `mic.js:270` / `mic-settings.js:339` `route.replace("/api/mic/", "")`
    (a key transform, not a request target). Neither hides a missing route.
- **Private-attribute SKIPs are legitimate *as a policy*, but they are a genuine hole**, not a
  cosmetic one: `getattr(bridge, "_config")` / `_mic_chain` / `_host_control_port` /
  `_soundboard` are read at runtime, and PF-architecture-5 rates exactly this coupling HIGH.
  Renaming `_config` (used 6×) would still silently break the web API with the guard green.
  Documented and intentional, so a nit, not a refutation.
- **`EXPECTED_ABSENT_PROBES` = `{bridge.stopAllSounds}` is correctly scoped, not a blanket hole.**
  Verified `grep stopAllSounds pulseforge/main.py` → none, and `web_server.py:1759` falls back to
  `sb.stop_all_sounds()` when `callable(stop_all)` is False. The allowlist is checked by exact
  `target.name` key and holds one documented entry; any *other* public probe still FAILs
  (proven by test (c)). It is an ordinary reviewed allowlist, not a masking mechanism.

## 3. Coverage honesty — every claimed count independently reproduced

| Claim | Claimed | Independent result | Notes |
|---|---|---|---|
| bridge calls `web_server.py → main.py` | ~87 | **87** | `grep -oE '(self\._)?bridge\.[A-Za-z_]\w*\(' \| uniq` = 87; script prints 87 |
| declared routes | 119 | **119** | 119 `path == "/api/…" and method == …` lines; 36 GET + 83 POST (the 84th `method == "POST"` is the broadcast test at line 658, not a route) |
| distinct client `/api/` literals | 95 | **95** | reproduced exactly with the script's `JS_LITERAL_RE` over `web/js/**` + `index.html` |
| method-typed call sites | 51 | **51** | reproduced; 4 additional `quietGet(...)` sites are **not** counted (nit N3) |
| soundboard call names | 54 | **54** | `self._soundboard.<name>(` |

- **Regex-miss audit.** No aliased bridge variable (`server._bridge.` never used directly; line 648
  rebinds to a local `bridge`, still matched). No `bridge.NAME` reference-without-call except
  comment text at `web_server.py:2248`. `ui_host.py`'s `self._bridge` is a *different* class
  (`HostBridge`), so it is not in scope. All 119 API `path ==` declaration lines match
  `ROUTE_ANY_RE` (0 unmatched) — the route surface is fully parsed.
- **Real-repo stress of nit N1:** I checked whether any of the 87 bridge call names (or the 54
  soundboard names) is currently resolved only by an assignment/attr rather than a real `def`,
  or collides with a bare local/param name. **Zero** — `only_attr` sets are empty in both files.
  So the over-broad oracle does not mask anything *today*.

## 4. Gate integration

- `Makefile:138` — `gate: ruff-gate smoke-static test web-lint qml-lint`. The new work is
  executed via `smoke-static` → `python3 tools/api_smoke.py --static-only`. **Confirmed run by
  `make gate`** (its output appears in the gate transcript).
- `--static-only` is **offline and hardware-free**: pure `read_text` + regex, no socket, no Qt.
  Runtime **~0.06 s** (well under 2 s).
- **Old soundboard check is retained** (`check_soundboard_slots`, runs first, `run_static_guard`
  calls all four checks).
- **One rule WAS weakened:** the existing soundboard check's oracle changed from
  `set(DEF_RE.findall(sb))` (defs only) to `defined_methods(sb) | bound_attributes(sb)`
  (`api_smoke.py:292`). `bound_attributes` matches *any* `name =` at any indentation — including
  local variables **and function-default parameters** (verified: `ghostParam=True` in a signature
  is captured). No current name collision, so no live masking, but strictness was reduced. See N1.

## 5. `make gate`

Result: **PASS** (`GATE_EXIT=0`). ruff clean; smoke-static OK (54/87 soundboard+bridge, 55 getattr
probes: 46 resolved / 9 skipped / 0 missing, 119 routes, 95 literals, 51 sites); pytest
**90 passed**; eslint clean; qmllint clean.

---

## Must-fix nits (in priority order)

- **N1 — over-broad "exists" oracle (`ATTR_RE`, `api_smoke.py:121`, used at :292, :323, :349–351).**
  `bound_attributes` treats any `name = …` at any indentation in the class/file body — local
  variables and defaulted parameters included — as "the slot exists". Consequently a *renamed*
  bridge/soundboard slot is masked if an unrelated `name = …` of the same spelling appears
  anywhere (proven: plants f and h pass green). Fix: for `main.py` require a `def` inside
  `PulseForgeBridge` (or a real `self.name =` class attribute), and drop the bare-local/param
  capture; apply the same to the soundboard check to undo the N5 weakening. Realism today is low
  (camelCase slots vs snake_case locals; zero current collisions), but the promise "is a `def`"
  is not what the code enforces.
- **N2 — `getattr` probe regex is quote/name-literal only (`GETATTR_RE`, :125–127).**
  `getattr(bridge, 'name')` (single quotes) or `getattr(bridge, var)` is invisible (plant g
  passes green). The codebase currently uses double quotes, but the guard silently stops
  covering any new probe written differently. Consider matching single quotes and flagging
  unresolved dynamic names.
- **N3 — client method cross-check is incomplete (`JS_CALL_RE`, :131).**
  Only `getR|postR|putR|get|post|put` are method-typed. `quietGet(...)` (4 live sites in
  `mic-settings.js`) bypasses the method check entirely (plant i passes green). Single-quoted
  literals are also invisible to `JS_LITERAL_RE` (:129) (plant j passes green). Both let a real
  method mismatch or ghost target ship.
- **N4 — cross-check is one-directional (`check_routes_and_client`, :437–456).**
  Client→server missing routes FAIL; server→client *dead* routes do not (plant b1 passes green).
  This is intentional scope, but it means the PF-bug-12 "dead/duplicate gain path" class stays
  unguarded. State the limitation in the docstring, or add an advisory list of unreferenced routes.
- **N5 — pre-existing soundboard rule weakened (see §4).** Roll back the `| bound_attributes`
  broadening for `soundboard.py`, or restrict it to `self.<name> =` class attributes only.

## Toothless-test summary (the falsification the prompt asked for)

- Requested drifts (a, b2, c, d, e): **all caught** — the gate has teeth on the exact shipped-bug
  class and its requested variants.
- Drifts it does **not** catch (all reproduced with exit 0): renamed slot masked by a same-named
  local/param assignment (f, h); single-quoted `getattr` (g); wrong-method through `quietGet` (i);
  single-quoted client target (j); unused server route (b1, by design).

---

# Re-verification (pass 2 — final)

- **Fix commit:** `f9053f8` "close verifier holes in the static bridge/route guard" (on top of `95abdd7`).
- Clean-tree baseline unchanged: `--static-only` `RESULT: OK`, exit 0, **~0.06 s**, `make gate` **PASS**.
- All mutation performed in fresh `/tmp/vg0` (pristine) + `/tmp/vgt` (per-test). Worktree left clean.

## Per-hole verdict (pass 1 → pass 2)

| Hole (pass 1) | Reported by fixer | Re-planted | Verdict |
|---|---|---|---|
| **H1a** renamed bridge slot masked by a same-named **local assignment** (plant f) | removed `ATTR_RE`, class-scoped oracle | **FAIL exit 1** | **FIXED** |
| **H1b** ghost `bridge.plantedGhostSlot()` masked by a local (plant h) | same | **FAIL exit 1** | **FIXED** |
| **H1c (weakened soundboard check)** assignment satisfied a `self._soundboard.<name>()` call | restored defs-only | **FAIL exit 1** (`play_sound() called … but not defined`) | **FIXED — confirmed genuinely defs-only** |
| **H2** single-quoted `getattr(bridge, 'ghost')` invisible (plant g) | `GETATTR_RE` accepts both quotes | **FAIL exit 1** | **FIXED** |
| **H2b** `getattr(bridge, var)` vanishes | `GETATTR_DYNAMIC_RE` reports it | `SKIP bridge.<slot_name> (dynamic name — not statically resolvable)`, exit 0 | **FIXED (reported, inherently unresolvable)** |
| **H3a** `quietGet(...)` not method-typed (plant i) | added `quietGet` → GET | **FAIL exit 1** (`GET /api/soundboard/play used by quietGet() has no such server route`) | **FIXED** |
| **H3b** single-quoted client literal invisible (plant j) | `JS_LITERAL_RE`/`JS_CALL_RE` accept both quotes | **FAIL exit 1** (`client target /api/ghost/singleQuoted has no server route`) | **FIXED** |
| **H4** one-directional cross-check (plant b1: server-only POST) | documented + INFO-only list | exit 0, route listed under `INFO … (one-directional cross-check; not a FAIL)` | **FIXED (documented, never FAILs)** |

All pass-1 canonical drifts (a, b2, c, d, e) still FAIL. `tests/test_api_smoke.py` grew 17 → **27** tests, one per fixed hole (not vacuous — each asserts the specific FAIL string).

## New evasions against the tightened oracle

| # | Evasion | Result | Assessment |
|---|---|---|---|
| k | ghost `bridge.ghostNested()` where `main.py` has a **nested `def ghostNested`** inside a bridge method | **exit 0 — INVISIBLE** | **Residual false-negative.** `DEF_RE` (`^\s*def`) matches defs at *any* indent, so the class-scoped oracle is still over-broad for `def`: a nested closure/helper resolves a slot. Low realism and **no live collision** (the only nested defs in the bridge body are `_recover`, `_try`, `_wait_and_create`; none is a bridge call name — verified). Top residual; consider anchoring `def` to 4-space indent. |
| l | slot defined only via `setattr(self, "setattrSlot", …)` | **exit 1 — FALSE POSITIVE** | **Safe direction.** A legitimately setattr-defined slot is flagged, not hidden. Not a false-negative. |
| m | `@Slot()`-decorated `def` | **exit 0 — resolves** | Correct; decorators are covered (all 87 live slots are decorated). |
| r | slot on a **base class** of `PulseForgeBridge` | **exit 1 — FALSE POSITIVE** | **Safe direction.** Only the `PulseForgeBridge` body is scanned; inherited slots are flagged. `PulseForgeBridge` currently inherits only `QObject`, so no live effect. |
| o | client `postR(\`/api/ghost/template\`)` **template literal** | **exit 0 — INVISIBLE** | **Residual false-negative**, but JS string regexes only cover `"`/`'`. Codebase uses quoted literals; backticks occur only in comments today. Out-of-scope-ish, documented here. |
| p | `bridge["ghostBracket"]()` **bracket access** | **exit 0 — INVISIBLE** | **Residual false-negative.** `BRIDGE_CALL_RE` only matches `bridge.name(`. No bracket call sites exist in the tree. Out-of-scope-ish (would need a broadened regex). |
| u | `getattr(bridge, slot_name)` **computed name** | exit 0, **reported** `SKIP … (dynamic name — not statically resolvable)` | Correctly reported (not silently ignored); inherently unresolvable. |

Net: the two pass-1 masking mechanisms are gone; the only remaining false-negatives (k, o, p) require syntax/name patterns not used anywhere in the tree. No live masking (verified programmatically: zero collisions between bridge/soundboard call names and nested defs).

## EXPECTED_ABSENT_PROBES scoping (now 2 entries)

- Entries are keyed by **exact `target.name`**: `bridge.stopAllSounds`, `sb.load_stems`.
- Exact-key proof: planting `getattr(sb, "stopAllSounds")` (wrong *target*) → **FAIL**; planting
  `getattr(bridge, "load_stems")` (wrong *target*) → **FAIL**. Neither wrong-target probe is masked.
- Any other missing public probe still fails (`getattr(bridge, "nopeSlot")` → FAIL).
- `sb.load_stems` is the second real pre-existing mismatch surfaced by class-scoping: `SoundboardBackend`
  has no `load_stems` (it lives on `ClipSessionStore`); the `/api/clip/load` fallback probes it only when
  `open_session` is absent (it is present), so the branch is dead legacy. Adding a second reviewed,
  documented entry is a slight widening, but it is target-qualified, non-overlapping, and cannot hide
  drift on any other name. Acceptable.

## INFO-only server-only-route listing

- Clean tree prints `INFO 13 server route(s) matched by no client literal … (not a FAIL)` and exits 0.
- Adding a server-only `POST /api/ghost/planted` grows the list to 14 and still exits **0** — never a FAIL.
- Regression test `test_server_only_route_is_informational_not_fail` asserts exactly this.

## Regressions / integration

- Clean tree: `routes FAIL: 0 / static FAIL: 0 / RESULT: OK`, exit 0, **0.061 s** (offline, no sockets, no Qt).
- `make gate` → **`gate passed`**, exit 0: ruff clean; smoke-static OK (54 soundboard / 87 bridge /
  55 getattr probes / 119 routes / 95 literals / 55 method sites); pytest **100 passed**; eslint clean; qmllint clean.
- Count deltas are explained: bridge oracle 328 → 190 names (over-broad attrs dropped); getattr
  `45 resolved / 10 skipped` (adds `sb.load_stems` expected-absent); method sites 51 → 55 (+4 `quietGet`).
- Worktree unmodified (`git status --porcelain` empty).

## Pass-2 overall verdict: **PASS-WITH-NITS**

Every pass-1 hole is genuinely closed and regression-tested; the requested re-attack drifts all now
exit 1; soundboard strictness is genuinely restored to defs-only; the allowlist and the INFO list are
correctly scoped and cannot mask other drift; clean tree and `make gate` stay green.

**Residual nits (none live, none a realistic drift on a claimed class):**
1. `DEF_RE` still matches nested `def`s, so a nested helper of the same spelling can mask a bridge slot
   (evasion k). No current collision. Tighten to a 4-space anchor to close it.
2. Client string regexes ignore template literals (evasion o); bridge regex ignores bracket access
   (evasion p). Both unused in the tree; inherent static-scope limits.
3. `setattr`-defined slots and base-class slots produce **false positives** (safe direction).
4. Dynamic `getattr` names are reported but not resolved (inherently static-unresolvable).
