# Adversarial verification — fix/config (f9f3631)

Verifier: adversarial. Scope: **PF-hardening-3**, **PF-architecture-7**,
**PF-hardening-13**.
Worktree: `/home/snow/.openclaw/workspace/worktree/3746ed/fix-config`
Base: `feature/ui-port` → HEAD `f9f3631`
(commit: `fix(config): atomic, locked config writes + corruption-safe load +
deep-copy merge`).

Method: read the diff, grep **every** `load_config`/`save_config`/`load_routing`/
`save_routing` caller, then actively try to break the new code with throwaway
probes in `/tmp/opencode/verify/` (none of the author's tests reused except to
confirm they pass). Ran `make gate` myself.

Diff scope (no scope creep):

```
$ git show --stat --name-only f9f3631
 pulseforge/backend/config.py       (+108/-18)
 tests/test_config_atomicity.py    (+150)
```

Gate evidence (verifier-run, not the fixer's):

```
$ make gate
.venv/bin/ruff check .          → All checks passed!
tools/api_smoke.py --static-only → routes FAIL: 0, bridge FAIL: 0, RESULT: OK
.venv/bin/python -m pytest -q     → 40 passed in 1.41s
eslint pulseforge/web/**/*.js     → clean
qmllint                           → all QML clean
  gate passed
$ .venv/bin/python -m pytest tests/test_config_atomicity.py -q → 6 passed
```

Gate passes, and the 6 new tests genuinely run under it. Verdict below is about
the *claims*, not the tests.

---

## PF-architecture-7 — "all writers serialized … can never lose each other's updates" — **REFUTED**

The **torn-file** half is fixed (see PF-hardening-3): `save_config` wraps
`_atomic_write_json` (temp file + `os.replace`) in a module-level `RLock`, so a
reader sees old-or-new, never a mix. That part is sound.

The **lost-update** half is **REFUTED**. The lock is held only *inside*
`load_config` and *inside* `save_config`; it is **not** held across a
read-modify-write cycle. The fix's own commit message claims otherwise
("…or lose each other's updates"), and that claim is false for the one caller
that reloads from disk inside an RMW: `ui_host._maybe_save_geometry`.

Caller census (all three contexts run in **one process**: `launch._run_host`
builds `PulseForgeBridge` + `WebServer` in-process and then runs the Qt host):

| caller | pattern | shares object? |
|---|---|---|
| `main.py` (~40 sites, e.g. 337-338, 1773-1774) | mutate `self._config` in place → `save_config(self._config)` | **shared** in-memory dict |
| `web_server.py` POST `/api/settings/window` (1530-1544), `/api/ui-state` (1572-1596) | `cfg = bridge._config` → `cfg.setdefault(...)` → `save_config(cfg)` | **shared** in-memory dict |
| `ui_host.py` `_maybe_save_geometry` (1398-1403) | `cfg = load_config()` (fresh disk read) → mutate → `save_config(cfg)` | **private copy** |
| `main.py` route persistence (1675-1677), `app_router.move_app_to_group` (37-39) | `routing = load_routing()` → mutate → `save_routing(routing)` | **private copy** |

Because `main.py`/`web_server.py` mutate the *same* object they save, they cannot
lose each other's updates (GIL makes the dict writes + the serialized save
coherent). But **`ui_host` (and the routing writers) reload from disk, so any
update written to the shared object between their load and their save is
clobbered — last-writer-wins.** The lock cannot prevent this: it is released
between the load and the save.

Concrete interleaving (single process; forced deterministically, then reduced to
a probe — `/tmp/opencode/verify/rmw_demo.py`):

```
t0  shared bridge._config: ui.accent="cyan";       on disk: accent="cyan"
t1  [HTTP thread W]  POST /api/ui-state  → bridge._config["ui"]["accent"]="magenta"
t2  [Qt  thread H]   _maybe_save_geometry → cfg = load_config()   # reads accent="cyan"
t3  [W]              save_config(bridge._config)  → disk accent="magenta"
t4  [H]              cfg["window"]["geometry"]={x,y,w,h}; save_config(cfg)
                     → disk = {accent:"cyan", geometry:{...}}   # W's accent is LOST
```

Actual probe output:

```
$ WT=$PWD PYTHONPATH=$PWD python3 /tmp/opencode/verify/rmw_demo.py
final ui.accent = cyan
final geometry  = {'x': 1, 'y': 2, 'w': 3, 'h': 4}
RESULT: LOST UPDATE (accent reverted to 'cyan')
```

Reachability: requires `window.remember == True` (ui_host early-returns
otherwise) plus a resize/move (debounced) overlapping an accent/window-setting
POST. Narrow, but a real user flow (Settings → enable "remember geometry", then
drag the window while toggling appearance). The routing writers are a second,
similar window (`move_app_to_group` vs the bridge's `move_app_to_group` at
main.py:1675).

Impact is bounded (a lost UI/window/routing preference, not device/mic/EQ
loss), which is why this is a must-fix *nit* rather than a release blocker — but
the "can never lose updates" wording is false and must be corrected, and the
correct pattern (hold the lock across load→mutate→save, or mutate a single
shared owner object rather than reloading) should be applied to `ui_host` and
the routing paths.

---

## PF-hardening-3 — atomic write + corruption-safe load — **UPHELD** (with 2 nits)

Probes (`/tmp/opencode/verify/atomic_demo.py`, `ro_demo.py`):

- **Torn file impossible.** `_atomic_write_json` uses `tempfile.mkstemp(dir=str(path.parent), …)`
  → temp is in the **same directory / same filesystem**; `os.replace` is atomic.
  The fixer's 8-writer × 40-save stress test with a concurrent reader never sees
  an invalid file. UPHELD.
- **fsync.** File is `f.flush()` + `os.fsync(f.fileno())` before `os.replace`.
  The **directory is not fsynced**, so the rename itself is not guaranteed
  durable across power loss (the usual `open(dir); fsync(dir)` step is missing).
  Nit.
- **Temp cleanup on failure.** Passing a non-serializable value raises
  `TypeError`; the `except BaseException` unlinks the temp:
  ```
  save raised: TypeError
  dir contents after failed save: ['config.json', 'eq-presets']
  leftover .tmp: []
  ```
  UPHELD.
- **Failure preserves old file.** Read-only dir → `PermissionError` on `mkstemp`;
  the old `config.json` is untouched and no temp is left. UPHELD.
- **Corruption path.** Garbage `config.json` → parse fails → `_preserve_corrupt_config`
  copies it to `config.json.corrupt`, logs a warning, and returns in-memory
  defaults **without** overwriting `config.json`; a later explicit `save_config`
  repairs `config.json` while the `.corrupt` backup survives:
  ```
  config.json bytes preserved: True
  backup exists & == blob: True
  returned default threshold: -50.0
  DEFAULT_CONFIG untouched by detect: None
  ```
  UPHELD. (Minor: an `IOError` from a *permission* problem is also labelled
  `.corrupt`, which is a misnomer; and `shutil.copyfile(CONFIG_FILE, backup)`
  re-copies on every load until repaired — both cosmetic.)
- **NIT — file mode changes silently.** `mkstemp` creates the temp `0600`, and
  `os.replace` does **not** carry over the destination's mode, so a pre-existing
  `0644` config becomes `0600` after any save:
  ```
  mode after save over 0644 file: 0o600
  ```
  More restrictive than before (not a secrecy regression), but an undocumented
  behaviour change vs the old `open(...,"w")` (which kept `0644` and created
  new files `0666 & ~umask`). Recommend `os.chmod(tmp, 0o644 & ~umask)` (or copy
  the existing mode) before `os.replace`.

---

## PF-hardening-13 — `_deep_merge` no longer aliases defaults — **UPHELD**

`_deep_merge` now does `result = copy.deepcopy(base)`. Probe + the fixer's test
confirm:

- `merged["mic"] is not DEFAULT_CONFIG["mic"]`,
  `merged["mic"]["gate"] is not DEFAULT_CONFIG["mic"]["gate"]`;
- mutating `merged["mic"]["gate"]["threshold"]`, `merged["ui"]["accent"]`,
  `merged["devices"]["output"]` leaves `DEFAULT_CONFIG` at `-50.0` / `"cyan"` /
  `None`;
- overrides still applied (`merged["window"]["scale"] == 150`).

`load_config` uses `_deep_merge(DEFAULT_CONFIG, cfg)` (was
`DEFAULT_CONFIG.copy()`), so the returned/live config no longer leaks writes back
into the module defaults on **either** the normal, corrupt, or first-run path.
UPHELD.

---

## Tests the fixer added — real threads, but they miss the actual race

`test_concurrent_saves_never_leave_torn_file` uses 8 real threads and a live
reader — it genuinely exercises the atomicity property (not trivially passing).
But it only asserts *"no torn file"* and *"the final file is one writer's
complete payload"*, which is **inherent to last-writer-wins** and says nothing
about lost updates. **No test constructs a `load_config()`→mutate→`save_config()`
interleaving**, so the "no lost updates" claim is completely untested — exactly
the gap that let the REFUTED claim through. A test that seeds the disk, has one
thread mutate the shared object + save while another does load→mutate→save under
a barrier, and asserts both keys survive, would catch it.

---

## Overall verdict — **PASS-WITH-NITS**

The primary deliverable is real and correct: `save_config`/`save_routing` are now
atomic (no torn file), the corrupt-config path preserves the unreadable file and
falls back to defaults without clobbering, and `_deep_merge` no longer aliases
`DEFAULT_CONFIG`. Scope is exactly the two intended files; `make gate` passes with
no evasion.

### Must-fix nits

1. **PF-architecture-7 lost-update race (REFUTED sub-claim).** The lock does not
   span RMW; `ui_host._maybe_save_geometry` (and the routing load→mutate→save
   paths) can clobber a concurrent update. Either correct the commit
   message/"all writers serialized" claim, or close the race (hold `_CONFIG_LOCK`
   across the RMW / mutate a single shared owner instead of reloading).
2. **Misleading claim / missing test.** Add a real load→mutate→save interleaving
   test asserting no lost update; the current concurrency test only proves no
   torn file.
3. **File mode silently becomes `0600`.** Preserve the destination's mode (or set
   a deliberate one) in `_atomic_write_json`.
4. **No directory fsync** after `os.replace` (durability, not correctness).

None of these regress the shipped fix; 1–2 are correctness of the *claim* and 3–4
are minor robustness gaps.

---

# Re-verification (pass 2) — commits `413be23` (rewritten) + `13f7161`

Scope re-attacked: the four pass-1 nits plus the new shared-in-memory-object
design. Fresh probes in `/tmp/opencode/verify/`; author's tests re-run; `make gate`
re-run by me.

Gate evidence:

```
$ make gate
ruff: All checks passed!
smoke-static: OK (54 bridge slots, routes FAIL: 0)
pytest: 45 passed in 1.46s
eslint / qmllint: clean
  gate passed
$ .venv/bin/python -m pytest tests/test_config_atomicity.py -q → 11 passed
```

## Nit 1 — PF-architecture-7 lost-update race — **UPHELD (fixed)**

`load_config()`/`load_routing()` now return a cached **shared** object
(`_CONFIG_CACHE`/`_ROUTING_CACHE`), `save_config`/`save_routing` adopt the
persisted object, and `update_config`/`update_routing` hold `_CONFIG_LOCK` across
load→mutate→save. `ui_host._maybe_save_geometry` was refactored to
`_cfg.update_config(_mutate)`.

My **original deterministic repro now survives** (`/tmp/opencode/verify/rmw_demo.py`,
run unmodified):

```
final ui.accent = magenta
final geometry  = {'x': 1, 'y': 2, 'w': 3, 'h': 4}
RESULT: no lost update
```

Routing writers (the two production shapes: `main.py:1675` and
`app_router.move_app_to_group` at `:37`) now also share one object confirmed by
`rmw_routing.py`:

```
final routing = {'appB': 'chat', 'appA': 'game'}
RESULT: both survive
load_routing is shared: True
```

Attempted falsification (re-introduce a private-copy loader and keep the same
two-thread schedule → `private_copy_sim.py`): the accent IS reverted, proving the
new test exercises the real defect, not a vacuous case:

```
accent after private-copy loader: cyan
=> NEW TEST WOULD FAIL (bug caught)
```

## Nit 2 — missing test for the RMW race — **UPHELD**

`test_concurrent_pull_then_save_does_not_lose_update` uses a real 2-thread
`Barrier` + event schedule and asserts **both** keys survive on disk and in the
shared object. It fails against the private-copy loader (above), so it is not
trivially passing. `test_routing_writes_share_one_object` covers routing
identity. Both run under `make gate`.

## Nit 3 — file mode silently became `0600` — **UPHELD (fixed)**

`_atomic_write_json` now reads `prev_mode = os.stat(path).st_mode & 0o777` and
`os.chmod`s the temp before `os.replace`; a fresh file gets `0o666 & ~umask`
(`umask` read via the `os.umask(0)`/restore pair). Probes
(`test_config_atomicity.py::test_save_preserves_existing_file_mode`,
`::test_new_file_mode_uses_umask_default`, plus my `edge.py`):

```
mode after save over 0644 file: 0o644         # was 0o600 in pass 1
new file mode:                  0o644         # umask 022
```

(Nit carried over: masking with `0o777` drops setuid/setgid/sticky — irrelevant
for a user config; a symlinked `config.json` would be replaced by a regular file,
also irrelevant in practice.)

## Nit 4 — no directory fsync — **UPHELD (fixed)**

`_fsync_dir(path.parent)` opens the parent `O_RDONLY`, `fsync`s, closes; errors
are swallowed (good for platforms where dir-fsync is unsupported). Called after
every `os.replace`. Temp cleanup on failure still holds (`atomic_demo.py`: failed
serialization raises `TypeError`, `leftover .tmp: []`; read-only dir →
`PermissionError`, original preserved, no temp left).

---

## New attack surface from the shared global object

**S1 — `save_config`/`save_routing` accept an arbitrary (fresh) object and
`swap the cache; two objects can coexist. — SUSPECT (no live caller).**
`save_config(fresh)` sets `_CONFIG_CACHE = fresh`. A thread that still holds the
previous object can `save_config(old)` and resurrect it, abandoning the fresh
one. Demonstrated (`coexist.py`):

```
disk accent: red                # the "fresh blue" write was clobbered by `old`
cache is old object: True
```

Falsification of reachability: I grepped every `save_config(`/`save_routing(`
call site — **all** pass either `self._config`/`bridge._config` (which is the
cache from `main.py:64`) or a `load_*()` result; the only fresh-dict calls are in
`config.load_config`'s own first-run path and in the tests. So the coexistence
window is an API-level trap, not a live bug. Recommend either documenting that
callers must pass the shared object, or having `save_config` merge into the cache
rather than replace it.

**S2 — the config file is read at most once per process (cache, no re-read). —
SUSPECT (behaviour change, benign here).** After the first successful load,
`load_config()` never touches disk again; a later external modification,
deletion, or on-disk corruption is not observed, and a corrupted-after-load file
is never quarantined. This is inherent to "one owner object" and acceptable for a
single-instance app (the launch guard prevents two hosts on the same control
port), but it is a real semantic change from the old re-read-on-every-call
loader. No production caller relies on re-reading.

**S3 — cross-process writers are still serialized only by `os.replace`. —
SUSPECT (out of scope / pre-existing).** `launch.py` explicitly permits a second
host on a different `--control-port` (flock is keyed on the port); that second
process has its own `_CONFIG_LOCK` and its own cache, so `config.json` lost
updates across the two processes remain. The finding was scoped to in-process
threads, so this is a caveat, not a regression.

**S4 — `update_config` always saves, even when the mutator made no change. —
SUSPECT (minor).** `update_config` ignores the mutator's return value:

```
update_config saved even when mutator returns False: True   # 1 atomic write
```

The `ui_host._mutate` returns `False` when `window.remember` is off, but
`update_config` writes anyway (the caller's own `_remember_geom` pre-check and
`_last_saved_geo` debounce mean this is effectively never hit). Harmless extra
fsync; a `if result is False: skip-save` convention would be tidier.

**Lock scope / deadlock — none found.** `_CONFIG_LOCK` is an `RLock`, so a
mutator that re-enters `update_config` (or calls `load_config`/`save_config`)
does not deadlock — 4 threads running nested `update_config` finished cleanly:

```
nested update_config threads finished: True in 0.00s
accent/finish: red blur
```

No lock-ordering edge exists today: the soundboard/`_save_config`, VU and clip
locks are never taken while holding `_CONFIG_LOCK`, and the only work under the
lock is dict mutation + `json.dump` + `fsync` (no cross-lock, no I/O that blocks
on another lock). The `_fsync_dir` call is under the lock but cannot deadlock.

**Corruption path re-confirmed in a fresh process** (`corrupt_fresh.py`), since
the shared cache means the corrupt branch only fires on the first load:

```
config.json preserved: True
backup == blob: True
threshold: -50.0
second load is same object: True
```

(This also confirmed S2: after a corrupt load, the second `load_config()` returns
the cached defaults and does not re-read/re-quarantine.)

---

## Re-verification verdicts (pass 2)

| item | verdict |
|---|---|
| Nit 1 — PF-architecture-7 lost-update race | **UPHELD** (fixed; original repro survives across config + routing) |
| Nit 2 — missing RMW regression test | **UPHELD** (new test catches the private-copy bug) |
| Nit 3 — file mode preservation | **UPHELD** (0644 kept; new files umask-default) |
| Nit 4 — directory fsync | **UPHELD** (present; errors swallowed) |
| S1 — fresh-object cache swap / coexisting objects | **SUSPECT** (no production caller) |
| S2 — read-once cache, no external re-read | **SUSPECT** (benign behaviour change) |
| S3 — cross-process lost updates | **SUSPECT** (out of scope) |
| S4 — `update_config` saves even when mutator is a no-op | **SUSPECT** (minor) |
| PF-hardening-3 atomic + corruption-safe | **UPHELD** |
| PF-hardening-13 deep-copy merge | **UPHELD** |

## New overall — **PASS**

All four pass-1 must-fix nits are resolved and independently reproduced: no torn
file, no lost update across config **and** routing writers, mode preserved, dir
fsynced. `make gate` and the full suite (45 tests) pass; scope is the intended
`config.py` + `ui_host.py` + one test file, with no gate evasion. The four new
SUSPECT items are API-hygiene/lifetime notes with no reachable production caller,
so they do not block. Two optional follow-ups: (a) make `save_config` merge into
the cache instead of replacing it (kills S1), and (b) let `update_config` skip
the write when the mutator returns `False` (kills S4).
