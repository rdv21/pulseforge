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
