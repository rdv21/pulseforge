# UX scout — raw findings

Scope: both PulseForge UIs (plain-ES6 web panel `pulseforge/web/**` and the
PySide6/QML desktop UI `pulseforge/qml/**`). Read-only; every finding cites a
concrete `path:line` with quoted evidence. Ranked by severity.

### PF-ux-1 — Web Clip Editor "Discard…" is destructive and immediate; the ellipsis promises a confirmation that never comes
- **severity**: high
- **concern**: ux
- **location**: pulseforge/web/js/editors/clip.js:2165
- **evidence**: `if (txt.indexOf("Discard") >= 0) { swallow(e); clearClip(); return; }` — the handler calls `clearClip()` (line 1976) which POSTs `/api/soundboard/clip/clear` with no dialog. The button itself is labelled with an ellipsis: `pulseforge/web/index.html:114` `<button class="btn dng" id="disc" data-up="Discarded">Discard…</button>`. Contrast the same repo's *guarded* destructive paths: `confirmOverwrite()` (clip.js:445) and tab delete `confirmDelete()` (soundboard.js:1112) both open a dialog.
- **why**: The trailing "…" signals a follow-up step, so users click expecting a prompt and instead lose the currently-loaded mix/clip; there is no undo for Discard on the web surface.
- **fix**: Route the Discard branch through the existing `confirmDialog({ title: "Discard?", danger: true, confirmText: "Discard", onAccept: clearClip })`, or add a one-step undo toast.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-ux-2 — Web soundboard pads are pointer-only: keyboard users cannot play, assign, clear, or edit a slot
- **severity**: high
- **concern**: ux
- **location**: pulseforge/web/js/panels/soundboard.js:405
- **evidence**: `padEl()` builds `<div class="pad …">` with `d.innerHTML = padHTML(...)` and no `tabindex`/`role`; the renderer only emits bare spans — `padHTML` (line 386) produces `<span class="ph"><span title="Edit clip">✎</span><span title="Clear slot">✕</span></span>` with no `role`/`tabindex`. The only way to add a sound is a 400 ms press (`HOLD_MS = 400`, line 109) started in `onSetPointerDown` (line 1343), and the carousel itself is pointer pan (`onPointerMove`, line 1398).
- **why**: The core soundboard interaction (trigger/assign/clear/edit pads, page swipe) is unreachable without a mouse; `a11y.js` gives no roles/tabindex to `.pad`, unlike the same app's device pills which *are* fully keyboard-driven (`devices.js:226-252`).
- **fix**: Give each `.pad` `role="button"` + `tabindex="0"` and map Enter/Space to play / (empty) open browser; expose ✎/✕ as focusable buttons with `aria-label`; provide arrow-key page stepping as a keyboard equivalent of the wheel/pan.
- **gate_risk**: low  (attribute-only; no resting-pixel change)
- **needs_runtime**: no
- **status**: open

### PF-ux-3 — Web confirmation modals neither trap focus nor close on Escape
- **severity**: high
- **concern**: ux
- **location**: pulseforge/web/js/panels/soundboard.js:1213
- **evidence**: `showDialog(opts)` builds the overlay with `document.body.appendChild(ov)` (line 1274) and binds only a backdrop `click` (line 1265); there is no `keydown`/Escape listener and focus is never moved into the card. The Clip Editor's `confirmDialog` (clip.js:394) and `confirmOverwrite` (clip.js:445) are the same — no Escape, no initial focus. The sound-browser modal *does* implement it (`sound-browser.js:391-414` `onKey` handles Escape/Enter), showing the pattern exists but is not applied here.
- **why**: Keyboard and screen-reader users cannot dismiss a delete/overwrite prompt (Tab walks into the page behind the dimmed overlay, `aria-modal` is not even set on these two dialogs), producing a keyboard trap-free dead end.
- **fix**: Add an Escape handler that calls the cancel path and move focus to the first button (or the dialog) on open; set `role="dialog"`/`aria-modal="true"` and restore focus on close.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-ux-4 — `role="button"` spans are focusable but Enter/Space do nothing (close ✕, pad ✎/✕)
- **severity**: high
- **concern**: ux
- **location**: pulseforge/web/js/editors/clip.js:2131
- **evidence**: Close is handled only via the click event: `if (t.closest("[data-close]")) { swallow(e); close(); return; }`. The controls are `<span class="x" data-close="" role="button" tabindex="0" aria-label="Close Clip Editor">✕</span>` (`index.html:50`, `:119`, `:171`, `:167`). A `<span>` does not synthesize a `click` on Enter/Space, so a focus stop exists with no activation. The pad clear/edit spans (`soundboard.js:1480` `var ask = t.closest(".ph span")`) are the same.
- **why**: Tab order advertises affordances that are inert for keyboard users — misleading and WCAG 2.1.1 (Keyboard) failure.
- **fix**: Add a `keydown` (Enter/Space → `.click()`) handler for `[role="button"][tabindex="0"]`, or use a real `<button>` for close/clear/edit targets.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-ux-5 — A dropped WebSocket is shown only as a red dot: no text, no screen-reader state change, no toast
- **severity**: high
- **concern**: ux
- **location**: pulseforge/web/js/core/ws.js:35
- **evidence**: `setDown(down)` only mutates colour: `e.style.background = "var(--red)"; e.style.boxShadow = "0 0 9px var(--red)";`. The dot in markup is `index.html:21` `<div class="dot" title="Connected" role="status" aria-label="Connection status"></div>` — neither its `title` nor `aria-label` is updated, and `sock.onclose` (line 74) calls `setDown(true)` with no `PF.toasts` call. The titlebar's live region (`#toastbar`, `index.html:27`) never mentions the disconnect.
- **why**: Status is conveyed by colour alone (WCAG 1.4.1), so colour-blind users and screen-reader users get no signal, and any user keeps editing while writes silently fail/retry — no recovery guidance.
- **fix**: Update the dot's `title`/`aria-label` (e.g. "Disconnected — reconnecting") and emit a one-time `PF.toasts.err("Connection lost — reconnecting…")` on close, plus a recovery `ok` toast on reconnect.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-ux-6 — Terminology drift: the QML UI calls soundboard pages "tabs", the web panel calls them "pages"
- **severity**: medium
- **concern**: ux
- **location**: pulseforge/qml/SoundboardWindow.qml:1942
- **evidence**: QML: `text: "✕ Delete tab?"` (line 1942), `placeholderText: "Tab name"` (line 695), model/property `tabNames`/`activeTabName` (line 32-34). Web: `aria-label="Delete this page"` (`index.html:34`), and the handler `confirmDelete` says `title: "Delete page?"`, `message: "\u201c" + nm + "\u201d holds sounds…"` (`soundboard.js:1114-1122`).
- **why**: One concept, two names across the two UIs documented as feature-parallel; users moving between them, and any shared help/docs, will mis-map the term.
- **fix**: Pick one term ("page") and align the QML strings (`Delete page?`, `Page name`) and the web strings; keep code identifiers consistent.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-ux-7 — Same export action is named "Export" in the web editor but "Publish" in QML (and "Publish clip" in the palette)
- **severity**: medium
- **concern**: ux
- **location**: pulseforge/web/index.html:114
- **evidence**: Web editor primary action: `<button class="btn pri" id="expbtn" aria-expanded="false">★ Export → Soundboard</button>`; web palette: `{ ic: "\u2605", t: "Publish clip", … }` (`palette.js:34`); QML editor: `text: "★ Publish"` (`SoundboardWindow.qml:1684`).
- **why**: The web UI itself uses two verbs ("Export" button vs "Publish clip" command) for the same operation, and QML uses a third surface; discoverability and cross-UI knowledge transfer suffer.
- **fix**: Choose one verb per concept and apply it to the button, the palette command, and the QML button; keep "Overwrite"/"Save a copy" as the distinct sub-choices.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-ux-8 — Plausible fixture values are rendered as if they were live (no loading/placeholder state)
- **severity**: medium
- **concern**: ux
- **location**: pulseforge/web/index.html:28
- **evidence**: Resting markup shows real-looking live data: `<span id="tbMsg">All devices ready</span>` (line 28), `<span class="hstat" id="tbStat">6 sinks · 44.1 kHz</span>` (line 30), the Clip Editor identity chips `<span class="chip mono" id="clName">Teamfight Mix</span>` (line 54) and a prefilled name `<input … id="clTitle" value="Teamfight Mix" …>` (line 113). Modules hydrate quietly and only on a pane-open gesture, so with no backend the user still sees "All devices ready" and a loaded clip. When data is genuinely absent, the editor substitutes a kind label rather than an empty state (`clip.js:622` `display = isMix ? "Capture" : "Imported clip"`).
- **why**: Users believe devices are ready / a clip is loaded when the backend is unreachable, then act on phantom state; no skeleton or "loading" cue distinguishes fixture from fact.
- **fix**: Mark the resting values as placeholders (dimmed/"—"/"Loading…") and swap to real text only on the first successful hydrate; show an explicit empty state when a read returns no subject.
- **gate_risk**: medium  (changing the resting markup can move the pixel goldens `make gate` compares)
- **needs_runtime**: no
- **status**: open

### PF-ux-9 — QML destructive actions Clear-slot and Discard are immediate (no confirmation, no undo)
- **severity**: medium
- **concern**: ux
- **location**: pulseforge/qml/SoundboardWindow.qml:864
- **evidence**: Clear-slot: `onClicked: { PulseForge.clearSoundSlot(sbWindow.currentPage, index); loadSoundboard() }` with no dialog. Discard: `onClicked: { PulseForge.clearClip(); hasClip = false; clipWaveform = []; editorMode = false; … }` (line 1757-1762). Yet tab deletion *does* confirm (`showDeleteDialog`, line 237) and file overwrite *does* confirm (`showOverwriteDialog`, line 1734) — the guardrails are inconsistent.
- **why**: A single misclick silently discards the loaded clip or unbinds a pad; unlike Delete/Overwrite there is no in-app prompt.
- **fix**: Reuse the existing in-app overlay pattern (`deleteTabOverlay`) for a short "Clear this slot?" / "Discard clip?" confirm, matching the web UI's intent, or offer an undo.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-ux-10 — QML is mouse-only: pads, tab chips, channel select, and strip toggles are bare MouseAreas with no focus/Keys/Accessible
- **severity**: medium
- **concern**: ux
- **location**: pulseforge/qml/SoundboardWindow.qml:933
- **evidence**: Pad interaction is `MouseArea { … onPressAndHold: … }` (lines 933-954); tab delete ✕ appears only on hover `visible: tabChip._canDelete && tabChip._hovered` (line 573); the capture channel chips are `MouseArea { onClicked: … }` (line 1115). Strip controls are likewise `MouseArea` only (`components/ChannelStrip.qml:97,133,161`, `components/Fader.qml:109,147`, `components/ToggleButton.qml:32`). Grep for `Keys.`/`activeFocus`/`Accessible` in `qml/**` finds only three `Keys.onReturnPressed` in text fields and no `Accessible` anywhere.
- **why**: The desktop UI cannot be operated by keyboard and exposes no accessibility names/roles; hover-only affordances are also undiscoverable.
- **fix**: Wrap pad/tab/chip/toggle interactions in `TapHandler`+`Keys` on a focusable `Item` (or use `Button`/`AbstractButton`), give each an `Accessible.name`/`role`, and make ✕ persistent (not hover-only) via keyboard focus.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-ux-11 — Web clear-slot (✕ on a pad) is destructive with no confirmation or undo
- **severity**: medium
- **concern**: ux
- **location**: pulseforge/web/js/panels/soundboard.js:915
- **evidence**: `function clear(page, index) { … return write(postR("/api/soundboard/clear", { page: p, index: i }), function () { ok("Cleared pad " + (i + 1)); delete state.slots[p]; loadSlots(p); }, …) }` — invoked straight from `onSlidesClick` (line 1487 `clear(p0, i0)`). No `confirmDialog`/undo. The comparable web delete-page action *is* gated (`requestDeleteTab` → `confirmDelete`).
- **why**: An accidental click on the small ✕ silently unbinds a pad mid-session; no recovery.
- **fix**: Add a confirm (or an undo toast with a restore action) before `POST /api/soundboard/clear`, or require the same explicit gesture used for overwrite.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-ux-12 — Error copy is "…failed (network)" with no actionable next step
- **severity**: medium
- **concern**: ux
- **location**: pulseforge/web/js/panels/soundboard.js:245
- **evidence**: `if (tag) err(tag + " failed (" + ((res && res.status) || "network") + ")");` — repeated verbatim across modules: `devices.js:173` `route.label + " change failed (…)"`, `routing.js:234` `"Routing failed (…)"`, `capture.js:87`, `clip.js:545`. The good messages in the same codebase show what to do ("Press & hold", `soundboard.js:1706` "Pop-out is a real OS window in the Qt host — not available in this browser view").
- **why**: When a write fails the user cannot tell whether to retry, check the backend, or expect eventual success — dead-end error states.
- **fix**: Replace the generic template with per-action guidance (e.g. "Couldn't clear the pad — the mixer isn't responding. Retry?"), reserving the raw status for a detail/tooltip.
- **gate_risk**: none
- **needs_runtime**: no
- **status**: open

### PF-ux-13 — QML sliders POST on every `onMoved` tick while the web panel commits once on release (latency/parity gap)
- **severity**: medium
- **concern**: ux
- **location**: pulseforge/qml/SoundboardWindow.qml:979
- **evidence**: QML master volume: `onMoved: { sbWindow.masterVolume = value / 100; … PulseForge.setSoundboardMasterVolume(sbWindow.masterVolume) }` (lines 979-983); clip gain likewise `onMoved: sbWindow.applyClipGain(value)` (line 1530); trim sliders write on every `onValueChanged` while pressed (lines 1457-1462). The web panel deliberately coalesces: `master.addEventListener("input", onMasterInput); master.addEventListener("change", onMasterChange)` (`soundboard.js:1683-1684`) and rack levels commit on `change` only (`clip.js:1009-1014` "a drag is exactly ONE write").
- **why**: Dragging a QML slider issues a burst of backend writes (jank, load, possible race), and the two UIs behave differently for the same control.
- **fix**: Write on `onPressed`/release (`pressed` edge) or debounce/coalesce to one write per gesture in QML, matching the web panel's `change`-only commit.
- **gate_risk**: none
- **needs_runtime**: yes  (verifying the write volume needs the app/PipeWire running)
- **status**: open

### PF-ux-14 — Error toasts auto-dismiss in 2.2 s regardless of message length; no dismiss/pause control
- **severity**: low
- **concern**: ux
- **location**: pulseforge/web/js/shell/toasts.js:11
- **evidence**: `var HOLD_MS = 2200;` and `setTimeout(function () { el.classList.add("out"); … }, HOLD_MS)` (line 44) — same duration for `ok`/`info`/`err`. The toast has no close affordance and no hover-to-pause; a long error string (e.g. the "Sound folder: /very/long/path (created)" messages in `settings.js:801`) can be truncated by the fade before it is read.
- **why**: Users can miss failure messages entirely; errors are the messages most needing dwell time and manual dismissal.
- **fix**: Give `err` a longer hold, add a close button and pause-on-hover/focus, and scale the hold with message length.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open

### PF-ux-15 — Disabled controls give no reason: web `#revert`, the 3-page-floor delete, and the QML Capture button
- **severity**: low
- **concern**: ux
- **location**: pulseforge/web/index.html:102
- **evidence**: `<button class="btn ghost" id="revert" disabled>Revert</button>` — a permanently-disabled control with no `title`/explanation. Page delete at the floor sets `del.disabled = locked` with no tooltip (`soundboard.js:773-778`). QML: `<Button { text: "Capture Clip (15s)"; enabled: sbWindow.recState; … }` (`SoundboardWindow.qml:1182-1183`) — disabled with no hint that recording must be ON first.
- **why**: Users hit an unresponsive control and cannot discover how to enable it (dead-end), especially the Capture button whose prerequisite is a separate switch.
- **fix**: Add explanatory `title`/`aria-describedby` (e.g. "Enable Live Recording first") and, where sensible, swap the disabled state for a guidance state.
- **gate_risk**: low
- **needs_runtime**: no
- **status**: open
