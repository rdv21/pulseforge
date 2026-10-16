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
