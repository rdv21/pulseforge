# SPEC-1 — Soundboard Tabs (branch `feature/sb-tabs`, base `main` @ a8955bf)

Feature: user-facing **Page → Tab** rename, a scrollable tab strip supporting up to
16 tabs (backend uncapped), tab add/delete/rename, and persistence of tab names,
the last active tab, and the delete-confirm preference. 3x3 / 9 slots per tab.

## Files touched

### `pulseforge/backend/soundboard.py`
- `SoundboardBackend` class docstring — "3 pages" → "N tabs".
- Class constants added: `MIN_TABS = 3`, `SLOTS_PER_TAB = 9`, `MAX_TAB_NAME_LEN = 24`.
- `__init__` — `pages` now built from `MIN_TABS`/`SLOTS_PER_TAB`; added
  `self.tab_names: list[str]`, `self.last_active_tab: int`,
  `self.delete_confirm_disabled: bool`.
- `_load_config()` — reads `tab_names`, `last_active_tab`, `delete_confirm_disabled`;
  no longer caps at 3 pages; still reads the old `pages` array (backward compatible),
  fills missing names with `Tab <n>`, clamps `last_active_tab`.
- `_save_config()` — writes `tab_names`, `last_active_tab`, `delete_confirm_disabled`
  plus the full `pages` array (any number of tabs).
- New tab-model methods:
  - `add_tab() -> int`
  - `delete_tab(index) -> bool`
  - `rename_tab(index, name) -> str`
  - `get_tab_names() -> list[str]`
  - `get_tab_count() -> int`
  - `set_last_active_tab(index)` / `get_last_active_tab() -> int`
  - `tab_has_sounds(index) -> bool`
  - `get_delete_confirm_disabled() -> bool` / `set_delete_confirm_disabled(bool)`
  - helpers `_next_free_tab_name()`, `_dedupe_tab_name(base, exclude_index)`
- `get_slot()` bounds check extended from hardcoded `3` to `len(self.pages)`.
- `cleanup()` iterates `len(self.pages)` instead of hardcoded `3`.

### `pulseforge/main.py` (`PulseForgeBridge`, section "Soundboard Slots")
- New signal `soundboardTabsChanged = Signal()`.
- New slots (exact names): `getSoundboardTabNames()`, `getSoundboardTabCount()`,
  `addSoundboardTab()`, `deleteSoundboardTab(index)`, `renameSoundboardTab(index, name)`,
  `soundboardTabHasSounds(index)`, `getLastActiveSoundboardTab()`,
  `setLastActiveSoundboardTab(index)`, `getSoundboardDeleteConfirmDisabled()`,
  `setSoundboardDeleteConfirmDisabled(disabled)`.
- Existing `soundboardChanged` signal unchanged.

### `pulseforge/qml/SoundboardWindow.qml`
- Properties added: `tabNames`, `tabCount`, `activeTabName`, `tabChipWidth`,
  `showDeleteDialog`, `pendingDeleteIndex`, `pendingDeleteLabel`.
- New JS functions: `loadTabs()`, `selectTab(index)`, `scrollTabIntoView(index)`,
  `addTab()`, `requestDeleteTab(index)`, `confirmDeleteTab()`, `performDeleteTab(index)`,
  `commitTabName()`. `Component.onCompleted` now calls `loadTabs()`.
- `Connections` on `PulseForge` gained `onSoundboardTabsChanged` → `loadTabs()`.
- **Tab strip region** (replaced the old `RowLayout { Repeater { model: 3 } }`
  chip strip, between the assign-mode banner and the output selector): left/right
  arrow buttons, a `Flickable` (`tabFlick`) holding a `Row` (`tabRow`) with a
  `Repeater` over `sbWindow.tabNames`, faded edge gradients, thin horizontal
  `ScrollBar`, hover-reveal X per chip (hidden on the active tab and when
  `tabCount <= 3`), and the trailing "+" button (`visible: tabCount < 16`).
- **Rename label**: a `TextField` (`tabNameField`) inserted directly above the
  3x3 grid container; commits on Enter / focus-out via `renameSoundboardTab`,
  `maximumLength: 24`, reflects de-duped return value.
- **Delete confirm overlay**: `deleteTabOverlay` appended at end of file,
  mirroring `collisionOverlay`, with Delete / Cancel and a "Don't ask again"
  `CheckBox` persisting through `setSoundboardDeleteConfirmDisabled`.
- All user-facing "Page" strings replaced with tab naming.

## Verbatim verification output

Command: `cd /home/snow/.openclaw/workspace/.wt/sb-tabs && python3 -m py_compile $(find pulseforge -name '*.py')`
```
PY_COMPILE_OK
```

Command: `qmllint pulseforge/qml/SoundboardWindow.qml` → exit 0 (clean).
Command: `qmllint pulseforge/qml/components/*.qml` → exit 0 (clean).
Command: `qmllint pulseforge/qml/Main.qml` → exit 0 (clean).

Command: `node --check pulseforge/web/app.js`
```
NODE_OK
```

Command: `python3 tests/test_soundboard_tabs.py`
```
PASS: default tab count is 3
PASS: default names are Tab 1..3
PASS: default last_active_tab is 0
PASS: each tab has 9 slots
PASS: add_tab returns index 3
PASS: add_tab grows count to 4
PASS: new tab auto-named Tab 4
PASS: names auto-increment to Tab 6
PASS: add_tab digs first free name
PASS: add_tab past 16 works (no backend cap)
PASS: rename de-dupes to 'Tab 2 (2)'
PASS: rename stored the de-duped name
PASS: empty rename falls back to 'Tab 1'
PASS: rename truncates to 24 chars
PASS: tab_has_sounds True for bound tab
PASS: tab_has_sounds False for empty tab
PASS: delete refuses at exactly 3 tabs
PASS: delete of active tab refused
PASS: delete of out-of-range refused
PASS: delete succeeds when >3 and not active
PASS: count back to 3 after delete
PASS: delete unbinds the tab's slots
PASS: MP3 file still exists on disk after delete
PASS: reload preserves tab count
PASS: reload preserves names
PASS: reload preserves last_active_tab
PASS: reload preserves slot binding
PASS: reload preserves delete_confirm_disabled
PASS: empty user-created tab persisted
PASS: old config loads with 3 tabs
PASS: old config gets default names Tab 1/2/3
PASS: old config keeps existing sound
PASS: old config last_active_tab defaults to 0
PASS: write-back uses new shape (tab_names)
PASS: write-back persists last_active_tab
PASS: write-back persists delete_confirm_disabled

PASSED: 36   FAILED: 0
RESULT: PASS
```

## Notes for the integrator
- The QML tab strip region, the rename TextField (above the 3x3 grid) and the
  `deleteTabOverlay` at EOF are the conflict-prone areas against other branches.
- `SoundboardWindow.qml` still uses the `currentPage` property internally
  (3x3 grid slot calls) — only the user-facing labels changed from "Page" to "Tab".
- A bare `var final` in QML crashes `qmllint` 1.0 (reserved word); renamed to
  `finalName`. Avoid `final` as a QML JS identifier.

## How to revert
```
cd /home/snow/.openclaw/workspace/.wt/sb-tabs
git checkout main -- pulseforge/backend/soundboard.py pulseforge/main.py pulseforge/qml/SoundboardWindow.qml
rm -rf tests/ CHANGES.md
```
