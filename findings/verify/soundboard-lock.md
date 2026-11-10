# Safety-net verification — fix/soundboard-lock

- **Worktree**: `/home/snow/.openclaw/workspace/worktree/3746ed/fix-soundboard-lock`
- **Branch**: `fix/soundboard-lock` @ `3d0ca9a` (base `feature/ui-port` @ `366aea4`; commits `edd0c00`, `3d0ca9a`)
- **Mode**: adversarial. No fixes applied, no commits.
- **Setup**: `.venv` present (pytest 9.2.0, numpy 2.5.4). `make gate` run as-is.
- **Evidence harnesses**: `/tmp/opencode/lock_harness2.py` (deadlock/ordering/re-entrancy),
  `/tmp/opencode/spy2.py` (blocking-call-vs-lock instrumentation),
  `/tmp/opencode/spy.py` (per-method lock acquisition),
  `/tmp/opencode/bug3.py` (PF-bug-3 real scenario), base worktree run of the shipped tests.

---

## PF-hardening-4 — single RLock over shared state — **SUSPECT**

The lock is real, deadlock-free, and the blocking-under-lock discipline holds, **but one
shared-state mutator was left completely unguarded**, so the categorical claim ("a single
RLock protecting shared state") is not true.

### What is UPHELD
- **No deadlock / correct ordering.** Lock order is always `SoundboardBackend._lock` →
  `ChannelRecorder._lock` / `ClipSessionStore._lock`. `ChannelRecorder` (lines 807–1008) and
  `ClipSessionStore` never call back into the backend, so no reverse acquisition exists. The
  backend deliberately drops the lock before touching recorders/store
  (`capture_all` 1748–1760, `capture_clip` 1702–1714, `get_waveform` 1689–1692,
  `_remember_multichannel_capture` 2112 outside lock, `save_mix`/`save_clip` 2278–2283).
  - Stress harness: 12 threads × 6 s hitting `play_sound`/`stop_playback`/`_reap`/`add_tab`/
    `move_tab`/`delete_tab`/`assign_sound`/`clear_slot`/`playing_state`/`set_clip_trim`/
    `stop_all_sounds`/`set_master_volume` → **~74,000 ops, 0 exceptions, 0 hung threads**
    (join-then-`is_alive()` check; fixed a harness bug where `join()` returns `None`).
- **RLock re-entrancy covers the nested calls.** `play_sound → _reap_locked`,
  `add_tab → _reap_locked + _save_config`, `playing_state → get_playing_slots/is_previewing`,
  `_reap`/`stop_all_sounds → stop_preview`, `normalize_clip → get_clip_gain` all verified
  in-thread; nested `with sb._lock: with sb._lock:` succeeds. (`reeentrancy: {'play':'ok','add':'ok','nested':'ok'}`)
- **Blocking subprocess work is never under the lock** (`spy2.py`, wrapping
  `subprocess.run`/`Popen` fakes with an `sb._lock._is_owned()` probe):
  ```
  run:ffmpeg        free      # load_sound_file
  terminate/wait    free      # stop_playback / stop_preview / stop_clip_preview / delete_tab
  recorder_snapshot free      # capture_all
  recorder_get_clip free      # capture_clip
  recorder_waveform free      # get_waveform
  recorder_stop     free      # stop_all_recording
  ```
  A dedicated test confirms the lock is released before `wait()`: while a fake proc's
  `wait()` sleeps 0.6 s, a concurrent `add_tab()` completes in **0.000 s** (`lock free during wait`).
  `_terminate_procs` is only ever called *after* the `with self._lock:` block (delete_tab 1314–1334,
  play_sound 1518–1543, stop_playback 1548–1556, stop_all_sounds 1573–1586, `_clear_missing_slots`
  3287–3305, stop_clip_preview 2825–2829, stop_preview 3404–3408).

### Why SUSPECT — `normalize_mix()` is unguarded
`pulseforge/backend/soundboard.py:1858-1879` reads `self._multi_clip` and writes `clip.gain`
with **no lock at all** (it is byte-for-byte the base body; the fix simply missed it):

```python
def normalize_mix(self) -> float:
    ...
    clip = self._multi_clip          # ← unguarded read
    if not clip: return 1.0
    ...
    clip.gain = max(0.0, min(2.0, gain))   # ← unguarded write
    return clip.gain
```

Instrumented proof (`spy.py`, lock wrapped to count acquisitions):
`normalize_mix lock enters: 0` vs `normalize_clip lock enters: 2` for its single-clip sibling.
It is reachable at `POST /api/clip/normalize` (web_server.py:2003-2015) and races
`capture_all`/`recall`/`clear_multi_clip` (which swap `_multi_clip` under lock): a normalize
issued against a clip that is concurrently replaced writes gain onto an orphaned clip — a
lost update, exactly the class the lock was added to prevent.

### Extra (lower-severity) gaps found while auditing every shared attribute
- `get_multi_clip_info()` (2027-2078) takes the lock only for the initial `clip = self._multi_clip`
  (line 2029-2030); the response then reads `_loaded_session_id` (2043, 2070), `clip.trim_*`,
  `clip.gain` and per-channel state **after release**. Torn reads are possible against
  `set_multi_clip_trim/gain/channel_*` (all locked). Same pattern for `get_multi_clip_state`,
  `get_mix_waveform`, `get_mix_peaks`, `_mix_waveform`.
- `get_delete_confirm_disabled()` (1428-1429) and `is_recording_enabled()` — the latter *is*
  locked (3452-3453), the former is a raw `return self.delete_confirm_disabled`. Bool, atomic,
  cosmetic.
- `_start_channel` (1608-1619) and `start_channel_recording` (1650-1666) do the
  `get(existing) … start() … store` sequence as check-then-act with the lock released across
  `recorder.start()`. Two concurrent starts can both pass the emptiness check, both spawn a
  recorder, and the second store orphans the first (it keeps recording, untracked by
  `_recorders`, so `stop_all_recording` will never stop it). Low probability (1 s staggering /
  single UI chip) but newly widened by moving `start()` off-lock.
- `_save_config()` (1232-1252) and `_clear_missing_slots()` hold the lock across file I/O
  (`json.dump` to disk; `Path(...).is_file()` per slot). Not subprocess work, so outside the
  literal claim, but both are stall vectors under the lock.

---

## PF-bug-3 — trim errors when backend absent, no fake ok — **UPHELD** (test weak)

`web_server.py:1343-1349` now raises before any branch / any write:

```python
sb = self._soundboard_backend(bridge)
if sb is None:
    raise Exception("Soundboard backend unavailable")
applied = None
kind = ...
```

Real-scenario reproduction (`bug3.py`: bridge with a harmless no-op `setClipTrim` and no
usable `_soundboard`): base returns `{'status': 'ok'}` (the fake success); fix raises
`Exception: Soundboard backend unavailable`. Matches the sibling `POST /api/soundboard/mix/trim`
guard. → claim upheld.

**Test nit (not a code defect):** the two shipped guards
(`test_clip_trim_absent_backend_raises*`) use `_Bridge(None)`, whose `setClipTrim` dereferences
`self._soundboard.set_clip_trim` and therefore throws `AttributeError` on its own. Both tests
**already pass on base** (verified by running the shipped test file against a `366aea4`
worktree: `7 failed, 9 passed`, and these two are among the 9 passes). They do not exercise the
route guard; `bug3.py`'s no-op bridge is the discriminating case.

---

## PF-bug-4 — trim no longer writes the single clip unconditionally — **UPHELD**

`web_server.py:1336-1387`: the pre-dispatch `bridge.setClipTrim(start, end)` is gone. The
single-clip write now lives only in `kind == "clip"` (`sb.set_clip_trim`) and the legacy
no-`kind` branch (`bridge.setClipTrim`); `kind == "mix"` writes only `sb.set_multi_clip_trim`;
an unknown explicit `kind` returns `{"ok": False, "error": "unknown subject"}` with no write.

- Shipped tests confirm: `kind=mix` → `calls == [("mix",0,2)]`; `kind=bogus` → `calls == []`.
- On base the mix/clip/unknown tests **fail** (verified in the `366aea4` worktree), so they are
  genuine regression tests for this fix.
- `bridge.setClipTrim` in `main.py:2033-2035` is a one-line delegate to
  `self._soundboard.set_clip_trim`, so routing `kind=clip` through `sb.set_clip_trim` is
  behaviour-identical.

**Nit:** the unknown-subject branch returns `{"ok": False, …}` but `_handle_api`
(web_server.py:660-661) still sends it as **HTTP 200**, and the client's `call()` keys success
off `resp.ok` (core/api.js:112-116), so a client would treat it as success. Unreachable in
practice (no JS caller passes `kind` to `/api/soundboard/clip/trim`), but "truthful error"
would be better as a 4xx.

---

## PF-bug-8 — master-volume wire value is percent (`1 → 0.01`) — **UPHELD**

`web_server.py:1769-1776`: `volume = max(0.0, min(1.0, value / 100.0))` — no more `> 1.0`
guess. Parametrized test passes `1→0.01`, `50→0.5`, `100→1.0`, `0→0.0`, `150→1.0` (clamped).

**Wire-unit audit against the real client (no regression):** both clients send integer percent
and read back a fraction:
- `pulseforge/web/js/panels/soundboard.js:1117-1128`: `n = Math.max(0, Math.min(100, Math.round(n)))`,
  `postR(".../master-volume", { value: n })`; read-back `pct = back > 1 ? back : back * 100`.
- `pulseforge/web/js/panels/soundboard-popout.js:511-522`: identical.
So `1` sent ⇒ `0.01` applied ⇒ `1%` painted; `100` ⇒ `1.0` ⇒ `100%`. Aligned; no mismatch.
(The `1.0` boundary test fails on base, passes on fix.)

---

## Paired nudge — `soundboard-out` on output/main-mix writes — **SUSPECT (dead broadcast)**

The emission itself is correct:
- `_nudge_soundboard_out` (web_server.py:394-413) is guarded by `_has_clients()`, wraps the
  send in try/except, and is fired only after the write succeeds (output route 1476-1484;
  main-mix route 1495-1503). Payload `{"type":"soundboard-out","target":<str>,"main_mix":<bool>}`.
- Tests: exactly one nudge per write, correct fields; no-clients path returns cleanly.

**But no client consumes it.** `grep -rn "soundboard-out"` across the repo matches only the
server, its docstring, and the new test. Every WS subscriber filters on type:
`soundboard.js:1821-1846` handles `tabs` / `slots` / `soundboard` (everything else returns);
`soundboard-popout.js:982-992` handles `tabs` / `slots` / `soundboard`; `sound-aurora.js:177`
handles only `soundboard`. Crucially **`settings.js` does not subscribe to WS at all** — it
rehydrates output/mix only on pane open (`scheduleLoad`). So the two duplicated state copies
(`soundboard.state.output/mix` and `settings.state.out/mix`) still drift, i.e. **PF-bug-6 is
not actually fixed** — the nudge is emitted into the void. The `_nudge_soundboard_out`
docstring's claim that "the client also tolerates the `"mix"` alias" is also false.

**Must-fix:** either wire the receivers (`soundboard.js`, `soundboard-popout.js`,
`settings.js`) to re-read `GET /api/soundboard/output` on `soundboard-out`, or drop the
broadcast and the misleading docstring.

---

## Gate / test-integrity

`make gate` → **EXIT 0**: `ruff check .` clean; `api_smoke.py --static-only` OK (54/54 bridge
slots resolve); `pytest -q` **50 passed**; eslint clean; qmllint clean.

- No gate rule weakened: the diff touches only `soundboard.py`, `web_server.py`,
  `tests/test_soundboard_lock.py` — no `Makefile`, ruff config, or smoke-tool changes.
- The new test file is discriminating for the lock, bug-4, bug-8, and the nudge (all fail on
  base), **except the two PF-bug-3 guards, which pass on base** (see PF-bug-3).
- The new concurrent-tab test only covers tab arrays; it does not exercise the
  `play_sound`/`_reap`/slot-`_procs` interleaving named in the PF-hardening-4 finding, and
  uses no timeout-based deadlock detection. It failed on base (good), but coverage is partial.

---

## Verdict

| Item | Verdict |
|---|---|
| PF-hardening-4 (single RLock; no blocking under lock) | **SUSPECT** |
| PF-bug-3 (trim errors when backend absent) | **UPHELD** (weak test) |
| PF-bug-4 (trim no cross-subject write) | **UPHELD** |
| PF-bug-8 (master-volume percent) | **UPHELD** |
| Pair nudge `soundboard-out` | **SUSPECT** |

**Overall: PASS-WITH-NITS.** The lock is deadlock-free, correctly ordered, and never held
across a blocking wait; the three route fixes are correct. Two real gaps remain.

### Must-fix
1. Guard `normalize_mix()` (`soundboard.py:1858-1879`): read `_multi_clip` and write
   `clip.gain` under `self._lock` (it is the one unguarded `_multi_clip` mutator; reachable via
   `POST /api/clip/normalize?kind=mix`).
2. Make the `soundboard-out` nudge actually do something — subscribe `soundboard.js` /
   `soundboard-popout.js` / (especially) `settings.js` to re-read `GET /api/soundboard/output`
   — or remove it and its false docstring. As shipped it fixes nothing (PF-bug-6).
3. Fix the PF-bug-3 tests to use a bridge whose `setClipTrim` is a harmless no-op, so they fail
   on base and actually pin the route guard.

### Nice-to-have
4. Hold the lock while *building* the `get_multi_clip_info` / multi-clip state responses too
   (snapshot `clip`, `_loaded_session_id`, channel state atomically), rather than only for the
   initial reference read.
5. Close the check-then-start window in `start_channel_recording` / `_start_channel` (e.g.
   hold a per-channel "starting" marker) so a double start cannot orphan a live recorder.
6. Return a 4xx (not 200 `{"ok":false}`) for unknown trim subjects.
7. Consider whether a growing `_save_config` and `_clear_missing_slots`' per-slot stat should
   really run under the lock (stall vectors), and note the unbounded tab growth
   (PF-hardening-6, still open) surfaced by the stress harness.

---

# Re-verification (pass 2 — final)

- **Branch tip**: `b9718f9` (adds the follow-ups for pass-1 must-fix #1/#3; must-fix #2 was a
  cross-branch client artifact on `fix/bug-bridge` and is **not** re-flagged).
- Harnesses re-run: `/tmp/opencode/harness2.py` (deadlock/re-entrancy),
  `/tmp/opencode/harness3.py` (lock-entrance sweep + recording-start race),
  `/tmp/opencode/harness4.py` (play/stop/reap/tab/clip/normalize/recording-start stress),
  `/tmp/opencode/spy2.py` (blocking-vs-lock probe), `/tmp/opencode/astcheck.py` (AST sweep).

## 1) Lock coverage of the newly-guarded methods — **UPHELD**

Counting-lock sweep (enters ≥ 1 ⇒ guarded; `normalize_mix` was 0 in pass 1):

```
normalize_mix                  enters+1   get_clip_waveform            enters+1
get_multi_clip_state           enters+1   get_clip_waveform_scoped     enters+2
get_multi_clip_channel_state   enters+1   get_clip_channel_waveforms   enters+1
get_multi_clip_info            enters+3   get_delete_confirm_disabled  enters+1
```

- **(a) Actually hold the lock** — confirmed for every listed method; `get_multi_clip_info`
  builds its whole response under the lock and re-enters via `get_multi_clip_state` (RLock).
- **(b) No blocking subprocess under the lock** — all of these are pure numpy/attribute reads;
  `normalize_mix → _mix_peak`, the waveform getters, and the multi-clip readers call no
  `subprocess.*`. The recording path is also clean: `ChannelRecorder.start()` only flips
  `_running`, allocates the ring buffer and `Thread.start()`s the capture thread (the pw-cat
  `Popen` happens **inside** `_capture_loop`, off the backend lock). The `spy2.py` probe still
  reports every `terminate`/`wait`/ffmpeg/recorder-`stop` running with the lock **free**.
- **(c) No new deadlock / lock-order inversion** — `start_channel_recording`/`_start_channel`
  now take backend `_lock` → `ChannelRecorder._lock` (inside `start()`); this is the same
  backend→recorder order as everywhere else, and `ChannelRecorder`/`ClipSessionStore` still
  never call back into the backend. No inverted path exists.

## 2) Concurrency / recording-start race — **UPHELD**

- 12-thread × 6 s combined stress (`play/stop/reap/add/move/delete/assign/clear/playing_state/
  trim/stop_all/normalize_mix/start_channel_recording/stop_channel_recording/multi_clip_info`):
  **~93,000 ops, 0 exceptions, 0 hung threads** → `NO DEADLOCK`.
- Passive harness (`harness2.py`) unchanged: `NO DEADLOCK`, re-entrancy `{play,add,nested}=ok`,
  `add_tab` completes in 0.000 s while a 0.6 s fake `wait()` runs (lock free during wait).
- **check-then-start window closed.** `FakeRecorder` instrumentation, **16 threads × 200
  rounds** of simultaneous `start_channel_recording("game")` on one backend:
  `{'ok': True, 'errors': 0}` — exactly **1** recorder started and **1** stored per round, so
  no orphaned recorder. (In pass 1 the create/start sat outside the lock; the fix moves it
  inside, and `start()` is non-blocking so it is safe to hold the lock across it.)

## 3) Tests are now discriminating — **UPHELD**

Shipped `tests/test_soundboard_lock.py` run against a read-only extract of base `366aea4`
(`git archive 366aea4 | tar -x -C /tmp/opencode/base2`; no worktree touched):
**12 failed, 7 passed**. Both `normalize_mix` lock tests and **all three PF-bug-3 tests**
(`test_clip_trim_absent_backend_raises`, `..._without_kind`, `..._guard_precedes_branch`) now
**FAIL on base** and PASS on the fix (19/19). The `_Bridge.setClipTrim` stub is a harmless
recording no-op, so base reaches it and returns the faked `{"status":"ok"}` while the fix
raises before dispatch — exactly the discriminating pair pass 1 asked for. The 7 base passes
are parity/non-regression cases (legacy trim, master-volume 0/50/100/150, no-clients).

## 4) Gate — **UPHELD**

`make gate` → **EXIT 0**: ruff clean; static bridge smoke 54/54 OK; `pytest -q` **53 passed**;
eslint clean; qmllint clean. `b9718f9` touches only `pulseforge/backend/soundboard.py` and
`tests/test_soundboard_lock.py` — no `Makefile`, ruff config, or smoke-tool change; no gate
rule weakened.

## Residuals (PASS-WITH-NITS, non-blocking)

- **`retarget_slots_for_file` (`soundboard.py:3020-3036`) is still unguarded** — it iterates
  `self.pages`, mutates `slot.name` and calls `_save_config()` with **no lock**; it is reachable
  from the Qt slot `MainWindow.retargetSlotsForFile` (`main.py:2143-2150`) concurrently with
  HTTP tab mutation. AST sweep flags it; it was missed by both passes. Severity is low/transient:
  I verified CPython does **not** raise "list changed size" on list append/iteration, so the
  effect is a possible stale rename/count or torn config write, not a crash or deadlock. It is
  the one remaining `pages` mutator outside the lock — worth guarding if the file is touched
  again, but it is not a hot path (fires only on an overwrite-with-rename).
- **`get_multi_clip_info` now calls `_loaded_session_name()` under the lock**, which calls
  `ClipSessionStore.load_session(sid)` — a filesystem manifest read — so that disk I/O now runs
  under `_lock` (it did not in pass 1). No inversion (the store takes no lock on the read path),
  no deadlock; a low-frequency stall vector only (`GET` editor-info). Same class as the existing
  `_save_config` / `_clear_missing_slots` in-lock I/O the fixer chose to keep.
- `cleanup()` (`3504`) reads `len(self.pages)` unguarded, but only at shutdown and it delegates
  to the locked `stop_playback`.

## Pass-2 verdict

| Item | Verdict |
|---|---|
| PF-hardening-4 — `normalize_mix` + multi-clip/waveform readers guarded | **UPHELD** |
| PF-hardening-4 — recording check-then-start race closed | **UPHELD** |
| PF-hardening-4 — no deadlock / correct lock order / no blocking under lock | **UPHELD** |
| PF-bug-3 — tests now discriminating + guard verified | **UPHELD** |
| Gate passes; no rule weakened | **UPHELD** |
| Residual: `retarget_slots_for_file` unguarded; `_loaded_session_name` disk I/O under lock | NITS |

**Final overall: PASS-WITH-NITS.** All pass-1 must-fixes (#1 `normalize_mix`, #3 the two
non-discriminating PF-bug-3 tests) are resolved and proven. No real reachable regression remains
(no deadlock, no corruption, no unguarded hot path); the two residual nits are low-severity,
non-polling code paths.
