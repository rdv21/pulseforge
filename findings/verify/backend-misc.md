# Verification — backend misc hardening (`fix/backend-misc`) — adversarial

Worktree: `/home/snow/.local/share/opencode/worktree/3746ed/fix-backend-misc`
Branch `fix/backend-misc` vs base `feature/ui-port`; single commit `21d6a00`
("harden(backend): tab cap, ffmpeg bounds, VU/WS limits, host port, open-file 504").
Scope: PF-hardening-6/8/10/11/12/14 and PF-bug-10/13 (with PF-bug-15 folded into
the tab cap).

Method: source audit of every diff hunk, plus independent harnesses run from the
worktree with `PYTHONPATH=$PWD` (importing the real modules, not the author's
tests, for the behavioural checks). I also ran the author's new tests, the
updated legacy suites, and `make gate`.

Env note: `pulseforge` is also installed in site-packages; always prefix with
`PYTHONPATH=$PWD` or the worktree copy is shadowed. `make dev-install` was run
first.

Gate / suite:
```
$ make gate                                                        → gate passed
        ruff: All checks passed!
        smoke-static: routes FAIL 0, static FAIL 0, RESULT OK
        pytest -q: 141 passed in 8.57s
        eslint clean ; qmllint: all QML clean
$ python3 tests/test_soundboard_move.py                            → PASSED: 44
$ python3 tests/test_soundboard_tabs.py                            → PASSED: 39
```
No rule weakened: the commit touches only `pulseforge/backend/*` and
`tests/*`; `pyproject.toml` (ruff `select = ["E9","F63","F7","F82","F811"]`) and
the Makefile are untouched.

---

## PF-hardening-6 / PF-bug-15 — backend tab cap — **UPHELD**

Source: `SoundboardBackend.add_tab` (`soundboard.py:1326-1333`) takes
`self._lock`, and *after* `_reap_locked()` refuses with
`raise TabLimitReached(self.MAX_TABS)` when `len(self.pages) >= MAX_TABS`.
`MAX_TABS = 16` (`soundboard.py:1180`).

Independent proof (`PYTHONPATH=$PWD .venv/bin/python`):
```
DIRECT raises TabLimitReached max= 16 count= 16
ROUTE  raises _TabLimitRefused  max= 16 tabs_len= 16     # srv._route_api("POST","/api/soundboard/tab/add",…)
delete_tab(1)= True count= 15
add after delete -> 15 count= 16                          # capacity reopens
```

* **Every path enforced.** The HTTP route (`web_server.py:2044-2055`) calls
  `bridge.addSoundboardTab()` → `main.addSoundboardTab` (`main.py:1837-1841`) →
  `self._soundboard.add_tab()`, so the direct, QML-slot and HTTP paths all hit
  the same guard. The route converts `TabLimitReached` into `_TabLimitRefused`.
* **409 shape holds.** `_handle_api` catches `_TabLimitRefused` and sends
  `_send_json(409, {"status":"refused","reason":"tab_limit","max":16,"tabs":[…]})`
  (`web_server.py:974-978`), a distinct shape from the success
  `{"status":"ok","index":N,"tabs":[…]}`. Caught before the generic
  `except Exception → 500` (clause order verified).
* **Delete reopens capacity** — proven above and by `delete_tab(index=1)` on a
  full board.
* **Cap sane vs the UI.** Web `MAX_PAGES = 16` (`soundboard.js:111`,
  `soundboard-popout.js:76`) and QML `visible: sbWindow.tabCount < 16`
  (`SoundboardWindow.qml:609`) — the backend value matches both.
* **Legacy tests: adapted, not weakened.** `test_soundboard_move.py` replaces
  `for _ in range(20): add_tab()` (23 pages) with a helper `load_with_pages(23)`
  that writes the config directly — legitimate, because `add_tab` now caps, and
  the script still asserts `get_tab_count() == 23` *and* that the reorder
  happened (ran it: `PASS: past MAX 16 (23 pages) a move is still allowed`,
  `PASS: past MAX 16 the order actually changed`). `test_soundboard_tabs.py`
  flips "no backend cap" assertions to cap assertions; `test_soundboard_lock.py`
  catches `TabLimitReached` and asserts `count == MAX_TABS` (deterministic:
  mutators only add, never delete; start count 3 < 16). These are honest
  adaptations to the new contract, not assertion relaxation.
* Nit: `addSoundboardTab` (QML slot) does not catch `TabLimitReached`, so a QML
  call past the cap would surface an uncaught Python exception rather than a
  clean refusal. The `+` control is hidden at 16, so this is unreachable in
  normal UI use.

## PF-hardening-8 — ffmpeg decode bounds — **UPHELD (with nits)**

Source (`soundboard.py:2943-2964`): the decode `cmd` now carries
`"-t", str(MAX_CLIP_SECONDS)` (an *output* option, placed after `-i`), and
`subprocess.run(cmd, capture_output=True, timeout=CLIP_DECODE_TIMEOUT)`.
`MAX_CLIP_SECONDS=600`, `CLIP_DECODE_TIMEOUT=120`,
`MAX_CLIP_BYTES = 600*48000*2*4 = 230_400_000` (~220 MiB).

* `-t` bounds the decoded duration at the source; the `timeout=` kills a wedged
  ffmpeg (`subprocess.TimeoutExpired` is caught by the surrounding
  `except Exception` → `return False`, so no 500/hang); a decoded stream past
  the byte cap is refused.
* Nits (not refutations):
  * The byte cap is checked **after** `capture_output` has buffered the whole
    decode — it is a post-hoc reject, not a streaming cap. The real memory bound
    is `-t 600` (~220 MiB per concurrent request), not the byte check; the
    comment "still cannot hand us an unbounded buffer" slightly overstates it.
    Still a strict improvement over the pre-fix unbounded decode.
  * One other ffmpeg call remains unbounded: `overwrite_source_file`
    (`soundboard.py:3045`) runs `subprocess.run(cmd, capture_output=True)` with
    **no timeout**. Its input is a locally-generated, already-capped WAV
    (`_export_clip_wav`), so it is not the hostile-input surface PF-hardening-8
    named, but it is an unbounded ffmpeg invocation. `_encode_clip_mp3`
    (`soundboard.py:3201`) does set `timeout=10`.

## PF-hardening-10 — VU logs instead of blanket except — **UPHELD (with a caveat)**

The three cited swallow sites now log:
* `MonitorProcess._redirect_to_monitor` — `except Exception as e:
  print(f"  VU: redirect failed …")` (`vu_meter.py:133-136`).
* `MonitorProcess._read_audio` — `except Exception as e: print("read failed …")`
  then `break` (`vu_meter.py:182-186`); behaviour (loop exits) unchanged.
* `VUMeterPoller._poll_loop` callback — `except Exception as e:
  self._log_callback_error(node_id, e)` (`vu_meter.py:277-286`), which is
  rate-limited to one line per node per `_CB_ERR_LOG_INTERVAL = 5.0s`
  (`vu_meter.py:291-301`), dispatch continuing to the remaining callbacks.

Poll cadence/dispatch unchanged (`time.sleep(self._interval)` untouched; the
logger does not sleep). The rate-limit state is only touched by the poll thread.

Caveat: the claim "the blanket `except: pass` is gone" is only partly true —
`MonitorProcess._fallback_loop` still has `except Exception: pass`
(`vu_meter.py:200`). That site was **not** in the finding's evidence, was not
touched by this commit, and `_fallback_loop` is **dead code** (defined at
`vu_meter.py:189`, never called). So it is a lingering debt, not a missed
regression.

## PF-hardening-11 — WebSocket payload cap — **UPHELD**

`_recv_frame` computes `payload_len` (including the 16/64-bit extended forms)
and then, **before** `mask_key`/`payload = self._recv_exact(payload_len)`,
does `if payload_len > WS_MAX_PAYLOAD: self._closed = True; return None`
(`web_server.py:213-220`). `WS_MAX_PAYLOAD = 64*1024`. The handler loop then
sees `is_closed`, breaks, and closes the socket — no allocation/buffering of the
declared length.

Author tests (all pass in the gate): oversized declared length → `None` +
`_closed`; normal frame decodes; a frame **at** the cap (64 KiB via the 64-bit
length form) decodes. Noted, not fixed: a slow-loris (frame bytes trickled
under the 1 s idle timeout, which `_recv_exact` resets on each `recv`) or a
stream of many tiny frames is still possible; the cap only bounds a single
frame's declared size.

## PF-hardening-12 — `get_peak_vu` pure read — **UPHELD**

`get_peak_vu` (`native_chain.py:887-895`) now only reads
`self._peak_display` under `_peak_lock` and returns `_linear_to_vu(display)` —
no write. The decay moved into the DSP block where, under the same lock,
`self._peak_display = max(peak, self._peak_display * PEAK_VU_DECAY)`
(`native_chain.py:643-646`).

Independent proof:
```
peak_vu: 0.8327611135200104 0.8327611135200104   # two calls share _peak_lock
peak_display= 0.25  peak= 0.5                    # unchanged by the reads
```
Ballistics are preserved: `PEAK_VU_DECAY = 0.95 ** (60 / (SAMPLE_RATE/BUFFER_SAMPLES))`
= `0.95 ** 0.6` = 0.96969, applied at 100 blocks/s ⇒ the same per-second decay
as the old 0.95 per read at ~60 reads/s. Nit: `_peak_display` now only decays
while the DSP loop runs; when the chain is stopped it freezes at its last value
rather than decaying on read. Harmless for a running meter.

## PF-hardening-14 — valid `# noqa` — **UPHELD**

`deepvqe.py:82` is now `import onnxruntime as ort  # noqa: PLC0415`, with the
rationale on the preceding comment lines. `ruff check` (gate config) reports no
invalid-directive warning, and `ruff check pulseforge/backend/deepvqe.py
--select PLC0415,RUF100` → `All checks passed!` (no unused-noqa warning). The
gate selects only `E9/F63/F7/F82/F811`, but ruff's syntax error for the old
prose-`noqa` is gone.

## PF-bug-10 — unified host-control port — **UPHELD**

`WebServer._host_control_base()` (`web_server.py:1125-1145`) resolves
`_host_control_port` → config `host.control_port` → `8790`, coerces to int, and
returns `""` for a non-positive port. Both consumers use it:
`_apply_window_settings` (`base = self._host_control_base(); if not base: return`)
and the `/api/host/open-file` route (`base = self._host_control_base()`; the old
`"%s:%d/open-file" % (base.rsplit…, cp)` is now `base + "/open-file"`). No route
hardcodes 8790 any more.

Independent proof:
```
host base: http://127.0.0.1:9123
disabled base: ''
openfile disabled -> {'ok': False, 'available': False, 'error': 'host unavailable'}
```
The author's `test_apply_window_settings_uses_resolved_port` additionally proves
the live-apply actually dials `http://127.0.0.1:9123/window?`.

## PF-bug-13 — open-file returns 504 — **UPHELD**

The route detects `payload.get("error") == "timeout"` and
`raise _HostTimeout(payload)` (`web_server.py:2028-2030`); `_handle_api` catches
`_HostTimeout` and sends `_send_json(504, e.payload)` (`web_server.py:979-982`),
where `payload = {"ok": false, "available": true, "error": "timeout"}` — the
documented body. Independent proof (monkeypatched `urlopen` returning that
payload on HTTP 200):
```
OPENFILE raises _HostTimeout payload= {'ok': False, 'available': True, 'error': 'timeout'}
```
The `HTTPError` branch (host's own 504) extracts the same payload and also
raises `_HostTimeout`. Non-timeout failures keep the previous 200 shapes
(`host unavailable`, `bad host response`).

---

## Verdict

| PF id | verdict |
|---|---|
| PF-hardening-6 / PF-bug-15 (tab cap + 409) | UPHELD |
| PF-hardening-8 (ffmpeg decode bounds) | UPHELD (2 nits) |
| PF-hardening-10 (VU logging) | UPHELD (dead-code swallow remains) |
| PF-hardening-11 (WS 64 KiB cap) | UPHELD |
| PF-hardening-12 (`get_peak_vu` pure read) | UPHELD |
| PF-hardening-14 (valid noqa) | UPHELD |
| PF-bug-10 (unified host port) | UPHELD |
| PF-bug-13 (open-file 504) | UPHELD |

**Overall: PASS-WITH-NITS.** No claim REFUTED. `make gate` passes with no rule
weakened, and the updated legacy suites are honest (verified by running them
directly: 44 + 39 checks pass, including reorder on a genuinely 23-page board).

Must-fix nits: none. Recommended follow-ups (non-blocking):
1. `overwrite_source_file` (`soundboard.py:3045`) still runs ffmpeg with no
   `timeout=`; add one for consistency with the other encode sites.
2. The `MAX_CLIP_BYTES` guard is a post-buffer reject — either document that the
   true memory bound is `-t 600`, or stream/limit the capture.
3. `MonitorProcess._fallback_loop` (`vu_meter.py:200`) still swallows all
   exceptions; remove the dead method or log there too.
4. (Context, pre-existing) `tests/test_soundboard_move.py` and
   `tests/test_soundboard_tabs.py` are standalone scripts that `make gate`
   (pytest) does **not** collect; wire them into the gate so their cap
   assertions are actually enforced by CI.
