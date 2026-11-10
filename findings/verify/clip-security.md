# Adversarial verification — fix/clip-security (fda6187)

Worktree: `/home/snow/.local/share/opencode/worktree/3746ed/fix-clip-security`
Base: `chore/safety-net` … HEAD `fda6187`
Method: read the diff, grep every caller, and actively try to break the new
containment/validation with throwaway probes under `/tmp/opencode/`.
`make gate` and `pytest tests/test_clip_security.py -q` both pass — but passing
tests are not the claim; the claim is that the vectors are closed.

Gate evidence:

```
$ make gate
ruff: All checks passed!
smoke-static: OK  (54 bridge slots, routes FAIL: 0)
pytest: 21 passed
eslint / qmllint: clean
  gate passed
$ .venv/bin/python -m pytest tests/test_clip_security.py -q
15 passed in 0.04s
```

---

## PF-hardening-2 — arbitrary file overwrite via clip load path + export overwrite — **REFUTED**

The new helper `SoundboardBackend.is_allowed_source_path` /`allowed_source_roots`
(soundboard.py:2793-2822) is **correct in isolation**. My probes against it:

```
inside file                                True
root itself                                True     (a dir; harmless, isfile rejects it)
sibling shared prefix (/x/sound-evil)      False    <- correctly rejected
dotdot escape                              False    <- correctly rejected
dotdot land inside                         True     (normalization works)
double slash / trailing sep                True     (normalizes; harmless)
tilde / NUL / empty / relative / percent   False
symlink -> outside                         False    <- correctly rejected
symlink -> inside                          True
hardlink to outside inode                  True     (see nit #3)
```

So the algorithm is right. The fix is still **incomplete** for two independent
reasons, both reachable by the same unauthenticated API caller the fix targets.

### Breach A — the load vector is bypassable via `?id=<path>` (the named vector is only half-closed)

`POST /api/clip/load` was hardened only on the `path=` branch
(web_server.py:1867-1880). When `path` is absent it falls through to
`_open_clip_session(sb, bridge, params.get("id",""))` (web_server.py:1899), and
`_resolve_clip_ref` (web_server.py:864-895) deliberately accepts a **bare file
path** as the clip ref, registers it as a `user_single` session and then
`SoundboardBackend.open_session` calls `load_sound_file(<that path>)`
(soundboard.py:2020) — with **no** `is_allowed_source_path` call anywhere in
the chain.

Exact failing input (probe against the real `_route_api`):

```
POST /api/clip/load  {"path": "/tmp/<tmp>/outside.wav"}   -> {"available": False}   load calls: []
POST /api/clip/load  {"id":   "/tmp/<tmp>/outside.wav"}   -> load calls: ['/tmp/<tmp>/outside.wav']
```

The `id=` form reaches the loader with an arbitrary out-of-folder path; the
`path=` form does not. The same `_open_clip_session` is also invoked from
`/api/clip/export` when `id` is set (web_server.py:2035-2036), so
`/api/clip/export?id=<abs path>&mode=overwrite` loads the attacker file first.
The overwrite guard then rejects `src` (outside the folder) and falls through to
a publish, so the *overwrite itself* is stopped by this route — but the
"load only from inside the folder" half of the claim does not hold, and
arbitrary audio-extension files can still be decoded/enumerated.

Callers of the load/overwrite primitives, for completeness:
- `load_sound_file`: web_server.py:951 (`_open_clip_session` fallback),
  1881 (`?path=`), soundboard.py:2020 (`open_session` → the `?id=` path here).
- `loadSoundFileIntoEditor` (bridge): only web_server.py:947.
- `overwrite_source_file`: only web_server.py:2070 (guarded) and the trusted QML
  slot main.py:2123.
So the only *unguarded* HTTP route into `load_sound_file` is the `id=` one above.

### Breach B — the containment anchor is itself attacker-controlled

`allowed_source_roots()` is built from `get_sound_folder()`. That folder is
writable through the very same unauthenticated surface:
`POST /api/settings/sound-folder?path=…` → `sb.set_sound_folder(...)`
(web_server.py:1473-1478, soundboard.py:3006-3021), with no validation.
Repoint the root and the overwrite guard passes:

```
before repoint: is_allowed_source_path(<victim.mp3>) = False
POST /api/settings/sound-folder {"path": "/tmp/<tmp>"} -> {"status":"ok",...}
after repoint : is_allowed_source_path(<victim.mp3>) = True
```

With `path=/` an API caller can then run the full
`?path=<any audio file>` → `export?mode=overwrite` chain that PF-hardening-2
describes. This is arguably PF-hardening-1 territory (the fixer's own comment
says auth is "a separate design decision"), but the containment fix relies on
the root being trusted, and nothing in this branch makes it trustworthy, so the
"arbitrary overwrite" claim is not defensible from an API caller.

**Verdict: REFUTED** (the `?path=` + `mode=overwrite` pair specifically is
guarded, and the path algorithm is sound; but the load confinement is bypassable
via `?id=`, and the allowed root is repointable, so an API caller can still load
arbitrary files and — after a one-line settings write — overwrite them).

---

## PF-hardening-15 / PF-bug-9 — unvalidated scalar query params → 500 leaking `str(e)` — **REFUTED**

`_int_param`/`_float_param` + `_BadRequest` are correct, and the routes the
fixer converted do return a clean 400 (`test_int_param_*` cover this). But the
conversion is partial: several query-string scalars are still raw
`float()`/`int()`, so a malformed value still raises `ValueError`, caught only by
`except Exception as e: self._send_json(500, {"error": str(e)})`
(web_server.py:644-645) — exactly the leak the finding names.

Exact failing inputs (probe against the real `_route_api`; the handler maps each
raised `ValueError` to the 500 above):

```
POST /api/soundboard/mix/trim   {"start":"abc"}        -> ValueError: could not convert string to float: 'abc'
POST /api/soundboard/mix/trim   {"gain":"abc"}          -> ValueError: could not convert string to float: 'abc'
POST /api/soundboard/mix/channel{"level":"abc"}         -> ValueError: could not convert string to float: 'abc'
POST /api/soundboard/mix/channel{"excluded":"zz"}       -> ValueError: invalid literal for int() with base 10: 'zz'
POST /api/soundboard/mix/publish{"trim_start":"abc"}    -> (float(trim_start), web_server.py:1820)
POST /api/clip/gain             {"gain":"abc"}          -> (float(gain), web_server.py:1952)
POST /api/clip/export           {"trim_start":"abc"}    -> ValueError: could not convert string to float: 'abc'
POST /api/clip/export           {"trim_end":"x"}        -> ValueError: could not convert string to float: 'x'
```

Leftover unguarded parse sites (web_server.py): **1733, 1734, 1739**
(`mix/trim` start/end/gain), **1784, 1786, 1788** (`mix/channel`
level/excluded/soloed), **1820, 1821, 1822** (`mix/publish`
trim/gain), **1952** (`clip/gain`), **2030, 2031** (`clip/export`
trim_start/trim_end). Also `_apply_edit_doc` parses body-supplied
`float(start)`/`float(end)`/`float(gain)` unguarded (1108, 1112) — a malformed
`/api/edit/state` doc 500s the same way.

`/api/mic/eq/band` and most mic/mixer/device routes *were* converted; the gap is
the soundboard-mix and clip-export/gain cluster. Some sites (1749, 1554-1558)
are already guarded by local try/except, and `int(float(wing))` at 1556 is safe.

**Verdict: REFUTED** — the finding explicitly asked for "every `int(params...)`"
call site; at least ten user-controlled query scalars still 500 and echo
`str(e)`.

---

## PF-hardening-5 — `_edit_revs` unbounded — **UPHELD**

`_edit_revs` is now an `OrderedDict` capped at 256 (web_server.py:259-262), and
every access is inside the existing `self._edit_lock` critical section:
read at 1064, write + `move_to_end` + `popitem(last=False)` at 1076-1079. No
access outside the lock, so the bound is thread-safe for the HTTP path.

Reproduced with the committed test (256+40 fresh ids, real `_edit_subject`):
`len(server._edit_revs) <= 256` — holds. The test asserts the real dict, not a
mock. Nit: eviction discards the rev for a still-active subject, so a client
that holds a stale rev after 256 unrelated writes gets a spurious 409
(`_EditConflict`) instead of 200. Behaviour change only; not a leak.

**Verdict: UPHELD.**

---

## Other checks

- **Gate evasion / tests**: none. The diff touches only
  `soundboard.py`, `web_server.py`, `tests/test_clip_security.py`; no
  `Makefile`/`tools/api_smoke.py`/`# noqa` changes, no `pytest.skip`. The tests
  exercise the real `is_allowed_source_path` and the real `_route_api` branch
  (only the headless `load_sound_file`/`overwrite_source_file` are stubbed, which
  is reasonable) — not trivially-passing mocks.
- **Scope creep**: the `git diff chore/safety-net..HEAD` shows
  `findings/DECISIONS.md` as deleted, but that is a branch-topology artifact:
  `chore/safety-net` (3869cd7) adds it while `fix/clip-security` forked from its
  parent 3957a06, so HEAD simply never had that commit. The fixer did not delete
  it. No scope creep.
- **Hardlink nit**: a hardlink created inside the allowed root pointing at an
  outside inode resolves inside and is accepted (probe above). Not remotely
  exploitable without a route that creates links, but worth a comment.
- **`_float_param` accepts `"nan"`/`"inf"`** (Python `float()` does). Pre-existing
  behaviour, not a regression, but `nan` flows into `max(0,min(1,nan))`.

## Overall: **FAIL**

Two of the four claimed findings are refuted. Must-fix:

1. **PF-hardening-2 (load confinement)**: run the `?id=<path>` route through
   `is_allowed_source_path`, or stop treating a bare path as a session id on the
   HTTP surface; and do not let `/api/settings/sound-folder` silently retarget
   the containment anchor (or explicitly document the dependence on
   PF-hardening-1).
2. **PF-hardening-15 / PF-bug-9**: convert the remaining raw query parses listed
   above (`mix/trim`, `mix/channel`, `mix/publish`, `clip/gain`,
   `clip/export` trim_start/trim_end, and the `_apply_edit_doc` body floats) to
   `_int_param`/`_float_param` or a 400-returning guard.

*(Superseded by the pass-2 re-verification below; the overall verdict is
restated there.)*

---

# Re-verification (pass 2) — commit 42c2957

`42c2957` on top of `fda6187`; branch `fix/clip-security`.
Re-ran the exact pass-1 probes (rebuilt under `/tmp/opencode/`) plus new
evasions, and swept every caller again.

Gate evidence (self-run):

```
$ .venv/bin/python -m pytest tests/test_clip_security.py -q
20 passed in 0.05s
$ make gate
ruff: All checks passed!
smoke-static: OK (54 bridge slots, routes FAIL: 0)
pytest: 26 passed
eslint / qmllint: clean
  gate passed
```

## PF-hardening-2 — **UPHELD** (both pass-1 breaches closed; one documented residual)

Re-ran the exact pass-1 breach inputs:

```
POST /api/clip/load {"path":"<outside.wav>"} -> {"available": False}   load calls: []
POST /api/clip/load {"id":  "<outside.wav>"} -> {"available": False}   load calls: []   <- was the bypass
POST /api/clip/load {"id":  "<inside.wav>"}  -> loads ['<inside.wav>']  (contained path still works)
POST /api/clip/export {"id":"<outside.mp3>","mode":"overwrite"} -> path "" ; load calls: []
                                    victim.mp3 still exists (3 bytes) ; published [("",True)]
```

Individual claims verified:

- **`_resolve_clip_ref` refuses a bare path outside the folder** — UPHELD.
  web_server.py:896-901 now gates `save_user_single` behind
  `is_allowed_source_path(str(p))`; the outside-id probe above no longer reaches
  the loader (was the pass-1 REFUTED input).
- **`open_session` treats an out-of-folder stored `source_path` as missing** —
  UPHELD. I crafted a session entry pointing outside via the backend
  (`session_store.save_user_single`), then called `sb.open_session(id)`:
  ```
  Soundboard: session '…' source is outside the sound folder — not loading
  open_session -> {...,'available': False,'loaded': False,'missing': True}   load calls: []
  POST /api/clip/load?id=<sessionid> -> {'available': False,'missing': True}  load calls: []
  ```
- **`_open_clip_session` fallback loader guarded** — UPHELD. web_server.py:963-968
  blanks `src` before the fallback `sb.load_sound_file(src)` (and the
  `bind loader` branch).
- **`set_sound_folder` refuses root / missing / non-directory, state stays
  consistent** — UPHELD. Exact probe:
  ```
  /                 -> refused, now=<current>     //               -> refused, now=<current>
  symlink -> /      -> refused, now=<current>     missing dir      -> refused, now=<current>
  non-dir file      -> refused, now=<current>     legit subdir     -> accepted
  /tmp              -> accepted                   /etc             -> accepted
  ```
  `target.parent == target or not target.is_dir()` also catches `/`, `/./`,
  `//`, and a symlink that resolves to `/` (resolve follows it). On refusal it
  returns `current` without mutating `self.sound_folder`.

**Third-bypass hunt (all callers, again):**
- `grep` for `load_sound_file|overwrite_source_file|open_session|
  _resolve_clip_ref|save_user_single|save_session|loadSoundFileIntoEditor|
  restore_session` — the only unguarded *local/trusted* entry is the QML slot
  `main.py:2105`; the only HTTP entries are `/api/clip/load` (both branches,
  guarded) and `/api/clip/export` (overwrite guarded). `save_session` has **no**
  HTTP caller; `save_user_single` is reached only via the now-guarded
  `_resolve_clip_ref`. `params.get("path")` now appears on exactly one line
  (1891, guarded).
- `restore_session`/`load_stems` read stems from the session bundle dir and
  `load_stems` applies `Path(str(rel)).name` (no traversal) — not a user path.
- symlink inside root -> outside: rejected (pass-1 probe). Symlink resolving to
  `/` as the *folder*: rejected. Sibling prefix / `..` / NUL / `~`: still
  rejected; no regression.

**Residual (documented, not a failure of the asserted claims):** the anchor is
still repointable by an API caller to **any existing directory** (e.g. `/etc`,
`/tmp`, `$HOME`), and only root/missing/non-dir are refused. The fixer's own
docstring states this and defers it to PF-hardening-1 (localhost default + LAN
auth). Confirmed: after `POST /api/settings/sound-folder {"path":"/tmp"}`,
`is_allowed_source_path(<file under /tmp>)` becomes True. Until PF-hardening-1
lands, containment is only as trustworthy as the caller; that is a known open
finding, not scope for this branch. Also: a hardlink placed inside the root to an
outside inode still resolves as inside (no remote route creates links).

## PF-hardening-15 / PF-bug-9 — **UPHELD** (all listed sites converted; nits only)

Every site named in the pass-1 refutation now maps to a **400 with a fixed,
non-leaking** message. Verified through the **real handler wrapper**
(`_make_handler()._handle_api`, i.e. the same `except _BadRequest` →
`_send_json(400,…)` path production uses):

```
mix/trim    start=abc -> 400 {'error':'invalid parameter: start'}
mix/trim    end=abc   -> 400 {'error':'invalid parameter: end'}
mix/trim    gain=abc  -> 400 {'error':'invalid parameter: gain'}
mix/channel level=abc -> 400 {'error':'invalid parameter: level'}
mix/channel excluded=zz -> 400 {'error':'invalid parameter: excluded'}
mix/channel soloed=zz   -> 400 {'error':'invalid parameter: soloed'}
mix/publish trim_start=abc -> 400 {'error':'invalid parameter: trim_start'}
mix/publish trim_end=abc   -> 400 {'error':'invalid parameter: trim_end'}
mix/publish gain=abc       -> 400 {'error':'invalid parameter: gain'}
clip/gain   kind=clip gain=abc -> 400 {'error':'invalid parameter: gain'}
clip/export mode=save trim_start=abc -> 400 {'error':'invalid parameter: trim_start'}
clip/export mode=save trim_end=abc   -> 400 {'error':'invalid parameter: trim_end'}
```

`_apply_edit_doc` body floats also convert: with a clip loaded, the JSON body
`{"trim":{"start":"abc"}}` and `{"gain":"abc"}` on `/api/edit/state` return
`400 {'error':'invalid parameter: trim.start'}` / `…: gain'` (raised inside the
`_edit_lock`; the `with` releases and no rev is incremented).

**Sweep for remaining raw `int()`/`float()`** (web_server.py): all residual hits
are either locally guarded or non-user-input, matching the fixer's claim —
`34` (`_EditConflict` rev, int), `780` (`_coerce_scale`, try/except), `1088`
(`doc.rev`, try/except), `1350` (`offset`, try/except), `1580` (`wing`,
try/except), `1022-1057`/`1323-1338`/`2186+` (response serialization),
`858-867`/`1754-1755`/`1943-1993` (stored manifest / model read-back),
`1516`/`1613`/`1615` (config). The sole *request-derived* raw parse left is
`int(self.headers.get("Content-Length", 0))` at **line 558**, in `do_POST`
*before* the `_handle_api` try — a malformed header there does not produce a
JSON 500 (socketserver handles it) and it is a header, not a query/body scalar,
so it is outside this finding's scope. Not a refutation.

**Nits (not 500s/leaks):** `_coerce_float` (like the old code) accepts
`nan`/`inf`/`Infinity`/`1e400` → returns `nan`/`inf` with a 200 (probed:
`mix/trim?start=nan` and `clip/export?trim_start=inf` both answer 200, no 500).
Huge integers are accepted (Python arbitrary precision; `1e400`→`inf`), and
Python literal forms `1_000` and a trailing newline are accepted. Pre-existing
`float()`/`int()` semantics, no exception leak.

## PF-hardening-5 — **UPHELD** (unchanged)

`_edit_revs` remains a 256-key `OrderedDict` mutated only inside
`self._edit_lock` (web_server.py:1086-1101). Bound holds under fresh ids; the
committed test exercises the real `_edit_subject`. Same benign nit as pass 1
(eviction can yield a spurious 409 for a long-lived subject).

## Scope creep / gate evasion (pass 2)

- `42c2957` touches only `soundboard.py`, `web_server.py`,
  `tests/test_clip_security.py`. No `Makefile`/`tools/api_smoke.py`/`# noqa`/
  `pytest.skip` changes.
- The new tests exercise real logic: `?id=` rejection through `_route_api`, a
  crafted out-of-folder session through the real `open_session`, the
  `set_sound_folder` guard, **and** `_handle_api`-level 400 assertions (not
  mock-only). Not trivially passing.
- `findings/DECISIONS.md` and `findings/FOLLOWUPS.md` show as "deleted" in
  `git diff chore/safety-net..HEAD` but are branch topology: committed on
  `chore/safety-net` (3869cd7 / 1bca950) after the merge-base 3957a06, which is
  where this branch forked. The fixer did not delete them.

## Overall (pass 2): **PASS-WITH-NITS**

Both pass-1 refutations are resolved: the `?id=`/session-restore load bypass is
closed and the anchor refuses root/missing/non-directory, and every listed
scalar (query and body) now answers 400 instead of a leaking 500. No third
bypass found, no gate evasion, no real scope creep.

Nits (none blocking, none security-critical on this branch):
1. The containment anchor is still repointable to any *existing* directory by
   an API caller — explicitly deferred to PF-hardening-1; keep that dependency
   visible.
2. `_coerce_float` accepts `nan`/`inf`/`1e400` (200, no 500) — consider
   rejecting non-finite values if the UI never needs them.
3. `set_sound_folder` now silently no-ops (returns the current folder with
   `status:"ok"`) for a missing target, where it previously created it; confirm
   no "create a new sounds folder" flow relied on that.
4. Hardlink placed inside the root to an outside inode passes containment
   (no remote link-creation route exists).
