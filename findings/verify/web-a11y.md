# Adversarial verification — fix/web-a11y (adf7c20)

Worktree: `/home/snow/.local/share/opencode/worktree/3746ed/fix-web-a11y`
Base: `chore/safety-net` … HEAD `adf7c20`
Method: read the full diff, then grep **every** caller/entry point for each
claimed fix and try to find a reachable break. The app cannot run here
(PipeWire + server), so this is static, but the claims are enumerated in the
finding and each is checked against the DOM/handler graph.

Diff touched exactly: `pulseforge/web/js/core/ws.js`,
`pulseforge/web/js/editors/clip.js`,
`pulseforge/web/js/panels/soundboard.js` (+ the `findings/DECISIONS.md`
base-offset artifact). `node --check` clean on all three.

Gate evidence (run by me):

```
$ make gate
.venv/bin/ruff check .            -> All checks passed!
api_smoke.py --static-only        -> routes FAIL: 0 · bridge FAIL: 0 · RESULT: OK
pytest -q                         -> 6 passed
eslint "pulseforge/web/**/*.js"   -> clean
qmllint                           -> all QML clean
  gate passed
```

The gate does **not** run a pixel/screenshot comparison (targets are
`ruff-gate smoke-static test web-lint qml-lint`), so "resting pixels" cannot be
asserted either way here.

---

## PF-ux-1 — Clip Editor "Discard…" confirms — **UPHELD**

Every trigger routes through the new confirm:

- The one and only UI trigger is the footer button
  `index.html:114` `<button … id="disc" data-up="Discarded">Discard…</button>`.
  It is a real `<button>`, so the keyboard path (Enter/Space) synthesises a
  `click`, which the capture-phase `onClick` sees.
- `clip.js:2247` now calls `confirmDiscard()` for that branch (was
  `clearClip()`).
- `confirmDiscard` (`clip.js:519-531`) routes to `confirmDialog({title:"Discard?",
  danger:true, onAccept: clearClip})`.
- `clearClip` (`clip.js:2058`) has **no other caller**: repo-wide grep finds it
  only inside `clip.js` (definition `2058`, module export `2410`, alias
  `discard: clearClip` `2411`, and `onAccept` `529`). The `PF.editors.clip.discard`
  / `clearClip` exports are not consumed anywhere in `pulseforge/web/**`, and
  the command palette (`palette.js`) has **no** Discard command (its 14 commands
  contain no clear/discard entry). The `nameConflictDialog` "Discard"
  (`clip.js:590`) is a different, non-destructive action (abort export) and
  correctly does not call `clearClip`. QML uses its own bridge path, out of
  scope.

**Verdict: UPHELD.**

---

## PF-ux-2 — soundboard pads keyboard-operable — **UPHELD** (with nits)

- `padEl()` now sets `role="button"` + `tabindex="0"` and a descriptive
  `aria-label` (`soundboard.js:439-453`); `.ph` spans are decorated
  (`decoratePh`, `419-431`).
- `onSetKeyDown` (`1641`) is delegated from `#sbSet` (`1832`) and mirrors the
  pointer flow: Enter/Space on a filled pad → `play()`, empty pad → `openBrowser()`
  (or `placeAt()` while armed), ✎/✕ → `openClipAt`/`confirmClear`, ArrowLeft/Right
  → `stepPage`.
- It calls `preventDefault()` **and** `stopPropagation()` for all handled keys
  (`1651-1653, 1666-1668, 1677-1679`), so Space does not scroll and the event
  cannot reach the shell handlers.
- No double-fire: a `<div>`/`<span>` with `role=button` does not synthesise a
  `click` on Enter/Space, so the explicit handler is the only activation.
- It cannot fire while a modal is open (modals are appended to `document.body`,
  outside `#sbSet`) nor while the inline rename input has focus (that input is
  in `.sbhead`, outside `#sbSet`).
- `tabindex` does not interfere with pointer/drag: drag/pan is on `pointerdown`
  (`1460`) and keyboard events never invoke it.

Nits (not blocking):
- A `.pad[role=button]` **contains** the focusable ✎/✕ `role=button` spans —
  nested interactive controls (invalid ARIA) and a longer per-pad tab stop.
- Arrow-key page step can lose focus: `stepPage → goTo → loadSlots` performs an
  async read whose callback calls `renderSlots()`, which does
  `grid.innerHTML = ""` (soundboard.js:486) and rebuilds every pad. The
  `focus()` issued synchronously in `onSetKeyDown` targets a node that is
  destroyed when the read lands (same for the `wireModal` focus-restore after a
  successful clear, which also rebuilds the grid). Focus falls to `<body>`.
  Static-only suspicion; worth a runtime check.
- The pop-out pads (`soundboard-popout.js`) remain pointer-only — the disclosed
  gap (see below).

**Verdict: UPHELD** for the wing surface the finding names; nits above.

---

## PF-ux-3 — modals trap focus + Escape — **SUSPECT**

The three constructors the finding names are fixed and the trap logic itself is
correct (`clip.js:398-444`, `soundboard.js:1275-1322`): both-direction wrap,
`card.contains(active)` leak check, Escape→cancel path, focus restore via
`teardown()`. But there is a concrete way the shared trap turns into a
**keyboard trap**, which is the exact failure this finding exists to prevent.

### Break — `offerExportChoice` dismisses the overlay without tearing down the trap

`soundboard.js:713-736` captures the `ov` returned by `showDialog(...)` and adds
a third button whose handler removes the overlay **directly**:

```
soundboard.js:732   if (ov && ov.parentNode) ov.parentNode.removeChild(ov);
```

`showDialog` appends a capture-phase `document` keydown listener in `wireModal`
(`1389`) and only removes it inside `close()`→`modal.teardown()` (`1385`). The
third button never calls `close()`, so the listener leaks. From then on every
`Tab` runs `onKey`: `focusables()` queries the now-detached `card`, `inside` is
false, so it `preventDefault()`s and calls `first.focus()` on a detached node —
**Tab becomes a no-op globally** until the user happens to press Escape (which
self-heals via `onCancel → close → teardown`). This is a WCAG 2.1.2 keyboard
trap introduced by the new listener; before the fix there was no global listener
to leak.

Reachability caveat I must state honestly: `offerExportChoice` is exported
(`1946`) but I found **no JS caller** (grep of all `pulseforge/**` for
`offerExportChoice` returns definition/export/comment only), so today this is a
latent defect in a public entry point rather than a live one — but it is the
same overlay helper the confirm dialogs use, so any future/consumer call trips
it.

Other overlays still lacking the trap (pre-existing, out of the finding's named
scope): `soundboard-popout.js:611 showDialog` (no Escape/focus/aria at all),
`mic-settings.js:680 openNameDialog` (no Escape/trap/aria-modal),
`settings.js:813` folder overlay (has Escape + aria-modal but no Tab trap, and
its `✕` span is inert). Only the popout one is covered by the fixer's disclosed
gap.

**Verdict: SUSPECT** — the named dialogs work, but the shared `showDialog`
return path bypasses `teardown()` and can create a global keyboard trap.

---

## PF-ux-4 — role=button spans respond to Enter/Space — **REFUTED**

The fix only handles the Clip Editor instance. `clip.js:2296-2306` added an
Enter/Space→`.click()` bridge whose selector is scoped to
`#popClip [role="button"][tabindex="0"]`. That fixes `index.html:50` (the Clip
Editor ✕). `#pfClose` (`index.html:167`) was already handled by the inline
script (`index.html:305-312`).

But the finding explicitly enumerated **all four** close spans
(`index.html:50, :119, :171, :167`), and two remain inert:

- **`index.html:119`** — `<span class="x" data-close="" role="button"
  tabindex="0" aria-label="Close Mic Settings">✕</span>`. It has a `click`
  listener only (`mic-settings.js:850`, via the capture `onClick` bound at
  `923`); `panels/mic.js` binds no keydown for it either. A `<span>` does not
  synthesise a click on Enter/Space, so this focus stop does nothing — exactly
  the WCAG 2.1.1 failure the finding describes. **Not disclosed.**
- **`index.html:171`** — the `#popSb` header ✕ (pop-out surface). Only
  `click`→`onCloseClick` (`soundboard-popout.js:1036-1037`). Covered by the
  disclosed popout gap, but still a cited, unfixed control.

(For completeness, the settings folder overlay ✕ at `settings.js:826` is a
third inert `role=button tabindex=0` span, pre-existing and outside the cited
set.)

Because the claim is general ("role=button spans respond to Enter/Space") and a
named, reachable, non-popout instance (`#popMic`) is still inert, the claim does
not hold.

**Verdict: REFUTED** (Clip Editor ✕ and pad ✎/✕ fixed; `#popMic` ✕ at
`index.html:119` / `mic-settings.js:850` still does nothing on Enter/Space).

---

## PF-ux-5 — WS drop shows text + aria + toast — **UPHELD** (one nit)

`ws.js:35-101`:

- `setDown()` now writes `title` **and** `aria-label`
  (`"Disconnected — reconnecting"` / `"Connected"`, `ws.js:48,58`) on the
  `role=status` dot, so status is no longer colour-only.
- Exactly one toast per drop: `onclose` fires `notify("err", …)` only when
  `!wasDown`, then sets `wasDown = true` (`97-98`); retries no longer retoast.
- One recovery: `onopen` reads `recovered = wasDown`, clears it, and toasts
  `"Reconnected"` only if a real drop happened (`77-80`).
- A deliberate `stop()` is silent: `stop()` sets `running = false` before
  `sock.close()` (`113-116`), so the `running && !wasDown` guard suppresses the
  toast on the resulting `onclose`. (`PF.ws.stop` has no caller today, but the
  logic is correct.)
- `notify` is fully guarded (missing `PF.toasts` is a no-op, `ws.js:38-41`).

Nit: `stop()`'s `onclose` still runs `setDown(true)`, so the dot/tooltip reads
"Disconnected — reconnecting" after an intentional stop even though no reconnect
will happen. Pre-existing red-dot behaviour, but the new label makes it
inaccurate. Not observed at runtime here.

**Verdict: UPHELD.**

---

## PF-ux-11 — clear-slot confirms — **UPHELD** (named surface; popout unconfirmed, disclosed)

On the wing surface every path is now gated:

- `onSlidesClick` ✕ branch → `confirmClear(p0,i0)` (`soundboard.js:1605`).
- keyboard ✕ branch → `confirmClear(pA,iA)` (`1655`).
- `confirmClear` (`964-982`) builds a `danger` `showDialog` with
  `onAccept: clear(p,i)`; `clear()` is now reached **only** via that callback
  inside `soundboard.js` (grep of `soundboard.js` for `clear(`: definition `950`,
  `onAccept` `978`). The public `clear` export has no external caller.

The pop-out's own ✕ still clears with **no** confirm:
`soundboard-popout.js:806` calls its local `clear(p0,i0)` directly from
`onPadsClick`. This is part of the fixer's disclosed gap (below) and is not a
regression (the popout's clear was unconfirmed before the diff too — the branch
never touched `soundboard-popout.js`).

**Verdict: UPHELD** for the named `soundboard.js` surface; popout is a
follow-up.

---

## Disclosed gap — `soundboard-popout.js` left pointer-only/unconfirmed

Confirmed genuine, and confirmed **not a regression**:

- The diff does not touch `soundboard-popout.js` at all.
- Its pads are built by `padOuter` (`soundboard-popout.js:262-278`) with no
  `role`/`tabindex`/`aria-label`; its handlers are pointer-only
  (`onPadsClick:792`, `onPadsPointerDown:1012-1013`).
- Its `✕` remains unconfirmed (`clear`, `806`).
- Its `showDialog` (`611`) has no Escape/focus-trap/`aria-modal`.

All pre-existing. **Recommend a follow-up finding** to bring the pop-out to
parity (pads keyboard-operable, clear confirmed, dialog trap, `#popSb` ✕
activation).

## Scope creep / gate evasion

None. Diff files: `ws.js`, `clip.js`, `soundboard.js` (+ the `DECISIONS.md`
base-offset removal, which is the known branch-topology artifact — `fix/web-a11y`
forked from `3957a06`, `chore/safety-net` added `DECISIONS.md` later, so HEAD
never had it). `eslint.config.mjs`, `Makefile`, `tools/`, `package.json` and
`tests/` are untouched; no `eslint-disable`/`# noqa`/`pytest.skip` added.

## Overall: **FAIL**

Must-fix:

1. **PF-ux-4** — activate Enter/Space for `#popMic`'s ✕
   (`index.html:119`; `mic-settings.js:850` is click-only, no keydown anywhere
   reaches it). This is the one cited control that is neither fixed nor covered
   by the disclosed pop-out gap. While there, apply the same to the pop-out
   `#popSb` ✕ (`index.html:171`).
2. **PF-ux-3** — close the leaked-trap hole: `offerExportChoice`
   (`soundboard.js:713-736`) removes the `showDialog` overlay without
   `teardown()`, leaving the `wireModal` capture keydown live. Either route the
   removal through the dialog's `close()`, or have `wireModal`'s `onKey`
   self-detach when `!ov.isConnected`.

Recommended follow-up findings:

- `soundboard-popout.js` parity (pads, unconfirmed clear at `:806`, no-trap
  `showDialog` at `:611`, inert `#popSb` ✕) — the disclosed gap.
- `mic-settings.js:680 openNameDialog` and `settings.js:813` folder overlay:
  missing focus trap / `aria-modal` / inert ✕ (pre-existing).
- Focus loss after `renderSlots()` rebuild (async `loadSlots` / successful
  clear) — restored/focused node is detached.
- Nested interactive controls: `.pad[role=button]` wrapping ✎/✕
  `role=button` spans.
- `ws.js` deliberate `stop()` still flips the dot to
  "Disconnected — reconnecting" (label now inaccurate).

---

# Re-verification (pass 2) — fix/web-a11y @ 94f3c7c

Commit `94f3c7c` claims PF-ux-4 + PF-ux-3 + the two nits are resolved. Gate
re-run by me:

```
$ make gate
ruff: All checks passed!
api_smoke.py --static-only -> routes FAIL: 0 · bridge FAIL: 0 · RESULT: OK
pytest -q                  -> 6 passed
eslint / qmllint           -> clean
  gate passed
```

Scope: `git diff --name-only chore/safety-net..HEAD` now lists `ws.js`,
`clip.js`, `soundboard.js`, `shell/a11y.js` and `findings/{DECISIONS,FOLLOWUPS}.md`.
`FOLLOWUPS.md` is a **base-offset artifact**, not a deletion by the fixer:
`git merge-base --is-ancestor f745268 HEAD` returns false and the merge-base is
`3957a06` (the branch forked before `chore/safety-net` added those files).
`eslint.config.mjs`, `Makefile`, `tests/`, `tools/`, `package.json` unchanged.

Method: I did **not** trust `/tmp/opencode/pf-test.js`. I installed real `jsdom`
(`/tmp/opencode/jsdomtest`) and wrote five independent harnesses that load the
**actual** branch files (`shell/a11y.js`, `panels/soundboard.js`,
`editors/clip.js`, `core/ws.js`) over the real `index.html` and drive real
capture/bubble `KeyboardEvent`s:

- `vfy-web-a11y.js` — a11y activator + clip.js wireModal: **28 ok / 0 fail**
- `vfy-sb.js` — soundboard pads/affordances: **18 ok / 0 fail**
- `vfy-focus.js` — nit(3) focus restore: **5 ok / 0 fail**
- `vfy-ws.js` — ws.js nit(4)/toast-once: **10 ok / 0 fail**
- `vfy-restore.js` / `vfy-export.js` — modal focus restore + `offerExportChoice`: **8 + 7 ok / 0 fail**

## PF-ux-4 — role=button spans respond to Enter/Space — **UPHELD**

The central `onButtonActivate` (`shell/a11y.js:302-325`) is registered on the
**window bubble** phase (`a11y.js:334`) and guarded by `e.defaultPrevented`.

- **#popMic ✕ / #popSb ✕ are now activatable.** Traced the full capture→bubble
  path: for those spans no ancestor keydown calls `stopPropagation` or
  `preventDefault`, so the event reaches `window` and the handler fires
  (`b.click()` → owner `onClick` → `close()`). jsdom proof (real index.html,
  real a11y.js): `#popMic ✕` Enter → click **once**, Space → click **once**;
  `#popSb ✕` Enter → click **once**; `#popClip ✕` Enter → click **once**.
- **No double activation.** Elements that own an Enter/Space handler are safe
  via the guard, both mechanisms verified:
  - owner calls `preventDefault`+`stopPropagation` (device pills `.dev`,
    sound-browser `.sbfile`/`.x`, settings `.sbdir`/SCALE tile, soundboard
    `#sbSet` pads): event never reaches `window` (stopPropagation) — and even
    when it bubbles, `defaultPrevented` makes the central handler skip.
    Harness: `#dev` owner fires once, central click count 0; pad Enter/Space
    plays exactly once (`/api/soundboard/play` delta == 1).
  - `#pfClose` calls `preventDefault` only (index.html inline handler): own
    keydown ran once, central **did not** add a synthetic click.
- **Native `<button>`s are not double-fired**: the handler skips
  `BUTTON/A/INPUT/SELECT/TEXTAREA` and only matches `[role="button"][tabindex="0"]`
  (native controls have no explicit role attr). Harness: a
  `<button role="button" tabindex="0">` gets 0 central clicks; a `role=switch`
  and a bare span are ignored.
- **Leftover grep (whole panel).** Every `role="button"`+`tabindex="0"`
  non-native element now has a path: index.html (`.x` ×3, `.dev` ×5,
  `.sh` ×15), soundboard pad/✎/✕, popout `.sbp-handle`/`.sbp-rx`, settings
  folder `✕`/`.sbdir`, sound-browser `.x`/`.sbfile`. No inert focusable
  `role=button` remains. Two `role="button"` elements are **not focusable**
  (no `tabindex`) so they are a PF-ux-2-class residue, not this finding:
  `sound-browser.js:195 .sbprev` (preview ▶) and `clip-sessions.js:256,261
  .rtog` (rename/erase) — still mouse-only. Recommended follow-up.
- **Modal isolation.** The central handler acts on `e.target`; with a dialog
  open `wireModal` traps focus in the card, so the target is a dialog control
  (a native `<button>`), which the handler ignores. Harness confirmed Enter on
  a native dialog button leaves a background `role=button` untouched.
- Nit: the handler does not consult `disabled`/`aria-disabled`; no such
  `role=button` element exists today, so it is defensive only.

**Verdict: UPHELD.** (Follow-up: make `.sbprev` / clip-session `.rtog`
focusable and keyboard-operable.)

## PF-ux-3 — modals trap focus + Escape — **UPHELD**

`wireModal` in **both** `soundboard.js:1306-1369` and `clip.js:393-452` is
byte-identical (only a comment differs) and now self-detaches via `attached()`
+ `teardown()` (`isConnected`, with a `documentElement.contains` fallback).

- **Self-detach fires.** Harness B: open `nameConflictDialog`, raw-`removeChild`
  it (the old `offerExportChoice` bug), then dispatch Tab — the capture handler
  runs `attached()===false → teardown()` and does **not** `preventDefault`, so
  the first Tab is free; a second Tab is also free (listener removed). Under the
  old code the first post-removal Tab was `preventDefault()`d onto a detached
  node (the global keyboard trap).
- **`offerExportChoice` fixed.** `soundboard.js:762-769` now calls
  `ov.__pfClose()` (exposed at `1437-1440`). Harness G: trap works while
  connected, `Save-to-folder` removes the overlay, and the very next Tab is
  free — no leaked listener.
- **No remaining raw-removal caller.** Grep of all `removeChild(` in
  `pulseforge/web/js`: every `pf-confirm`/`.pop` overlay removal is either a
  `close()` that calls `teardown()` first (`clip.js:486,584`,
  `soundboard.js:1432`) or the popout/mic-settings dialogs that have no trap at
  all (`soundboard-popout.js:635`, `mic-settings.js:704`). The
  `soundboard.js:768` `else` branch is a fallback that is never taken because
  `__pfClose` is always set.
- **No regression while connected.** Harness B/F: first control focused on
  open, `aria-modal="true"`, Tab on the last control wraps to the first
  (`defaultPrevented` + focus first), Escape closes and is `defaultPrevented`.
- **Focus restore on normal close.** Harness F: focus a real button → open
  dialog → backdrop-click close → `document.activeElement` is the original
  button again; a subsequent Tab is not trapped.

**Verdict: UPHELD.** (Pre-existing, unchanged: popout `showDialog`,
`mic-settings.js openNameDialog`, and the settings folder overlay still lack a
Tab trap — carry these as follow-ups, unchanged from pass 1.)

## Nit (3) — focus lost after async `renderSlots` — **UPHELD**

`renderSlots` now captures `focusDescriptor()` before `innerHTML=""` and calls
`restoreFocus(keep)` after the rebuild (`soundboard.js:478-521`). Harness D
with real `soundboard.js`: focus on a pad's ✕ is restored to the equivalent ✕
on the new node; focus on the pad is restored to the pad; unrelated focus
(e.g. a separate button) is left alone. `loadSlots`/`placeAt`/clear round-trips
now keep the keyboard's place.

## Nit (4) — dot label after deliberate `stop()` — **UPHELD**

`setDown(down, reconnecting)` (`ws.js:43-59`) and `onclose` passes `running`
(`ws.js:96`). Harness E: a drop with `running===true` labels the dot
`"Disconnected — reconnecting"`; `stop()` (which sets `running=false` before
`sock.close()`) yields exactly `"Disconnected"` and **no** err toast. Also
re-confirmed PF-ux-5 stays correct: one `err` toast on the first drop, none on
retries, and one `ok` "Reconnected" only after a real drop.

## Re-verification overall: **PASS-WITH-NITS**

Both must-fixes from pass 1 are resolved and independently reproduced against
the real code:

- PF-ux-4: **UPHELD** (was REFUTED).
- PF-ux-3: **UPHELD** (was SUSPECT).
- Nits 3 & 4: **UPHELD**.

No must-fix remains. Recommended follow-ups (none blocking):

1. `sound-browser.js:195 .sbprev` and `clip-sessions.js:256,261 .rtog` are
   `role="button"` without `tabindex` — add `tabindex="0"` so the central
   activator reaches them (preview / rename / erase are still mouse-only).
2. Pop-out + mic-settings + settings-folder overlay still lack focus traps /
   Escape (pre-existing; the popout one is the fixer's disclosed gap).
3. Defensive: have `onButtonActivate` skip `disabled`/`aria-disabled`
   `role=button` elements.
