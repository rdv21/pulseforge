# Adversarial verification — fix/web-misc (f1b1996)

Worktree: `/home/snow/.local/share/opencode/worktree/3746ed/fix-web-misc`
Branch: `fix/web-misc` @ f1b1996 (base `feature/ui-port`)
Scope: PF-bug-11 (dead WS subscriptions), PF-bug-14 (palette audition + publish)
Method: static read-only; `make gate` executed. No fixes, no commits.

## Verdict

**Overall: PASS-WITH-NITS**

Both findings are substantially UPHELD. The one substantive soft spot is that the
palette's audition toggle keeps its *own* private state instead of using the
editor's `state.auditioning` (unlike `publish()`, which delegates). This does not
falsify the stated fix, but it is the kind of cross-surface drift the surrounding
code takes pains to avoid. Plus one orphaned helper left behind.

---

## PF-bug-11 — dead WS subscriptions

### `"apps"` IS emitted (the fixer's correction is correct) — UPHELD

Evidence chain:
- `pulseforge/launch.py:259` — `bridge.appsChanged.connect(lambda: web_server.broadcast_type("apps"))` (guarded).
- `broadcast_type(kind)` → `self._broadcast(json.dumps({"type": str(kind)}))` (`web_server.py:447-455`).
- Handlers therefore live: `shell/strips.js:142` (`refreshApps()`), `panels/routing.js:92` (`load(true)` when pane open).

So leaving the `apps` subscriptions untouched is right; the original finding's claim
that BOTH types were dead was itself wrong, and the fixer committed the correction.

### `"preset"` is emitted by NO code path — UPHELD (removal is not a regression)

Repo-wide grep for emissions (`"type": "..."` / `broadcast_type(...)`) finds exactly:
`slots`, `tabs`, `editor`, `mic` (web_server + launch), `apps` (launch), plus the VU-thread
payloads `vu`, `spectrum`, `soundboard`, and `soundboard-out` (`web_server.py:468,480,516,917,538,553,586,493`;
`launch.py:259`). There is **no** `broadcast_type("preset")` and no literal `{"type":"preset"}`
anywhere. Removing the `msg.type === "preset"` branches in `panels/mic.js` and
`editors/mic-settings.js` removes a handler for a message the server never sends. Correct.

### No OTHER dead subscription missed — UPHELD (exhaustive)

Every emitted type has a live handler:

| emitted | handler |
|---|---|
| `vu` | `core/ws.js:89` (onVuCb) |
| `spectrum` | `mic/spectrum.js` onMsg (subscribe path) |
| `tabs` | `soundboard.js:1907`, `soundboard-popout.js:982` |
| `slots` | `soundboard.js:1926`, `soundboard-popout.js:988` |
| `soundboard` | `soundboard-popout.js:992` |
| `soundboard-out` | `soundboard.js:1937` |
| `editor` | `editors/clip.js:2342` |
| `mic` | `panels/mic.js:546`, `editors/mic-settings.js:435` |
| `apps` | `shell/strips.js:142`, `panels/routing.js:92` |

No handler references a type that is never emitted, with one benign exception:
`soundboard.js:1937` also tolerates the `"mix"` alias (`soundboard-out` || `mix`), which the
backend documents as a tolerated alias (`web_server.py:485`). Not dead code — the same branch
fires on the real `soundboard-out`.

### Regression: EQ preset dropdown (`#eqPresetW`) — not broken

The removed `preset` branch only called `loadPresetsW()` / `refreshPresets()` on a nudge that
never fired. Both windows still populate their dropdowns on the explicit gesture:
- wing: `panels/mic.js` calls `loadPresetsW()` from `hydrate()` (line 470); the wing's `#eqPresetW`
  change still routes through `onPresetChangeW` (line 585, exported at 627).
- window: `editors/mic-settings.js` calls `loadPresets()` from `hydrate()` (line ~455).
Zero behavior change for the dropdown.

**Nit (must-fix class: hygiene):** `editors/mic-settings.js:661` `refreshPresets()` is now
unreferenced (its only caller was the deleted branch), and its comment at line 660 still reads
`"Quiet variant for the {"type":"preset"} WS nudge"`. Orphaned code + stale comment.

---

## PF-bug-14 — palette Audition / Publish

### Audition toggle — UPHELD (within the palette)

`palette.js:134-146`: first run sets `auditioning = "game"` and POSTs
`/api/soundboard/channel/start {channel:"game"}`; second run sees `auditioning` truthy, POSTs
`/api/soundboard/channel/stop {channel:"game"}`, clears state. No double-start (the guard is
synchronous, set before the async POST resolves). Endpoints verified read-only:
`web_server.py:1523` (`channel/start` → `bridge.startChannelRecording`) and `:1528`
(`channel/stop` → `bridge.stopChannelRecording`). Correct.

**Nit (the one real soft spot):** the toggle state is a *palette-local* `var auditioning`
(line 134), independent of `PF.editors.clip`'s own `state.auditioning` (`clip.js:1826-1833`).
The commit message says it "match[es] PF.editors.clip.audition (start -> stop)", but unlike
`publish()` it does NOT delegate — it duplicates the logic with a second source of truth. If a
user auditions via the editor and then via the palette (or stops via the capture pane's
"All off"), the two states desync: the palette can send a second `start` for a channel it did
not start, or a `stop` for a channel already stopped. Low severity, but it is exactly the
duplicated-state pattern the review brief calls out. (Also: state is set optimistically without
inspecting the POST result.)

### Publish subject-aware + conflict path — UPHELD

`palette.js:155-180`: when `PF.editors.clip` is present it selects the subject via
`C.showingMix()` (falls back to `C.subjectOf().kind === "mix"`) and calls `C.publishMix` /
`C.publishClip`. Both are exported (`clip.js:2412-2413`, `showingMix` 2391, `subjectOf` 2408).
- `publishMix` POSTs `/api/soundboard/mix/publish`; `publishClip` POSTs
  `/api/soundboard/clip/publish` (`clip.js:2018-2044`).
- Both inspect the response: on `d.conflict` they call `resolveName(title)` (GET
  `/api/soundboard/clip/publish/resolve`) and surface an error — the editor's own conflict
  path, not a bare 200 check.
- Server shapes match: `clip/publish` returns `{path, conflict?}` (`web_server.py:1701-1708`);
  `mix/publish` returns `{path, conflict?}` with a truthful fallback reason (`web_server.py:2145-2190`);
  `clip/publish/resolve` exists (`web_server.py:1697`).

The no-editor fallback (`palette.js:166-179`) also stops trusting a bare 200: it requires
`d.path`, treats `d.conflict` as failure, and otherwise reports "no path"/"failed". Matches the
endpoint contract.

### Regression: palette with no clip/mix loaded — OK

If `PF.editors.clip` is absent the fallback runs against `#clTitle` (defaulting to
`"Teamfight Mix"`); with it present, `showingMix()` degrades to `state.mode === "cap"/"pf"`
and `publishMix`/`publishClip` are called with no name (reads `#clTitle`). No throw path
observed; delegation is wrapped in try/catch with a fall-through.

---

## `make gate`

```
ruff check .            All checks passed!
api_smoke.py --static   routes FAIL: 0, static FAIL: 0, RESULT: OK
pytest -q               130 passed
eslint                   clean
qmllint                  all QML clean
gate passed
```

Note: smoke reports 13 declared-but-client-untouched GET routes (pre-existing, informational,
incl. `/api/clip/gain` from PF-bug-12) and 0 unknown client targets. No new failure introduced
by this commit.

---

## Must-fix nits

1. **Palette audition state duplication** (`palette.js:134`): prefer delegating to
   `PF.editors.clip.audition("game")` (which already owns `state.auditioning`) or, at minimum,
   reconcile with the editor/capture-pane state so the two toggles cannot desync. The current
   comment overstates parity ("exactly like PF.editors.clip.audition").
2. **Orphaned `refreshPresets()`** (`editors/mic-settings.js:660-661`): now unused; remove it or
   repoint the comment. Non-functional, hygiene only.

## Refutation summary

| PF id | status | basis |
|---|---|---|
| PF-bug-11 | **UPHELD** | `apps` emitted (`launch.py:259`); `preset` emitted nowhere; removal correct; no other dead subscription; preset dropdown unaffected. Nit: orphaned `refreshPresets`. |
| PF-bug-14 Audition | **UPHELD** (nit) | toggle genuinely stops on 2nd run, no double-start; endpoints real. Nit: private state vs editor's `state.auditioning`. |
| PF-bug-14 Publish | **UPHELD** | subject-selected via `showingMix()` → `/mix/publish` vs `/clip/publish`; delegates to editor's `resolveName` conflict path; endpoints/shapes match. |

No claim required a REFUTED or FAIL disposition.
