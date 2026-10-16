# SPEC-1 — Soundboard Tabs (branch `feature/sb-tabs`, base `main` @ a8955bf)

Feature: user-facing **Page → Tab** rename, a scrollable tab strip supporting up to
16 tabs (backend uncapped), tab add/delete/rename, and persistence of tab names,
the last active tab, and the delete-confirm preference. 3x3 / 9 slots per tab.
# CHANGES — SPEC-2 Soundboard Volume (editor gain + master volume + preview routing)

Branch: `feature/sb-volume` (base `main` @ a8955bf)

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
- `AudioClip`: added fields `gain: float = 1.0` and `source_path: str = ""`.
- `AudioClip.gained_samples` (property) → `trimmed_samples * gain` (raw, not clipped — for accurate peak reporting).
- `AudioClip.peak() -> float` → max abs of gained trimmed region.
- `AudioClip.is_clipping() -> bool` → `peak() > 1.0`.
- `SoundboardBackend.__init__`: added `master_volume: float = 1.0`.
- `_load_config` / `_save_config`: persist new top-level `master_volume` key (clamped 0–1, default 1.0).
- `set_clip_gain(gain)` / `get_clip_gain()` (clamp 0.0–2.0).
- `normalize_clip() -> float` (target −1 dBFS = 10^(−1/20) ≈ 0.8913; both directions; no-op returning current gain on no clip / zero peak; applies the clamp).
- `get_clip_clip_state() -> dict` → `{"gain", "peak", "clipping", "peak_db"}` (`peak_db = 20*log10(peak)`, guarded `-999.0` at zero).
- `set_master_volume(v)` (clamp 0–1, persists) / `get_master_volume()`.
- `get_clip_info()` extended with `gain`, `peak`, `clipping`, `peak_db`.
- `_export_clip_wav()`: now uses `clip.gained_samples`, clips to [−1,1] before int16 → both preview and published MP3 carry the gain.
- `play_sound()`: passes `--volume <master>` (clamped) to `pw-play`. Normal output-target behaviour unchanged.
- `play_clip_preview()`: **preview routing fix (item 14)** — plays to `["pulseforge_gaming"]` only, deliberately bypassing `_get_playback_targets()` (which dual-routes gaming+stream). Preview is intentionally independent of master volume (clip gain only).

### `pulseforge/main.py`
- Added Qt slots: `setClipGain(gain)`, `getClipGain() -> float`, `normalizeClip() -> float`, `getClipClipState() -> QVariant`, `getSoundboardMasterVolume() -> float`, `setSoundboardMasterVolume(v)`.

### `pulseforge/qml/SoundboardWindow.qml`
- New `sbWindow` properties: `clipGain` (real, default 1.0), `clipClipping` (bool), `masterVolume` (real, default 1.0).
- Helpers `gainDbText(pct)` and `applyClipGain(g)`.
- `loadClipInfo()` now loads `gain`/`clipping` from `getClipInfo()`.
- `Component.onCompleted` loads master volume.
- **Master Volume row added immediately below the 3x3 grid container** (inside the grid-view column, before the "Always-on recording" Rectangle): label + Slider 0–100 (%) + `%` readout, wired to `setSoundboardMasterVolume`.
- **Gain row added in the CLIP EDITOR** between the End trim slider and the Playback/Publish row: Slider 0.00–2.00 (step 0.01) bound to `clipGain`, `NNN% · +X.X dB` readout, red clip indicator (visible when `clipClipping`), and Normalize button.
- `clipEditorCanvas.onPaint`: bar heights scaled by `sbWindow.clipGain` and clamped with `Math.min(mid, ...)` so boosted bars never overflow; repaints on gain change.

### `tests/test_soundboard_volume.py` (new)
Headless test — no app start, no PipeWire, no ffmpeg. 18 checks.

## API names (integrator contract)
`AudioClip.gain`, `AudioClip.source_path`, `AudioClip.gained_samples`, `AudioClip.peak()`, `AudioClip.is_clipping()`;
`SoundboardBackend.set_clip_gain/get_clip_gain/normalize_clip/get_clip_clip_state/set_master_volume/get_master_volume`;
Qt: `setClipGain/getClipGain/normalizeClip/getClipClipState/getSoundboardMasterVolume/setSoundboardMasterVolume`;
QML properties: `clipGain`, `clipClipping`, `masterVolume`.

## Revert notes
All changes are additive/localized. To revert: `git revert <commit>` (or reset to a8955bf). No existing signatures were changed; `play_sound()` output-target logic and `_get_playback_targets()` are untouched. `web/` and the tab strip / tile pencil regions were not modified.

## QML regions edited (conflict resolution)
1. `Window` root property block (`clipGain`, `clipClipping`, `masterVolume`).
2. Helper functions after `loadClipInfo()` (`gainDbText`, `applyClipGain`).
3. `Component.onCompleted` (added master-volume load line).
4. Grid view: new Master Volume `RowLayout` immediately after the 3x3 grid `Rectangle`, before the "Always-on recording" `Rectangle`.
5. CLIP EDITOR: new Gain `RowLayout` between the End trim slider and the Playback/Publish row.
6. `clipEditorCanvas.onPaint` bar-height block only.

## Verbatim test output

```
$ cd /home/snow/.openclaw/workspace/.wt/sb-volume
$ python3 -m py_compile $(find pulseforge -name '*.py')
PYCOMPILE_OK
$ qmllint pulseforge/qml/SoundboardWindow.qml
QMLLINT_OK
$ node --check pulseforge/web/app.js
JS_OK
$ python3 tests/test_soundboard_volume.py
[PASS] normalize peak ≈ 0.8913 (−1 dBFS)  (peak=0.8913)
[PASS] normalize returns applied gain  (gain=1.7825)
[PASS] readout gain updated after normalize  (get_clip_gain=1.7825)
[PASS] hot clip (1.5) gets gain < 1  (gain=0.5942)
[PASS] quiet clip (0.1) gets gain > 1  (gain=2.0000)
[PASS] normalize no-op on zero peak  (gain=1.0)
[PASS] 0.6-peak @ 2.0x reports clipping  (peak=1.200)
[PASS] 0.3-peak @ 2.0x reports NOT clipping  (peak=0.600)
[PASS] set_clip_gain clamps to 2.0
[PASS] set_clip_gain clamps to 0.0
[PASS] WAV int16 peak scales with gain (unity > half)  (unity=16383 half=8191)
[PASS] boosted-to-clip clamps to full scale (no wraparound)  (max=32767 min=-32767)
[PASS] master volume persists across save/load  (loaded=0.42)
[PASS] master volume default is 1.0
[PASS] preview issued at least one pw-play command  (cmds=1)
[PASS] preview targets ONLY pulseforge_gaming  (targets=['pulseforge_gaming'])
[PASS] --target pulseforge_stream never present in a preview  (targets=['pulseforge_gaming'])
[PASS] play_sound passes --volume <master>  (vols=['0.5', '0.5'])

SUMMARY: 18/18 checks passed
================================================
```

## Notes for the integrator
- Preview is routed to `pulseforge_gaming` only and does NOT use the dual-output path; normal `play_sound()` still dual-routes when `output_target == pulseforge_gaming`.
- Normalize clamps to the 0.0–2.0 gain range, so a very quiet clip (peak 0.1) reaches gain 2.0 rather than the mathematically exact 8.9.
- `master_volume` is a new top-level key in `soundboard.json`; older configs load with the 1.0 default.
---
# CHANGES — SPEC 3: Edit an existing sound file in the clip editor

Branch: `feature/sb-fileedit` (base `main` @ a8955bf)
Feature: load a bound sound file into the clip editor, show its source, and
save it back — either as a **new** published clip or by **overwriting in place**.

## Files touched

| File | What |
| --- | --- |
| `pulseforge/backend/soundboard.py` | +157 lines: `AudioClip.source_path`, file load, overwrite, slot retarget |
| `pulseforge/main.py` | +54 lines: 5 new Qt slots for the QML surface |
| `pulseforge/qml/SoundboardWindow.qml` | +198 lines: pencil button, source badge, Overwrite button + confirm overlay |
| `tests/test_soundboard_fileedit.py` | new — headless ffmpeg round-trip tests (41 assertions) |

No other files touched. `web/` untouched. No unrelated reformatting.

## API added (exact names — integrator contract)

### `pulseforge/backend/soundboard.py`
- `AudioClip.source_path: str = ""` — file the clip was loaded from; empty for a
  fresh channel capture. If feature 2 (`sb-volume`) also declares `source_path`,
  the declarations are intentionally identical (same name/type/default) so the
  merge is a no-op.
- `SoundboardBackend.load_sound_file(path: str) -> bool` — decodes via
  `ffmpeg -i <path> -f f32le -acodec pcm_f32le -ac 2 -ar 48000 -`, reshapes to
  `(N, 2)` float32, sets `_current_clip` with `source_path=path`,
  `trim_start=0`, `trim_end=duration`. No length cap. Returns False (leaving the
  previous clip intact) on missing/bogus/empty audio.
- `SoundboardBackend.overwrite_source_file() -> bool` — exports the trimmed clip
  to an intermediate WAV via the existing `_export_clip_wav`, then re-encodes to
  a temp file in the source directory with a codec chosen by extension
  (`.wav`→`pcm_s16le`, `.mp3`→`libmp3lame 192k`, `.ogg`/`.opus`→`libopus 192k`,
  `.flac`→`flac`, else infer), then `os.replace()`s it over the original. False
  when the clip has no `source_path` or the encode fails (original never touched).
- `SoundboardBackend.get_current_source() -> str`
- `SoundboardBackend.retarget_slots_for_file(path: str, new_name: str) -> int` —
  sets `name` on every slot whose `file_path == path`, saves config, returns the
  count changed.
- `SoundboardBackend.SUPPORTED_FILE_EXTS` — `.mp3 .wav .ogg .flac .opus`, kept in
  sync with the assign dialog filter.

Gain note: overwrite composes via the shared `_export_clip_wav` path, so if
feature 2 makes that export gain/normalize-aware, overwrite inherits it without
any change here. Nothing in this patch depends on `AudioClip.gain` existing.

### `pulseforge/main.py` (Qt slots)
- `loadSoundFileIntoEditor(path: str) -> bool`
- `overwriteSourceFile() -> bool`
- `getCurrentClipSource() -> str`
- `openSoundFileInEditor(page: int, index: int) -> bool`
- `retargetSlotsForFile(path: str, new_name: str) -> int`

## QML regions edited (`pulseforge/qml/SoundboardWindow.qml`)

For conflict resolution, the touched regions and their anchors:

1. **Root property block (~line 42)** — added `property string clipSource: ""`
   and `property bool showOverwriteDialog: false`, plus a `_basename()` helper.
   *Adjacent to the `sb-tabs`/`publishedName` properties — merge both.*
2. **`loadClipInfo()` (~line 127)** — added `clipSource = PulseForge.getCurrentClipSource()`.
3. **After `resolveCollision()`** — added `openSlotInEditor()` and `doOverwrite()`.
4. **Grid tile `Repeater` (~line 425)** — added the **pencil** `Rectangle`
   (bottom-right, `visible: isAssigned && !assignMode`, `z: 10`, own `MouseArea`
   `pencilMA` with `hoverEnabled`) immediately after the clear-✕ block. Mirrors
   the ✕ pattern exactly; the pencil's own MouseArea keeps the tile's play
   MouseArea from firing.
5. **Editor "Waveform Editor" info bar (~line 765)** — added the
   `Source: <basename>` `Text` badge, visible when `clipSource !== ""`.
6. **Editor publish row (~line 1090)** — added the **Overwrite** `Button`
   (`visible: clipSource !== ""`) right after `publishBtn`.
7. **End of file (~line 1290)** — added the `overwriteOverlay` confirm dialog
   (`z: 1001`, mirrors `collisionOverlay`), warning that all slots using the file
   will change; Cancel / Overwrite → `doOverwrite()`.

Ownership respected: no edits to the tab strip, gain slider, normalize, clip
indicator, master volume, or preview routing.

## Verification (all run in the worktree)

```
python3 -m py_compile $(find pulseforge -name '*.py')   # OK
qmllint pulseforge/qml/SoundboardWindow.qml             # clean (no output)
node --check pulseforge/web/app.js                      # OK
```

### Test command + verbatim output

```
$ cd /home/snow/.openclaw/workspace/.wt/sb-fileedit && python3 tests/test_soundboard_fileedit.py
```

```
temp dir: /tmp/pf_sb_fileedit_tbwz_35s

  Soundboard: loaded 'tone.wav' (2.0s) into editor
[PASS] load_sound_file(wav) returns True
[PASS] _current_clip is set
[PASS] source_path == path  (got '/tmp/pf_sb_fileedit_tbwz_35s/tone.wav')
[PASS] isinstance AudioClip
[PASS] duration ~= 2.0  (got 2.0000)
[PASS] trim_start == 0  (got 0.0)
[PASS] trim_end == duration  (got 2.0)
[PASS] samples are float32 stereo  (dtype=float32 shape=(96000, 2))
[PASS] samples ~= 96000 frames  (got 96000)
[PASS] get_current_source() == path
[PASS] get_clip_waveform() non-empty  (200 peaks)
[PASS] waveform peaks are dicts with peak/rms
  Soundboard: load failed for 'not_audio.txt': [in#0 @ 0x556e272f0b80] Error opening input: Invalid data found when processing input
Error opening input file /tmp/pf_sb_fileedit_tbwz_35s/not_audio.txt.
Error opening input files: Invalid data found
[PASS] load_sound_file(bogus) returns False
[PASS] previous clip intact after bogus load
[PASS] load_sound_file('') returns False
[PASS] load_sound_file(missing) returns False
  Soundboard: loaded 'tone.wav' (2.0s) into editor
[PASS] trim applied (0.5..1.5)
[PASS] trimmed_duration ~= 1.0
  Soundboard: overwrote /tmp/pf_sb_fileedit_tbwz_35s/tone.wav
[PASS] overwrite_source_file(wav) returns True
[PASS] overwritten wav is a readable WAV
[PASS] overwritten wav duration ~= 1.0s  (got 1.0000)
[PASS] file replaced atomically at same path
[PASS] overwrite used a temp+replace (inode changed or same path kept)
[PASS] no temp overwrite files left behind  ([])
[PASS] created source mp3 via ffmpeg
  Soundboard: loaded 'tone2.mp3' (2.0s) into editor
[PASS] load_sound_file(mp3) returns True
[PASS] mp3 duration ~= 2.0 before  (got 2.0000)
  Soundboard: overwrote /tmp/pf_sb_fileedit_tbwz_35s/tone2.mp3
[PASS] overwrite_source_file(mp3) returns True
[PASS] mp3 duration shrank after overwrite  (before=2.0000 after=1.0000)
  Soundboard: loaded 'tone2.mp3' (1.0s) into editor
[PASS] re-load overwritten mp3 succeeds
[PASS] re-loaded mp3 duration ~= 1.0s  (got 1.0000)
[PASS] overwrite on no clip returns False
[PASS] overwrite on capture (no source_path) returns False
[PASS] get_current_source() '' for capture
[PASS] retarget returns count 2  (got 2)
[PASS] matching slot 0 renamed
[PASS] matching slot 1 renamed
[PASS] non-matching slot untouched
[PASS] non-matching path returns 0
[PASS] file_path preserved on rename
[PASS] renamed slot persisted to config

====================================================
SUMMARY: 41/41 passed, 0 failed
====================================================
EXIT=0

```

Additional manual codec sweep (not in the committed test): `.ogg`, `.opus`
(libopus) and `.flac` each loaded (2.0 s), trimmed to 1.0 s, overwritten, and
re-loaded successfully — confirming the extension→codec mapping.

## Revert notes

- Pure additions: revert by `git revert <commit>` or `git checkout a8955bf -- pulseforge/`.
- Backend additions are self-contained (`load_sound_file`, `overwrite_source_file`,
  `get_current_source`, `retarget_slots_for_file`, `SUPPORTED_FILE_EXTS`,
  `AudioClip.source_path`); removing them restores the pre-feature behaviour
  with no callers left dangling (the new Qt slots are the only callers).
- `tests/` is new; delete the file to drop the tests.
- No config-schema migration: `soundboard.json` keeps the same fields.
