# Adversarial verification — `fix/bug-bridge` (setup: `3bd894e`, `34e5d37`)

- **Worktree**: `/home/snow/.openclaw/workspace/worktree/3746ed/fix-bug-bridge`
- **Branch / base**: `fix/bug-bridge` ← `feature/ui-port`
- **Verifier stance**: falsify-first. Static analysis + real route/handler reads + a
  purpose-built Node/`vm` DOM harness that loads the actual panel JS. The app cannot
  be launched (no PipeWire/server). No fixes, no commits made.
- **Diff scope** (`git diff 366aea4..HEAD`): `pulseforge/main.py` (+7/-2),
  `pulseforge/web/js/panels/soundboard.js` (+33/-3),
  `pulseforge/web/js/shell/settings.js` (+22). `pulseforge/backend/*.py` untouched.
- **Gate**: `make dev-install` then `make gate` → **passed** (ruff clean, static bridge
  guard 0 FAIL, pytest 34 passed, eslint clean, qmllint clean).

Overall verdict: **PASS-WITH-NITS**.

---

## PF-bug-1 — "output toggle no longer silently no-ops; state hydrated from GET /api/soundboard/output"

**UPHELD (core claim) — with one SUSPECT/NIT (stale-hydration race).**

### GET → state mapping is correct, and inverts the same way the POST path does
`pulseforge/backend/web_server.py:1431-1437`:

```python
if path == "/api/soundboard/output" and method == "GET":
    sb = self._soundboard_backend(bridge)
    if sb is None:
        return {"available": False, "target": "pulseforge_stream", "main_mix": True}
    return {"target": sb.get_output_target(), "main_mix": sb.get_main_mix()}
```

`GET` returns `target ∈ {"pulseforge_aux","pulseforge_stream"}` (the sink names,
`SINKS` constants, `set_output_target` at `soundboard.py:3034` only accepts `AUX_BUS`/
`STREAM_SINK`) and a bool `main_mix`. `loadOutputState()`
(`soundboard.js:1783-1791`) does:

```js
if (d.target !== undefined && d.target !== null) state.output = tagOf(sinkOf(d.target));
if (typeof d.main_mix === "boolean") state.mix = d.main_mix;
```

`tagOf`/`sinkOf` (`soundboard.js:1040-1045`):
`sinkOf("pulseforge_aux")` → `indexOf("aux")>=0` → `SINKS.aux`; `tagOf(SINKS.aux)` → `"aux"`.
`sinkOf("pulseforge_stream")` → no `"aux"` → `SINKS.stream`; `tagOf` → `"stream"`.
This is the same mapping used by the POST/read-back path (`setOutput`, same file), so
it inverts correctly. The `sb is None` fallback (`target=stream`, `main_mix=true`)
matches the module defaults (`state.output="stream"`, `state.mix=true`).

POST wire/route cross-check: client posts `{output: sink}` (`soundboard.js:1073`),
`core/api.js` `WIRE["/api/soundboard/output"] = {output:"target"}` rewrites the key to
`target=pulseforge_aux|pulseforge_stream`, and the route reads
`params.get("target", ...)` into `set_output_target` (`web_server.py:1439-1445`). No
name mismatch. **Mapping confirmed.**

### `loadOutputState()` is on the load path, and `paintMix` is reachable
`hydrate()` (`soundboard.js:1795-1801`) now calls `loadOutputState()`; `hydrate()` runs
on the first rail click (`onRailClick`, `soundboard.js:1803-1811`). The wing boots
**closed** (`rail.js:init → apply(null)`, SPEC 11.5) and the pane is opened by that
click, so hydrate does run on first open. It is **not awaited** (fire-and-forget); the
base render in `init()` paints the defaults first, then hydration patches them. Minor
flash, not a defect.

### Removed short-circuit is safe (idempotent) — verified
The guard `if (tag === state.output) return null;` is gone (`soundboard.js:1061-1068`),
so a click on the already-active target now POSTs. `SoundboardBackend.set_output_target`
(`soundboard.py:3034-3038`) only assigns `self.output_target` (validated against the two
bus constants) and calls `_save_config()` — no reroute/restart/side effect; the target
is consumed lazily by `_get_playback_targets()` (`soundboard.py:1400-1405`). A redundant
POST is therefore harmless (extra config write only). The only external caller of
`setOutput` is `settings.js:541-542`, which ignores the return value and never relied on
the no-op:

```js
if (s && typeof s.setOutput === "function") { try { s.setOutput(want); state.out = want; return; } ... }
```

### Harness evidence (actual `soundboard.js` loaded in a `vm` sandbox)
- Hydrate against `{target:"pulseforge_aux", main_mix:false}`:
  `GET /api/soundboard/output` fired; aux pill `on=true`, stream pill `on=false`,
  `#sbMix` classes `off=true`.
- After hydrate, `setOutput("aux")` (already active) still POSTs
  `{output:"pulseforge_aux"}`; `setOutput("stream")` POSTs
  `{output:"pulseforge_stream"}` and stream pill becomes `on` — i.e. the old silent
  no-op is gone and both directions work.

### SUSPECT — stale-hydration race (nit, must-fix)
`loadOutputState()` has no ordering guard. Reproduced in the harness: with the panic
`GET /api/soundboard/output` deliberately held in flight, a `setOutput("aux")` (which
POSTs and repaints aux) is then followed by the **stale** GET resolving with the old
`target:"pulseforge_stream"`; the module repaints back to **stream** while the server
is **aux**. Result: the pill shows the wrong bus until the next nudge/reopen. Window is
small (local GET vs. a human opening Settings and clicking), and the removed guard means
a later click still corrects the server, but the module state can be transiently wrong.
Recommended: sequence-token the hydrate read (drop the response if a write started after
the GET was issued), the same fix pattern used elsewhere for in-flight hydrates.

---

## PF-bug-2 — "`setDeepvqeStrength` / `setAmbientNrLevel` persist the clamped value"

**UPHELD.**

`main.py:1300-1307`:
```python
def setDeepvqeStrength(self, strength: float):
    strength = max(0.0, min(1.0, strength))      # clamp ONCE
    self._mic_chain.set_deepvqe(strength=strength)
    self._config.setdefault("mic", {}).setdefault("deepvqe", {})["strength"] = strength
    config.save_config(self._config)
```
`main.py:1349-1355` does the same for `setAmbientNrLevel` (`level` clamped once, then
used for both the chain call and the persisted key). Read-back lives in
`getMicSettings` (`main.py:1476-1479` / `1485-1488`) → `int(strength*100)` /
`int(level*100)` from `self._config`, served by `GET /api/mic/settings`
(`web_server.py:2342-2343`).

Before/after for out-of-range input (`strength = 1.5`, i.e.
`POST /api/mic/deepvqe/strength?strength=1.5`, wire key `strength` via `WIRE`):

| | chain `set_deepvqe` | persisted `mic.deepvqe.strength` | `GET /api/mic/settings → strength` |
|---|---|---|---|
| before | `max(0,min(1,1.5))=1.0` | **1.5** (raw) | `int(1.5*100)` = **150** ❌ |
| after  | `1.0` | **1.0** | `int(1.0*100)` = **100** ✅ |

For `-0.5`: before persisted `-0.5` → GET `int(-0.5*100)` = **-50**; after persisted
`0.0` → GET **0**. The DSP already clamped internally
(`native_chain.set_deepvqe`, `dsp.AmbientNR.set_params`, both `np.clip` to 0..1), so only
the persisted value was wrong; the fix makes write and read-back agree. **Confirmed.**

NIT: no test covers this clamp/persist round-trip; `make gate` cannot catch a
regression of PF-bug-2 (the existing `tests/` exercise the soundboard backend, not these
bridge slots).

---

## PF-bug-6 — "client half: WS nudge handled; server half deferred"

**UPHELD (client half as scoped) — with a NIT that the user-visible bug is not fixed by
this commit.**

- `soundboard.js:1863-1872`: `onWs(msg)` returns `loadOutputState()` for
  `msg.type === "soundboard-out" || msg.type === "mix"`.
- `settings.js:526-533`: new `onWsNudge(msg)` returns `loadOutput()` for the same two
  types; subscribed in `init()` (`settings.js:995-1000`) via `PF.ws.subscribe`.
- `core/ws.js:81-90`: subscriber receives the **parsed** message object, so `msg.type`
  is the JSON `type`. The server emits this shape via `broadcast_type`
  (`web_server.py:359-367`). Handler type matching is correct.
- Graceful degradation confirmed: hydrate runs on rail click (`hydrate()`) and Settings
  hydrates on pane open (`loadOutput` via the `paneIsOpen` boot edge / scheduleLoad), so
  the surfaces are correct at rest even with **zero** nudges.

Harness evidence (actual `settings.js` loaded, `PF.ws.subscribe` captured):
- `init()` registered exactly 1 subscriber.
- `{type:"soundboard-out"}` → one `GET /api/soundboard/output`; aux pill `on`, mix `off`.
- `{type:"mix"}` alias → one GET.
- `{type:"vu"}` → **no** GET (correctly ignored).

NIT (no-fix): the server never broadcasts `"soundboard-out"` or `"mix"` today — the
`POST /api/soundboard/output` and `/api/soundboard/main-mix` handlers
(`web_server.py:1439-1459`) call no `broadcast_type`, and this diff does not touch
`web_server.py`. Therefore the reported cross-surface drift for PF-bug-6 is **not
resolved** by this commit; only the client half is prepared. The claim states this is
deferred, so it is not a scope violation — but it must be paired before the bug can be
closed (a comment in both files says so explicitly). Note this is the same "subscribing
to a type the server never sends" pattern `findings/raw/bugs.md` flags as PF-bug-11; here
it is a deliberate, commented pairing, so acceptable.

---

## Regression sweep / scope

- Only `main.py`, `panels/soundboard.js`, `shell/settings.js` changed. No
  `backend/*.py`; `main.py` edits are exactly the PF-bug-2 slots. **No scope creep.**
- `make gate` passed end-to-end (ruff, `tools/api_smoke.py --static-only` 0 FAIL,
  pytest 34 passed, eslint, qmllint). No `eslint-disable`/`noqa`/test skips added by the
  diff.
- The new Settings subscription early-returns on every non-matching push (including the
  ~30 fps `vu` stream), so it adds no measurable work at rest; verified with the `vu`
  case above.
- `loadOutputState` uses the quiet `read()`/`getR()` path, so a 404 (pixel harness) is
  silent and never blanks the pane. Confirmed by code inspection.

## Must-fix nits

1. **PF-bug-1 stale-hydration race** (`soundboard.js:1783-1791`): an in-flight hydrate
   `GET` can overwrite a newer user toggle (demonstrated). Add a sequence token / drop
   the response if a write began after the GET was issued.
2. **PF-bug-6 server pairing missing**: client nudge is inert until
   `POST /api/soundboard/output` and `/api/soundboard/main-mix` broadcast
   `"soundboard-out"`. Landing this branch alone leaves the user-visible drift.

## Non-blocking nits

3. No automated test for the PF-bug-2 clamp+persist+read-back contract. *(pass-2 note:
   this was subsequently addressed by `tests/test_mic_clamp.py` in `f8c21fc`.)*
4. `loadOutputState()` is fire-and-forget in `hydrate()` (unawaited), producing a brief
   default-state flash before the real bus is painted.

---

# Re-verification (pass 2) — commit `f8c21fc`

New commit `f8c21fc` ("guard stale output hydrate") adds a monotonic `outGen` token to
`panels/soundboard.js` and `shell/settings.js`, plus `tests/test_mic_clamp.py`. The
original must-fix nit (PF-bug-1 stale-hydrate race) is **addressed**, but a sibling
ordering case of the same class survives (see item 2 below). `make gate` re-run:
**passed** (ruff clean, static bridge 0 FAIL, **43 passed** = 34 + 9 new, eslint,
qmllint clean).

## Item 1 — original repro re-run: is the wrong-bus repaint gone? **UPHELD**

Re-ran the exact pass-1 harness (`/tmp/opencode/sb_race.js`: first `hydrate()` GET held
in flight, then `setOutput("aux")`, then the stale GET resolves with
`target:"pulseforge_stream"`). Result now:

```
after click, aux pill on= true
after stale GET resolves, aux pill on= true stream on= false
POSTs [{"output":"pulseforge_aux"}]
```

The stale hydrate is dropped (`loadOutputState` captured `gen=1`; `setOutput` bumped
`outGen=2`; `1 !== 2 ⇒ return`). Wrong-bus repaint gone. The same fix is present in
`settings.js` (`loadOutput`: `gen=++outGen` … `if (gen !== outGen) return;`) — the
settings harness `S-A` (loadOutput in flight → click aux → stale GET) also stays
`aux_on=true`.

## Item 2 — guard-hole probe

### 2a. Enumerated interleavings (soundboard.js harness `/tmp/opencode/sb_interleave.js`)
All asserted via the actual module; `outGen` is a plain monotonic counter with a capture
at issuance and an equality check at apply.

| interleaving | outcome | verdict |
|---|---|---|
| hydrate → toggle, hydrate GET resolves late | aux stays on; hydrate dropped | **UPHELD** |
| toggle(`aux`) → hydrate → toggle(`stream`); stale hydrate + stale t1 read-back, then t2 | final `stream` | **UPHELD** |
| two rapid toggles, t1 POST resolves *after* t2 | final `stream` (t1 read-back dropped) | **UPHELD** |
| toggle → toggle → t1 rejects late (stale ERROR revert) | final `stream`; **no** revert to aux | **UPHELD** |
| single toggle → its own POST fails (gen current) | reverts to `prev` (stream) | **UPHELD** (legit revert still allowed) |

### 2b. Error path respects `outGen`
`soundboard.js` `setOutput`/`setMainMix` onFail both start with `if (gen !== outGen) return;`
before `state.* = prev; paint*()`. Verified by the "stale ERROR revert" row above — a
late failure of toggle t1 cannot revert a newer t2. `settings.js` has no state revert on
write failure (it paints optimistically and only `api.post` toasts), and `outReadBack`'s
error branch is guarded (`if (gen === outGen) applyOutState(fallback);`). So no stale
error revert. **UPHELD.**
- Minor UX nit: `soundboard.js` `write()`'s fail closure emits
  `err(tag + " failed …")` *outside* `onFail`, so a stale failed POST still toasts even
  though the guard suppressed its state revert. Cosmetic only (state is correct).

### 2c. Any writer that applies state without the token?
Grep of every writer:
- `soundboard.js`: `setOutput`, `setMainMix`, `loadOutputState` all capture `++outGen`.
  The only other painter is `init()`'s resting `paintOutput(); paintMix();` (boot, no
  async, no server read) — intentionally unguarded.
- `settings.js`: async applies are only `applyOutState` from `loadOutput`/`outReadBack`
  (guarded) plus the synchronous `outReadBack` no-client fallback (same call, token
  current) and the optimistic paints in `onOutControlClick`/`writeOutput`/`writeMix`
  (user actions, token bumped immediately after). No unguarded async apply. **UPHELD.**

### 2d. Cross-surface consistency — **SUSPECT (latent, not currently reachable)**
`outGen` is module-scoped **per file**; the two counters are independent. Consistency
across the two modules is **not independently guaranteed** by the token. In the current
UI it holds because: (i) the only user-facing toggle is `settings.onOutControlClick →
writeOutput`, which bumps `settings.outGen` *and* (via `PF.panels.soundboard.setOutput`)
`soundboard.outGen`; and (ii) both modules hydrate from the *same*
`GET /api/soundboard/output`, so they converge. The exported
`PF.panels.soundboard.setOutput`/`setMainMix` remain public, though — a future direct
caller would bypass `settings.outGen` and could leave the Settings `state.out`/`state.mix`
stale. Latent coupling nit, no current caller (grep: only `settings.js:552/570`).
A second latent consequence: `outGen` is shared between the output control and the
main-mix control *within* each file, so a mix toggle can drop a concurrent output
read-back correction (the optimistic paint stands; the next hydrate self-heals).

### 2e. **Residual hole (SUSPECT)** — a hydrate issued *after* a toggle can still clobber it
The token enforces "newest **issuance** wins", which is not the same as "writes beat
reads". Harness `/tmp/opencode/sb_mirror.js`:

```
setOutput('aux')                     // gen=1, POST in flight, optimistic aux
<first sb pane open> → hydrate()     // gen=2, loadOutputState GET
GET resolves target:"pulseforge_stream"   // server has NOT yet processed the POST
POST resolves target:"pulseforge_aux"     // gen=1 → DROPPED
=> aux_on=false stream_on=true            // pill wrong; server ends on aux
```

Reachable in principle: user opens **Settings first**, flips the output, then opens the
**Soundboard** tab for the **first time** (the only `hydrate()` call — `hydratedOnce`) before
the POST round-trip completes; the hydrate's `GET` returns pre-write server state and,
being the newer token, wins. Human timing makes this unlikely, but it is the *mirror* of
the pass-1 nit and the `outGen` scheme does not close it. A robust guard would make a
write the highest priority (e.g. suppress/deprioritise hydrate application while a write
is in flight, or have writes bump a separate "write pending" latch), rather than a single
"latest issuance" counter.

## Item 3 — `tests/test_mic_clamp.py` asserts clamp at chain arg AND persisted value; fails pre-fix — **UPHELD**

- Structure: `test_deepvqe_strength_persists_clamped_value` and
  `test_ambient_nr_level_persists_clamped_value` (parametrised over
  `(1.5,1.0) (-0.5,0.0) (5.0,1.0) (0.4,0.4)`) each assert **three** things: the chain
  call arg (`b._mic_chain.calls == [("deepvqe", {"strength": clamped})]`), the persisted
  config (`b._config[...]["strength"] == clamped`), and the
  `GET /api/mic/settings` read-back (`getMicSettings(b)[...] == int(clamped*100)`). A third
  test checks independence/in-range no-op. `save_config`/`load_config` are monkeypatched
  (no disk).
- Empirically proven to fail pre-fix: I added a throwaway worktree at parent
  `366aea4` (pre-fix), copied the test in, and ran it — **6 failed, 3 passed** (the three
  out-of-range rows for each control), e.g.
  `assert 5.0 == 1.0`. The half that passed pre-fix is the chain-arg assertion (the old
  code already clamped the chain arg); the persisted-value and read-back assertions are
  exactly what catch the regression. Temp worktree removed; branch untouched.

## Item 4 — server-side broadcast still absent, not a regression — **UPHELD**
`f8c21fc` touches only `soundboard.js`, `settings.js`, `tests/test_mic_clamp.py`; it does
**not** touch `web_server.py`. `POST /api/soundboard/output` / `/api/soundboard/main-mix`
(`web_server.py:1439-1459`) still call no `broadcast_type`, and no `_nudge_*` covers
output/mix. Deferred as claimed; the client nudge remains inert but harmless. Not a
regression of this commit.

## Item 5 — `make gate` — **UPHELD**
```
ruff check . : All checks passed!
api_smoke --static-only : routes FAIL 0 / bridge FAIL 0 / RESULT OK
pytest -q : 43 passed
eslint : clean        qmllint : all QML clean
gate passed
```

## New overall verdict: **PASS-WITH-NITS**

The prior must-fix nit (PF-bug-1 stale hydrate issued *before* a toggle) is **resolved**
and the new test closes the PF-bug-2 coverage gap (proven to fail pre-fix). Gate is green
with no scope creep. One residual hole of the same class remains (2e: hydrate issued
*after* a toggle winning with pre-write server state) — low-likelihood in the current
wiring but real; plus the latent cross-module token coupling (2d) and cosmetic nits.
No blocking regression; recommend the 2e ordering be hardened (writes outrank reads)
before considering PF-bug-1 fully closed.

### Remaining nits (none newly must-fix at gate level, 2e recommended)
1. **2e** — write-vs-read ordering: a first-open hydrate that lands after a toggle can
   repaint the wrong bus. Harden by prioritising writes over reads.
2. **2d** — independent per-file `outGen`; the exported soundboard setters bypass the
   Settings token (latent).
3. Stale failed POST still toasts (`write()`'s `err(tag…)` outside the guarded `onFail`).
4. PF-bug-6 server broadcast still deferred (client nudge inert).

---

# Re-verification (pass 3) — commit `8472071`

`8472071` ("writes beat reads for output/main-mix hydrate") replaces the per-file `outGen`
with ONE shared guard object `window.PF.soundboardOutputSync` = `{readSeq, writeSeq,
settleSeq, inflight}`, defined identically (lazily) in both `panels/soundboard.js` and
`shell/settings.js`:
- `outWriteBegin()` → `++writeSeq; inflight++`; handle `settle()` → `inflight--; ++settleSeq`.
- `outReadFresh(S,rseq,sseq)` = `rseq === S.readSeq && S.inflight === 0 && sseq === S.settleSeq`.
Reads apply only when newest-read + no write in flight + no write settled since issue.
Only `soundboard.js` and `settings.js` changed (no server-side, no test changes).
`make gate` re-run: **passed** (ruff clean, static bridge 0 FAIL, 43 passed, eslint,
qmllint clean).

## Item 1 — mirror scenario + interleavings — **UPHELD**

Re-ran the exact pass-2 repro `sb_mirror.js` (toggle, then first-open hydrate, GET returns
pre-write state):

```
mirror race (toggle then first hydrate): aux_on=true stream_on=false (server ended aux)
```

Previously `stream_on=true`; now the hydrate is dropped (`inflight>0` freezes reads) and the
write's read-back settles to `aux`. Fixed.

New harness `combined.js` (loads the actual both-module pair; `S=PF.soundboardOutputSync`):

| case | result | expected | verdict |
|---|---|---|---|
| M1 hydrate GET resolves **before** POST settle | aux_on, inflight 0 | aux_on | **UPHELD** |
| M2 hydrate GET resolves **after** POST settle | aux_on, inflight 0 | aux_on | **UPHELD** |
| M3 hydrate during a **failing** write | reverts to prev (`stream_on`), inflight 0; stale hydrate dropped; a *fresh* read (nudge) then applies → `aux_on` | revert + no stuck guard | **UPHELD** |
| M4 two writes + a hydrate (w1 then w2, hydrate mid-flight) | `stream_on` (w2 wins), inflight 0 | stream_on | **UPHELD** |
| M6 five failed writes back-to-back | inflight 0 | 0 | **UPHELD** |

Leak probes: `leak.js` (soundboard rejected POST) and `leak2.js` (settings fallback rejected
POST) both end `inflight=0`. Timeout path is the same rejection branch: `core/api.js`'s
AbortController rejects `fetch` → `once()` returns `{ok:false}` → `write()`/`.then` fail
handler → `settle()`. `outWriteBegin`'s `done` latch makes `settle()` idempotent, and the
`if (S.inflight < 0) S.inflight = 0` clamp protects the counter. **No leaked `inflight`
found on error/timeout paths.**

## Item 2 — cross-module — **UPHELD for writes; SUSPECT for concurrent hydrates**

**Writes beat reads cross-module: UPHELD.** `combined.js` M7 (settings hydrate in flight,
then a Settings write that delegates to the panel) → `aux_on`, inflight 0. M8 (settings
read in flight, then a direct `soundboard.setOutput`) shows the shared `writeSeq=1,
inflight=1` visible to the settings reader and the stale settings read dropped. `M5` prints
a single object `{readSeq,writeSeq,settleSeq,inflight}`.

**But the shared `readSeq` couples the two modules' reads (new SUSPECT, minor).** Because
`outReadFresh` requires `rseq === S.readSeq` globally, the two concurrent nudge reads
compete: whichever module issues second is "newest" and applies; the other module's read is
**dropped**, so only one module's internal `state.out`/`state.mix` updates per nudge.
Harness `mutual2.js` with the real boot order (`shell.settings` inits before
`panels.soundboard`, per `boot.js` EXPECT): one nudge → 2 reads → `sbMixState` text is the
**soundboard** variant (`"off — you hear nothing"`), i.e. settings' read was dropped and
`settings.state.mix` stayed stale (DOM still painted correctly by soundboard; the DOM is
shared). Conversely with the other init order settings applies and soundboard's state goes
stale. Impact is limited because the DOM pills are shared, `onOutControlClick` trusts the
DOM `classList` (authoritative) for its XOR guard, and a subsequent write recomputes the
`prev` value — but internal per-module state can diverge.

**Failure coupling (demonstrated).** `failure.js`: one nudge issues 2 reads; the newest
(settings) resolves `ok:false` (simulated 404), the older (soundboard) resolves with valid
`target:"pulseforge_aux"`. Result: the successful older read is **dropped** by
`rseq !== S.readSeq`, so the DOM does **not** update (`aux_on=false`). A failed/hung newest
read therefore suppresses a successful older read across modules — a behavioural
regression vs. the pass-2 per-module counters, transient (self-heals on the next
nudge/pane-open). Recommend `readSeq`/newest-read be **per module**, while keeping
`writeSeq`/`settleSeq`/`inflight` shared (that is the part that must cross surfaces).

Also noted: a single dropped read discards its whole payload, so an unrelated write
settling during a hydrate also drops that hydrate's `main_mix` correction (the written
field is corrected by the write's own read-back; the sibling field self-heals next read).

## Item 3 — load order / module absence — **UPHELD**

`outSync()` is defensive: `var g = window.PF || (window.PF = {})`, then lazily creates the
object, so no reference to `window.PF.soundboardOutputSync` can throw before `PF`/panels
exist. Harness `loadorder.js`:
- **L1 settings-only** (no soundboard): loads, subscribes 1, issues `GET`, fallback write
  POSTs; guard object present. No throw.
- **L2 soundboard-only**: loads, writes, guard present. No throw.
- **L3 settings.js loaded before soundboard.js**: the object is identical across modules
  after actions (`S1 === S2` true).
- **L4 bare `window` (no `PF` at load)**: settings.js loads without throwing and creates
  `PF.shell`.

## Item 4 — genuinely shared + no writer bypasses it — **UPHELD**

One object: both files fetch `window.PF.soundboardOutputSync` via identical `outSync()`
(same identity asserted in M5/L3). Grep of every writer:
- `soundboard.js` — `setOutput`/`setMainMix` call `outWriteBegin()` first; `loadOutputState`
  uses `outSync()`+`outReadFresh`. Only other painter is `init()`'s resting
  `paintOutput(); paintMix();` (boot, synchronous, no server read).
- `settings.js` — `writeOutput`/`writeMix` delegate to the panel (which calls
  `outWriteBegin`) or, in the no-panel fallback, call `outWriteBegin` themselves; reads go
  through `loadOutput`/`outReadBack` (`outReadFresh`). `applyOutState` is only reached from
  those guarded reads plus the synchronous `outReadBack` no-client fallback and the
  optimistic user paints (same task as the write-begin). **No async writer applies state
  without the guard.**

## Item 5 — `make gate` — **UPHELD**
```
ruff check . : All checks passed!
api_smoke --static-only : routes FAIL 0 / bridge FAIL 0 / RESULT OK
pytest -q : 43 passed
eslint : clean        qmllint : all QML clean
gate passed
```

## New overall verdict: **PASS-WITH-NITS**

The pass-2 residual (2e, mirror race / "newest issuance wins") is **resolved**: writes now
outrank reads in both orderings, cross-module writes invalidate cross-module reads, and
`inflight` returns to 0 on success, failure, and timeout paths (no leak, no stuck guard).
Load order/absence is robust and the guard is genuinely one shared object with no bypassing
writer. PF-bug-2 test coverage remains as verified in pass 2. Gate is green with no scope
creep.

One minor SUSPECT remains, introduced by the *shared* `readSeq`: two modules' nudge reads
compete, so only one module's internal state updates per nudge, and a failed/hung newest
read drops a successful older read (demonstrated). DOM output stays correct (shared pills,
both read the same endpoint) and it self-heals, so this is non-blocking — but it is a
coupling regression vs. the pass-2 per-module counters and is worth fixing if convenient.

### Remaining nits (none blocking)
1. **Shared `readSeq` coupling** — make newest-read per module; keep
   `writeSeq`/`settleSeq`/`inflight` shared. (new)
2. A dropped read discards its sibling field (`main_mix`) too. (new, minor)
3. A hung write freezes all hydrates (both modules) until `api.js`'s 5 s timeout fires
   (bounded; acceptable). (new, minor)
4. Exported `setOutput`/`setMainMix` still bypass `settings.state.out` for a future direct
   caller (documented residual in the commit). (carried)
5. Stale failed POST still toasts (`write()`'s `err(tag…)` outside the guarded `onFail`).
   (carried)
6. PF-bug-6 server broadcast still deferred (client nudge inert). (carried)

---

# Re-verification (pass 4 — final) — commit `7fbe84a`

`7fbe84a` ("per-module readSeq, shared write markers") removes `readSeq` from the shared
object and gives each module its own local `var outReadSeq = 0`; `outReadFresh` now compares
`rseq === outReadSeq` (local). The shared object is now
`window.PF.soundboardOutputSync = {writeSeq, settleSeq, inflight}` — write markers stay
shared so a write in either module still freezes reads in both. Only `soundboard.js` and
`settings.js` changed. `make gate` re-run: **passed** (ruff clean, static bridge 0 FAIL,
43 passed, eslint, qmllint clean).

## Item 1 — `failure.js`: discarded sibling read — **UPHELD (fixed)**

Re-ran the exact pass-3 repro: one nudge issues 2 reads; the newest (settings) resolves
`ok:false` (404); the older (soundboard) resolves with valid `target:"pulseforge_aux"`.

```
failure coupling: aux_on= true stream_on= false mixTxt= "off — you hear nothing"
```

Previously `aux_on=false` (older success dropped). Now the soundboard read applies against
its own `outReadSeq`, independent of settings' failed read, and the DOM updates to aux.
`mixTxt` is the soundboard-painted variant, confirming the soundboard read applied.

## Item 2 — `mutual2.js`: both modules apply per nudge — **UPHELD (fixed)**

`both_apply.js` (real boot order: `shell.settings` inits before `panels.soundboard`; one
nudge → 2 reads) resolves each module's read with a *distinct* payload and watches the
paint tell, which distinguishes the two modules (`settings` paints `sbMixState` =
`"you hear nothing"`, `soundboard` paints `"off — you hear nothing"` / `"on — you hear
the sounds"`):

```
after settings read:  mixTxt= "you hear nothing"        (settings applied)
after soundboard read: mixTxt= "on — you hear the sounds" (soundboard applied)
```

Two transitions = **both** modules applied their own read on a single nudge; no
cross-module read competition remains. (`mutual2.js` also runs clean.)

## Item 3 — write-beats-read / mirror protection intact — **UPHELD**

Re-ran every prior harness against `7fbe84a`:

| harness | result | verdict |
|---|---|---|
| `sb_mirror.js` (write then first-open hydrate, GET pre-write) | `aux_on=true` | **UPHELD** |
| `sb_race.js` (hydrate then toggle) | `aux_on=true` | **UPHELD** |
| `sb_interleave.js` A–E (hydrate/toggle orders, two rapid toggles, stale error revert, legit revert) | all as expected | **UPHELD** |
| `set_interleave.js` S-A…S-D (settings load/read-back races) | all as expected | **UPHELD** |
| `combined.js` M1–M8 (both orderings of GET-vs-settle, failed write + fresh read, two writes + hydrate, five failed writes, cross-module read/write, shared writeSeq visibility) | all as expected, `inflight` 0 | **UPHELD** |

New cross-module mirror probe `mirror_cross.js` (soundboard write begins, *then* a nudge
issues both reads, both resolve with pre-write `stream`): the reads are dropped while
`inflight=1` (`aux_on` stays true from the write's optimistic paint; a read would have
reverted it to stream), and the write settles to `aux`, `inflight=0`. Write beats read
across modules. **UPHELD.**

## Item 4 — removed `readSeq` field unused; `inflight` drains — **UPHELD**

- Grep: no `S.readSeq`/`.readSeq` reference remains anywhere in `pulseforge/web/js/**`; the
  only sequence is the module-local `outReadSeq` (two definitions, both per-file). So no
  `undefined` comparison against the removed shared field. **UPHELD.**
- `inflight` returns to 0 on every reject path: `leak.js` (soundboard rejected POST) → 0,
  `leak2.js` (settings no-panel fallback rejected POST) → 0, `combined.js` M3/M6 → 0. The
  timeout path is the same `{ok:false}` branch (`core/api.js` AbortController rejects
  `fetch` → `once()` returns `{ok:false}` → `write()`/`.then` fail handler → `settle()`),
  and `settle()` is idempotent via the `done` latch. **UPHELD.**
- `loadorder.js` re-run: settings-only, soundboard-only, settings-before-soundboard (same
  object identity), bare-`window` — all load and run without throwing; shared object now
  `{writeSeq,settleSeq,inflight}`.

## Item 5 — `make gate` — **UPHELD**
```
ruff check . : All checks passed!
api_smoke --static-only : routes FAIL 0 / bridge FAIL 0 / RESULT OK
pytest -q : 43 passed
eslint : clean        qmllint : all QML clean
gate passed
```

## Final overall verdict: **PASS-WITH-NITS**

No real, reachable correctness regression found. The pass-3 coupling regression (shared
`readSeq` dropping a sibling's valid read and forcing single-winner hydration) is **fixed**
and verified both by the failure repro and by a two-transition probe proving both modules
apply. The mirror-race protection ("writes beat reads") is intact in both modules and both
orderings, including the cross-module write-then-read direction. The removed `readSeq` field
has no dangling references, and `inflight` drains on success/failure/timeout. Gate is green
with no scope creep.

Only already-accepted, self-healing/theoretical residuals remain (below); none block. Graded
PASS-WITH-NITS rather than PASS solely because these documented nits are still open, not
because of any defect introduced here.

### Remaining nits (all non-blocking; none reachable as a hard correctness bug)
1. A dropped hydrate discards its sibling `main_mix` field too (write markers are
   per-surface, not per-field); the written field is corrected by its own read-back and the
   sibling self-heals on the next read. (carried/acknowledged in the commit)
2. A hung write freezes hydrates in both modules until `api.js`'s bounded 5 s timeout fires.
   (bounded; acceptable)
3. Exported `PF.panels.soundboard.setOutput`/`setMainMix` still bypass `settings.state.out`
   for a future direct caller (no such caller today). (carried/documented)
4. A stale failed POST can still toast (`write()`'s `err(tag…)` is outside the guarded
   `onFail`); the state itself is correct. (carried, cosmetic)
5. PF-bug-6 server broadcast still deferred (client nudge inert). (explicitly out of scope)
