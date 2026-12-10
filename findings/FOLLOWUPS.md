# Follow-up findings

New findings discovered *during* Wave 2 (fixing/verification), outside the
scope of any single fixer branch. Same schema as `raw/*.md`. These feed the
next wave.

---

### PF-followup-1 — `soundboard-popout.js` is a second, divergent board surface (a11y + confirm parity)
- **severity**: medium
- **concern**: ux
- **location**: pulseforge/web/js/panels/soundboard-popout.js:262-278 (pads), :806 (clear), :611 (dialog)
- **evidence**: The pop-out renders its own copy of the board. Its pads are
  pointer-only (`role`/`tabindex` absent), its slot clear is unconfirmed, and
  its `showDialog` has no focus trap/Escape. Confirmed untouched by
  `fix/web-a11y` and pre-existing, so **not a regression**.
- **why**: Keyboard users get a working board in the wing surface but a broken
  one in the pop-out; the same destructive clear is confirmed in one place and
  not the other. Two copies also means every future board fix must be applied
  twice (see PF-architecture-9 / -11).
- **fix**: Either share the board rendering/keyboard/confirm logic between
  `panels/soundboard.js` and `panels/soundboard-popout.js`, or port the
  keyboard-activation, `confirmClear`, and trapped-dialog behaviour to the
  pop-out. Prefer de-duplication.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-3 — Residual nits from the clip-security fix (non-blocking)
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/web_server.py (`_coerce_float`), soundboard.py (`set_sound_folder`)
- **evidence**: Verifier pass-2 verdict (`findings/verify/clip-security.md`):
  (a) `_coerce_float` accepts `nan`, `inf`, `1e400` → HTTP 200 with a non-finite
  value instead of 400; (b) `set_sound_folder(<missing target>)` is a silent
  no-op that keeps the old folder (arguably fine, but undocumented); (c) the
  hardlink case is not covered by the containment tests.
- **why**: Non-finite gains/trims could propagate into DSP math as NaN; the
  rest is polish.
- **fix**: Reject non-finite in `_coerce_float` (400); document the
  missing-target no-op; add a hardlink test.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-4 — Sound-folder anchor is still repointable to any existing dir (deferred to auth)
- **severity**: medium
- **concern**: hardening
- **location**: pulseforge/backend/web_server.py (`/api/settings/sound-folder` route), soundboard.py (`set_sound_folder`)
- **evidence**: Verifier pass-2 verdict: `set_sound_folder` now refuses `/`,
  symlinks-to-`/`, missing and non-dir targets, but an API caller can still
  repoint the anchor to any **existing** directory (`/etc`, `/tmp`, `$HOME`),
  which then satisfies `is_allowed_source_path` for files under it.
- **why**: With the current unauthenticated network surface this widens the
  blast radius of PF-hardening-1. Blocked in practice only by the missing auth.
- **fix**: Do not chase this in isolation — resolve together with **D-1**
  (PF-hardening-1: localhost-by-default + LAN token auth). Possibly also pin
  the sound folder to a user-writable location at the config layer.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open (deferred to the auth wave)

---

### PF-followup-5 — Remaining inert `role="button"` spans + untrapped overlays (from a11y re-verification)
- **severity**: low
- **concern**: ux
- **location**: pulseforge/web/js/panels/sound-browser.js:195 (`.sbprev`), pulseforge/web/js/editors/clip-sessions.js:256,261 (`.rtog`); pop-out / mic-settings / settings-folder overlays; `shell/a11y.js` activator
- **evidence**: Verifier pass-2 verdict (`findings/verify/web-a11y.md`): `.sbprev`
  and `.rtog` are `role="button"` **without** `tabindex`, so still mouse-only;
  the pop-out, mic-settings and settings-folder overlays still lack the
  `wireModal` focus trap; the shared activator does not skip
  `disabled`/`aria-disabled` elements.
- **why**: Completes keyboard parity; otherwise a handful of controls stay
  unreachable.
- **fix**: Add `tabindex="0"` to those spans; apply `wireModal` to the remaining
  overlays; have `onButtonActivate` ignore `disabled`/`aria-disabled`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-6 — Visual residual contrast gaps (pre-existing, exposed by PF-visual)
- **severity**: low
- **concern**: visual
- **location**: pulseforge/web/css/app.css (`.fcLab.m`, `.tbtn` label), `#frame` blur gradient, `#popClip`
- **evidence**: Verifier pass-2 verdict (`findings/verify/visual.md`): after the
  contrast work, two strip labels still fail AA — `.fcLab.m` green ink
  **1.43:1** and the `.tbtn` STR/MUTE label on its ink fill **4.13:1**; the
  `data-finish="blur"` `#frame` is a hardcoded dark gradient not theme-scoped,
  so "light + blur" composites to ~#3a3c41 and fails all strip text (1.5–1.9:1);
  and `#popClip` still re-declares the palette with **no light override**
  (= PF-visual-12).
- **why**: These are real AA failures, but pre-existing — the fix improved
  rather than caused them. Fine to schedule, not block on.
- **fix**: Add `--green-ink` / an ink token for label-on-fill; scope the blur
  `#frame` to the theme; add contrast headroom (the current margins are
  razor-thin at 4.53/4.59); give `#popClip` light overrides (merge with
  PF-visual-12).
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-7 — QML residuals from the Theme refactor (non-blocking)
- **severity**: low
- **concern**: visual
- **location**: pulseforge/qml/components/Theme.qml (`scale`, `accentDim`), pulseforge/qml/SoundboardWindow.qml
- **evidence**: Verifier verdict (`findings/verify/qml.md`):
  (a) `Theme.scale` works in-engine but **nothing sets it** — the UI-scale
  mechanism is unreachable, so PF-visual-14's user-facing ask is only half met;
  (b) `Theme.accentDim` is dead — call sites still use a legacy `accentDeep`;
  (c) the clip-editor hint text still says "orange handles" (now amber);
  (d) two **pre-existing** latent QML bugs surfaced — `clipY` referenced before
  declaration, and a `clip` property shadowing `Item.clip` (present in the base,
  not regressions).
- **why**: (a) leaves the scale feature unusable; (d) are real latent defects.
- **fix**: Wire `Theme.scale` to a setting (config/UI) — needs a host change,
  so do it with the config work; drop/use `accentDim`; fix the hint copy; fix
  the two QML property bugs (rename `clip`; move `clipY`).
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-8 — `save_config` cache-swap trap + unconditional save (from config re-verification)
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/config.py (`save_config`, `update_config`)
- **evidence**: Verifier re-verification (`findings/verify/config.md`):
  (S1) `save_config(fresh_dict)` swaps the shared cache; a thread still holding
  the previous object can resurrect it — an API trap, unreachable in production
  (no caller passes a fresh dict); (S4) `update_config` always writes even when
  the mutator returns `False` (a redundant fsync).
- **why**: Latent footguns for future callers, not current bugs.
- **fix**: Make `save_config` merge into the existing cache rather than replace
  it; skip the write when the mutator signals "no change".
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-9 — Output-sync guard residuals (non-blocking, self-healing)
- **severity**: low
- **concern**: bug
- **location**: pulseforge/web/js/panels/soundboard.js, pulseforge/web/js/shell/settings.js (output/main-mix sync guard)
- **evidence**: Verifier final verdict (`findings/verify/bug-bridge.md`, pass 4):
  a dropped hydrate discards its sibling `main_mix` field (per-field application
  would need per-field write markers); a hung write freezes hydrates up to the
  bounded 5 s AbortController timeout; the exported direct setters bypass
  `settings.state.out` (no caller today); a stale failed POST can still toast.
- **why**: Each is transient/self-healing and no reachable correctness bug.
- **fix**: Split write markers per field if sibling-field application is wanted;
  have exported setters update the settings state; suppress the stale toast.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-10 — Remaining unguarded soundboard mutators (non-blocking)
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/soundboard.py (`retarget_slots_for_file` ~3020-3036, `cleanup`), `get_multi_clip_info`
- **evidence**: Verifier final verdict (`findings/verify/soundboard-lock.md`):
  `retarget_slots_for_file` iterates `pages`, mutates `slot.name`, and calls
  `_save_config` with no lock (reachable via the Qt slot `main.py:2146`) —
  missed by all lock passes; it's a stale-rename/torn-save risk, not a crash
  (CPython list iteration tolerates appends). `cleanup()` reads `len(pages)`
  unguarded (shutdown-only). `get_multi_clip_info` now does a
  `ClipSessionStore.load_session` manifest read (disk I/O) under `_lock`.
- **why**: Low-severity consistency risk; no reachable deadlock/corruption.
- **fix**: Take `self._lock` in `retarget_slots_for_file` and `cleanup`; snapshot
  under the lock and do the session-store read outside it.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-11 — Gate guard: anchor `DEF_RE` (nested defs) + static-scope limits
- **severity**: low
- **concern**: analysis
- **location**: tools/api_smoke.py (`DEF_RE`)
- **evidence**: Verifier final verdict (`findings/verify/gate-strength.md`):
  `DEF_RE` matches `def` at any indentation, so a nested `def` inside a bridge
  method can resolve a ghost slot → a renamed slot could be masked by a nested
  function of the same name. No live collision today (only `_recover`/`_try`/
  `_wait_and_create` are nested). Template-literal client paths and bracket
  bridge calls are also invisible (inherent static scope), and `setattr`/base-class
  slots are false positives (safe direction).
- **why**: The guard is the safety net for everything else; a false negative here
  is the worst class. Low realism, but cheap to tighten.
- **fix**: Anchor `DEF_RE` to class-body indentation (or parse with `ast`).
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-12 — LAN mode is plaintext HTTP (caveat, documented)
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/web_server.py (LAN mode), README
- **evidence**: Auth re-verification (`findings/verify/auth.md`): in LAN mode the
  token rides in `?token=` and the session cookie is not `Secure` (no TLS in
  LAN mode). `Referrer-Policy: no-referrer` mitigates leakage, but the token is
  cleartext on the wire.
- **why**: Acceptable for a trusted LAN + token, but worth stating and
  optionally addressing (TLS reverse proxy / short-lived tokens).
- **fix**: Document in README (done) and optionally recommend a TLS proxy for
  untrusted networks; consider `Secure`-only cookie when served via HTTPS.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-13 — Unity-EQ skip: docs/coverage nits (non-blocking)
- **severity**: low
- **concern**: perf
- **location**: pulseforge/backend/dsp.py (`BiquadPeak` unity skip), documented tolerance
- **evidence**: perf-dsp final verdict (`findings/verify/perf-dsp.md`):
  (1) `blen < 2` skip state-advance diverges from legacy, but the chain always
  uses 480-sample blocks (unreachable); (2) the documented `3e-3` static bound
  holds only inside the UI clamp (freq≥60, Q≤6) — outside it the residual is
  legacy's own numerical error, and `new == input` exactly anyway; (3) after a
  gain excursion a band's skip may not re-engage (perf loss for that band only;
  flat-EQ default still skips every block); (4) float64-input path differs
  (pre-existing, unreachable).
- **why**: No reachable artifact or regression; documentation/coverage polish.
- **fix**: Guard `blen < 2`; scope/justify the tolerance comment to the UI
  clamp; optionally resume skipping when the line is consistent again.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-14 — Palette audition state duplication + orphaned preset refresh
- **severity**: low
- **concern**: ux
- **location**: pulseforge/web/js/shell/palette.js (audition toggle), pulseforge/web/js/editors/mic-settings.js:660-661 (`refreshPresets`)
- **evidence**: web-misc verdict (`findings/verify/web-misc.md`): the palette
  Audition toggle uses a palette-private `auditioning` var instead of delegating
  to `PF.editors.clip.audition`, so it can desync from the editor / capture-pane
  state; and `refreshPresets()` is now orphaned (unreferenced, stale comment).
- **why**: Minor state-desync + dead code.
- **fix**: Delegate palette Audition to the editor's audition entry point; remove
  or rewire `refreshPresets`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-15 — Emit `broadcast_type("preset")` on EQ preset save/load
- **severity**: low
- **concern**: bug
- **location**: pulseforge/backend/web_server.py (EQ preset save/load routes)
- **evidence**: web-misc fix (`findings/verify/web-misc.md`): no code path emits
  `"preset"`; the dead client handlers were removed. Cross-window EQ-preset sync
  (`#eqPresetW`) therefore cannot work.
- **why**: A preset change in one window does not repaint the other's dropdown.
- **fix**: Add `server.broadcast_type("preset")` after the preset save/load
  routes and restore the (now-removed) client handlers in `panels/mic.js` and
  `editors/mic-settings.js`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-16 — Backend-misc residuals (non-blocking)
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/soundboard.py (`overwrite_source_file`, `MAX_CLIP_BYTES`), pulseforge/backend/vu_meter.py (`_fallback_loop`)
- **evidence**: backend-misc verdict (`findings/verify/backend-misc.md`):
  `overwrite_source_file` (~3045) still calls ffmpeg with no `timeout=` (bounded
  local input, lower risk); `MAX_CLIP_BYTES` is a post-buffer reject so the true
  memory bound is `-t 600` (~220 MiB/request) and the comment slightly
  overstates; `_fallback_loop` has `except Exception: pass` but is dead code.
- **why**: Minor robustness/comment accuracy; the decode path's real bound is
  the timeout + `-t`.
- **fix**: Add a `timeout=` to `overwrite_source_file`; correct the
  `MAX_CLIP_BYTES` comment (or add a pre-buffer streamed cap); remove the dead
  `_fallback_loop`.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-17 — Visual-polish residuals (non-blocking)
- **severity**: low
- **concern**: visual
- **location**: pulseforge/web/css/app.css (`.sw2.custom`), dark non-default accents in `#popClip`
- **evidence**: visual-polish final verdict (`findings/verify/visual-polish.md`):
  `.sw2.custom`'s "+" is `color:#fff` on a theme-independent rainbow gradient
  (1.21–1.49:1 — equally bad in both themes, pre-existing, not an accent
  gradient); and with accents now flowing into `#popClip`, the *extreme* dark
  violet/indigo gradient corner is 4.31/3.82:1 — but the label's glyph band
  (t≈0.3–0.7) is 5.5–7.0:1, so it is not a reachable text regression.
- **why**: Pre-existing / unreachable; disclosed rather than hidden.
- **fix**: Give `.sw2.custom` a theme-aware mark colour; optionally cap the dark
  accent ramp so its deep corner stays AA.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-2 — Scalar-param validation must be exhaustive, not per-route
- **severity**: low
- **concern**: hardening
- **location**: pulseforge/backend/web_server.py (route dispatch)
- **evidence**: PF-hardening-15 / PF-bug-9 were fixed route-by-route, and the
  first pass missed ~10 sites (mix/trim, mix/channel, mix/publish, clip/gain,
  clip/export, `_apply_edit_doc`). A per-route approach will keep missing
  sites.
- **why**: Same class of 500-with-`str(e)` will reappear with every new route.
- **fix**: After the second pass closes the known holes, add a **sweep/guard**
  so this cannot recur: a test that greps the handler table for raw
  `int(`/`float(` on query params, or route scalar parsing through one
  dispatch-level helper. Tie it to the `api_smoke` extension
  (PF-bug-7 / PF-architecture-6).
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

---

### PF-followup-18 — Misleading toast + y=1080 secondary-screen question (same pass as the bridge fix)
- **severity**: low
- **concern**: ux
- **location**: pulseforge/web/js/shell/window.js (`minimize`/`quit` toast)
- **evidence**: The old fallback read "Minimize to tray is available in the
  desktop app" — printed *in the desktop app*, so it read as false. Fixed in the
  same pass as PF-bug-19 to "Window controls unavailable: desktop bridge not
  connected" (and the same for `quit`), which states the real failure.
- **why**: A message that contradicts the context trains the user to ignore it.
- **fix**: done in this pass (window.js).
- **gate_risk**: low
- **needs_runtime**: no
- **status**: closed

---

### PF-bug-19 — Desktop bridge never connects: QtWebChannel client loaded from `qrc://` on an http page
- **severity**: high
- **concern**: functionality
- **location**: pulseforge/web/js/shell/window.js:90 (injected src); added pulseforge/web/js/vendor/qwebchannel.js
- **evidence**: The page runs from `http://127.0.0.1:8765/` and injected the
  QtWebChannel client with `src="qrc:///qtwebchannel/qwebchannel.js"`. Chromium
  blocks that cross-scheme load — the journal shows, once per window,
  `Not allowed to load local resource: qrc:///qtwebchannel/qwebchannel.js`
  (4x/launch). `QWebChannel`/`qt` therefore stay undefined → `state.bridge`
  stays null → every `PF.shell.window` bridgeCall silently returns false. The
  host logs `bridge.<name>` for every call (ui_host.py `_note`); a whole run's
  journal contains **zero** `bridge.` lines. Symptoms: titlebar Minimize/Close
  no-op (+ misleading toast), the wing opens in the DOM (`dom_wing=1`) but the
  OS window never grows (geometry stays 936x538), pop-outs can't be created.
- **fix**: Vendor `/usr/share/qt6/webchannel/qwebchannel.js` into the served
  tree as `pulseforge/web/js/vendor/qwebchannel.js` (served by `_serve_static`;
  `.js` already in the MIME map) and inject that origin-relative path instead.
  Proven: the served file returns 200/`application/javascript`/16054 B and
  defines `QWebChannel`; the served `window.js` now injects
  `js/vendor/qwebchannel.js` with zero `qrc://` refs. Simulated old-vs-new
  inject: `qrc://` → BLOCKED (exact journal error); `js/vendor/...` → LOADED.
- **why**: Without a linked bridge the entire frameless affordance set is dead.
- **gate_risk**: low
- **needs_runtime**: yes — the running instance (PID 43403) booted on the
  pre-fix page and has no reload route; a relaunch is required for the live app
  to pick it up (not performed: one shared running instance, owner in use).
- **status**: fixed (code + served artifact); live verification pending relaunch

---

### PF-note-20 — main window spawns at y=1080 on DP-1: INTENDED, not off-screen
- **severity**: info
- **concern**: n/a
- **location**: pulseforge/ui_host.py (~995 screen log), QML geometry
- **evidence**: Startup log: `screen DP-1 2752x1152 @ 0,1080 [primary]` and
  `screen DP-2 1920x1080 @ 457,0`. DP-1 is the PRIMARY and its origin is
  y=1080 (DP-2 sits above it at y=0..1080). So a main window at y=1080 lands at
  the top-left of the primary screen — fully on-screen. The host also documents
  that Wayland clients cannot position themselves (xdg-shell has no move
  request), so KWin places the window; the y value is a request, logged for
  diagnostics only. Not a bug; no change needed.
- **why**: Prevents a future "off-screen window" wild goose chase.
- **fix**: none.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: closed
