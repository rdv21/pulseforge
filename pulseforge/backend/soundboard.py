"""Soundboard backend — 3x3 grid with 3 pages, file binding, and channel recording.

Architecture:
  - SoundboardBackend: manages sound assignments (3 pages × 3x3 grid),
    file playback via pw-play, and per-channel ring buffer recording.
  - ChannelRecorder: captures audio from each PipeWire channel sink
    (game, chat, media, aux, mic) using pw-cat --record, keeping
    a 15-second ring buffer. All channels record constantly.
  - AudioClip: captured audio sample with trim region for editing.
  - Publish flow: capture → edit/trim → publish to MP3 → optionally
    assign to a soundboard slot.

All recording is done by monitoring the existing virtual sinks —
no additional PipeWire nodes are created.
"""
import secrets
import shutil
import subprocess
import threading
import time
import wave
import json
import os
import tempfile
import numpy as np
from pathlib import Path

from . import pwcat
from typing import Optional
from dataclasses import dataclass, field

SAMPLE_RATE = 48000
CHANNELS = 2
BUFFER_SECONDS = 15
BUFFER_SAMPLES = SAMPLE_RATE * CHANNELS * BUFFER_SECONDS  # 1,440,000 samples

# Channel sinks we can record from (excluding stream/gaming which are mixes)
RECORDABLE_CHANNELS = ["game", "chat", "media", "aux", "mic"]

# Where published clips are saved
PUBLISH_DIR = Path.home() / "Music" / "Soundboard REC"

# ─── Output routing (SPEC §2.16–19 / §3.3) ───
# The user's ears: pulseforge_gaming.monitor is looped to the hardware sink.
MAIN_MIX_SINK = "pulseforge_gaming"
# Permanently looped into MAIN_MIX_SINK at startup (verified live), so sounds
# sent to the aux bus are always audible in main without a second playback.
AUX_BUS = "pulseforge_aux"
STREAM_SINK = "pulseforge_stream"

# Audio extensions accepted by the sound-folder browser (SPEC §2.8).
AUDIO_EXTS = {".wav", ".mp3", ".ogg", ".flac", ".opus"}

# Editor-clip decode limits (PF-hardening-8). load_sound_file() shells out to
# ffmpeg and buffers the ENTIRE decoded stream, so an unbounded/hanging input
# could pin a request thread (ThreadingHTTPServer) or exhaust memory. `-t`
# bounds the decoded duration at the source, before buffering, and the timeout
# bounds a wedged ffmpeg. 10 minutes is far longer than any real soundboard clip.
MAX_CLIP_SECONDS = 600
CLIP_DECODE_TIMEOUT = 120  # seconds
# Hard ceiling on the decoded byte count (float32 stereo @ SAMPLE_RATE). A
# muxer/misbehaving ffmpeg that ignores `-t` still cannot hand us an unbounded
# buffer: anything past this is rejected.
MAX_CLIP_BYTES = MAX_CLIP_SECONDS * SAMPLE_RATE * CHANNELS * 4

# Our own scratch exports; never list them as user sounds.
SCRATCH_FILES = {"_preview.wav", "_publish.wav"}


class TabLimitReached(Exception):
    """Raised by ``SoundboardBackend.add_tab`` once ``MAX_TABS`` is reached.

    The UI caps its page count at 16 as an early hint, but the tab model lives
    in the backend, so the cap is enforced there too (PF-hardening-6,
    PF-bug-15): a non-UI caller (or a replayed HTTP request) can no longer grow
    the board — and the on-disk ``soundboard.json`` — without limit.
    """

    def __init__(self, max_tabs: int):
        super().__init__("tab limit reached (%d)" % max_tabs)
        self.max_tabs = int(max_tabs)


# ─── Session store (SPEC §2.13–2.15 / §3.3) ───
# The last SESSION_KEEP clips/sessions are held newest-first OUTSIDE the sound
# folder, in a private data dir, so a privacy erase (§2.14) cannot miss a copy.
#   ~/.local/share/pulseforge/clips/<id>/manifest.json
#   ~/.local/share/pulseforge/clips/<id>/<channel>.wav   (PF multichannel only)
SESSION_KEEP = 10

# Fallback channel -> (monitor_source, channels) map used when the recorder
# source map was never registered (e.g. recording was disabled at boot, so
# start_all_recording() returned before storing it). Mirrors main.py's startup
# map exactly, so a capture-wing chip can still start a recorder on demand
# instead of failing with 'no source known for channel' (R8).
_DEFAULT_CHANNEL_MONITORS = {
    "game":  ("pulseforge_game.monitor", 2),
    "chat":  ("pulseforge_chat.monitor", 2),
    "media": ("pulseforge_media.monitor", 2),
    "aux":   ("pulseforge_aux.monitor", 2),
    "mic":   ("pulseforge.mic.processed", 1),
}


@dataclass
class SoundSlot:
    """A single soundboard slot (one cell in the 3x3 grid)."""
    file_path: str = ""
    name: str = ""
    volume: float = 1.0
    # Playback process handles (multiple for dual-output to main+stream)
    _procs: list = field(default_factory=list, repr=False)

    @property
    def is_assigned(self) -> bool:
        return bool(self.file_path)


@dataclass
class MultiChannelClip:
    """A synchronised snapshot of every recording channel at one instant.

    Produced by SoundboardBackend.capture_all(). Unlike AudioClip (one
    channel, becomes the editor clip), this holds one buffer per channel so a
    subset can later be summed into a single output file by publish_mix().

    `buffers` maps channel name -> float32 array of shape (N, ch). Every buffer
    is aligned to the same frame count, so frame i of each track is the same
    wall-clock moment; `start_time` is the timestamp of frame 0.
    """
    buffers: dict = field(default_factory=dict)  # channel -> (N, ch) float32
    start_time: float = 0.0
    duration: float = 0.0
    sample_rate: int = SAMPLE_RATE
    # Edit region (seconds) — shared across all channels so the mix stays in sync
    trim_start: float = 0.0
    trim_end: float = 0.0
    # Editor gain for the mix: 0.0–2.0, 1.0 = unity
    gain: float = 1.0
    # Per-channel mix controls (SPEC §2.6). A missing key means the neutral
    # default, so an untouched snapshot mixes exactly as it always did.
    levels: dict = field(default_factory=dict)          # channel -> 0.0–2.0
    excluded: dict = field(default_factory=dict)        # channel -> bool
    soloed: dict = field(default_factory=dict)          # channel -> bool (§9)
    channel_trims: dict = field(default_factory=dict)   # channel -> (start, end) s

    def channel_list(self) -> list:
        """Channel names held by this snapshot, in insertion order."""
        return list(self.buffers.keys())

    @property
    def frame_count(self) -> int:
        """Number of aligned frames (0 when empty)."""
        return min((len(b) for b in self.buffers.values()), default=0)

    @property
    def trimmed_frames(self) -> tuple:
        """(start, end) sample indices of the trim region, clamped to the data."""
        n = self.frame_count
        s = max(0, min(int(self.trim_start * self.sample_rate), n))
        e = max(s, min(int(self.trim_end * self.sample_rate), n))
        return s, e

    @property
    def trimmed_duration(self) -> float:
        s, e = self.trimmed_frames
        return (e - s) / float(self.sample_rate)

    # ─── Per-channel mix controls (SPEC §2.6 / §9) ───

    def level_of(self, channel: str) -> float:
        """Channel level (0.0–2.0); 1.0 = unity when unset."""
        try:
            return max(0.0, min(2.0, float(self.levels.get(channel, 1.0))))
        except (TypeError, ValueError):
            return 1.0

    def set_level(self, channel: str, level: float):
        """Set one channel's level (clamped 0.0–2.0)."""
        self.levels[str(channel)] = max(0.0, min(2.0, float(level)))

    def is_excluded(self, channel: str) -> bool:
        """True when the channel is excluded from the mix."""
        return bool(self.excluded.get(channel, False))

    def set_excluded(self, channel: str, excluded: bool):
        """Include/exclude one channel in the mix."""
        self.excluded[str(channel)] = bool(excluded)

    def is_soloed(self, channel: str) -> bool:
        """True when the channel is soloed (any solo hides the rest, SPEC §9)."""
        return bool(self.soloed.get(channel, False))

    def set_soloed(self, channel: str, soloed: bool):
        """Solo/mute one channel for the mix."""
        self.soloed[str(channel)] = bool(soloed)

    def channel_trim(self, channel: str) -> tuple:
        """(start, end) seconds for one channel: its own trim, else the shared one."""
        own = self.channel_trims.get(channel)
        if not own:
            return (self.trim_start, self.trim_end)
        try:
            return (float(own[0]), float(own[1]))
        except (TypeError, ValueError, IndexError):
            return (self.trim_start, self.trim_end)

    def set_channel_trim(self, channel: str, start: float, end: float):
        """Set a per-channel trim (seconds, clamped to the snapshot)."""
        s = max(0.0, min(float(start), self.duration))
        e = max(s, min(float(end), self.duration))
        self.channel_trims[str(channel)] = (s, e)

    def active_channels(self) -> list:
        """Channel names that belong in the mix (any solo wins over exclude)."""
        names = self.channel_list()
        solos = [c for c in names if self.is_soloed(c)]
        if solos:
            return solos
        return [c for c in names if not self.is_excluded(c)]

    def is_edited(self) -> bool:
        """True when the snapshot is edited beyond a whole-length unity mix."""
        if abs(float(self.gain) - 1.0) > 1e-9:
            return True
        if abs(float(self.trim_start)) > 1e-9:
            return True
        if abs(float(self.trim_end) - float(self.duration)) > 1e-6:
            return True
        if any(abs(self.level_of(c) - 1.0) > 1e-9 for c in self.channel_list()):
            return True
        if any(self.is_excluded(c) or self.is_soloed(c) for c in self.channel_list()):
            return True
        return bool(self.channel_trims)


@dataclass
class AudioClip:
    """A captured audio clip from a channel recording."""
    channel: str
    samples: np.ndarray  # float32, shape (N, 2) for stereo
    sample_rate: int = SAMPLE_RATE
    start_time: float = 0.0  # timestamp when clip was captured
    duration: float = 0.0
    # Edit region (in seconds)
    trim_start: float = 0.0
    trim_end: float = 0.0
    # Editor gain (clip level): 0.0–2.0, 1.0 = unity. Applies to preview and
    # is baked into the published MP3. Defaults to 100% for every new capture.
    gain: float = 1.0
    # File this clip was loaded from (empty for a fresh channel capture).
    source_path: str = ""

    @property
    def trimmed_samples(self) -> np.ndarray:
        """Return samples within the trim region."""
        s = int(self.trim_start * self.sample_rate)
        e = int(self.trim_end * self.sample_rate)
        s = max(0, min(s, len(self.samples)))
        e = max(s, min(e, len(self.samples)))
        return self.samples[s:e]

    @property
    def gained_samples(self) -> np.ndarray:
        """Trimmed samples scaled by the editor gain (NOT clipped).

        Left raw (may exceed ±1.0) so peak/clip reporting is accurate; the
        export path clips to [-1, 1] before int16 conversion.
        """
        return self.trimmed_samples * self.gain

    def peak(self) -> float:
        """Max absolute value of the gained trimmed region."""
        gained = self.gained_samples
        if gained.size == 0:
            return 0.0
        return float(np.max(np.abs(gained)))

    def is_clipping(self) -> bool:
        """True when any gained trimmed sample exceeds full scale (±1.0)."""
        return self.peak() > 1.0

    @property
    def trimmed_duration(self) -> float:
        return self.trim_end - self.trim_start


class ClipSessionStore:
    """Directory-of-bundles store for the last MAX_SESSIONS clip sessions.

    SPEC §2.13–2.15 / §3.3. One directory per session under a private data dir
    (default ``~/.local/share/pulseforge/clips/`` — deliberately OUTSIDE the
    sound folder so a privacy erase cannot miss a copy), holding a
    ``manifest.json`` plus, for PF multichannel entries, one 16-bit PCM WAV stem
    per captured channel::

        <root>/<id>/manifest.json
        <root>/<id>/game.wav  chat.wav  media.wav  aux.wav  mic.wav

    User single-channel entries reference the user's OWN file by path and keep
    only the manifest (the sidecar that carries trim/gain/edits) — the audio
    file is NEVER copied, rewritten or deleted by this store.

    Ordering / retention: every entry carries a monotonic ``seq`` (persisted in
    ``<root>/state.json``) so "newest first" is deterministic even for entries
    saved inside the same millisecond. Saving an 11th entry erases the OLDEST
    entry's whole directory from disk (privacy, §2.14).

    Bundle writes are crash-safe (§9): files are written into a hidden temp
    directory which is then renamed into place in a single step, so a crash can
    never leave a half-written session visible. Stems store the FULL untrimmed
    capture, which is what keeps trim/exclude/gain re-editable on recall.
    """

    MAX_SESSIONS = SESSION_KEEP
    PF_MULTICHANNEL = "pf_multichannel"
    USER_SINGLE = "user_single"
    _ID_CHARS = set("0123456789abcdefghijklmnopqrstuvwxyz"
                    "ABCDEFGHIJKLMNOPQRSTUVWXYZ-_")

    def __init__(self, root=None, max_sessions: int = MAX_SESSIONS):
        self.max_sessions = max(1, int(max_sessions))
        self.root = Path(root).expanduser() if root else self.default_root()
        self._lock = threading.Lock()
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            os.chmod(self.root, 0o700)  # private (privacy, §2.14)
        except Exception as e:
            print(f"  Soundboard: session store — cannot create {self.root}: {e}")

    @staticmethod
    def default_root() -> Path:
        """The private clips dir: ``$PULSEFORGE_CLIPS_DIR`` → ``$XDG_DATA_HOME``.

        Production default is ``~/.local/share/pulseforge/clips/`` (SPEC §2.15).
        The env override exists so a test or a non-standard deploy can redirect
        the store without touching the sound folder.
        """
        override = os.environ.get("PULSEFORGE_CLIPS_DIR", "").strip()
        if override:
            return Path(override).expanduser()
        base = os.environ.get("XDG_DATA_HOME", "").strip()
        base_path = Path(base).expanduser() if base else (Path.home() / ".local" / "share")
        return base_path / "pulseforge" / "clips"

    # ─── ids / ordering ───

    @property
    def _state_file(self) -> Path:
        return self.root / "state.json"

    def _new_id(self) -> str:
        """A stable, sortable, path-safe id (millisecond stamp + random tail)."""
        return f"{int(time.time() * 1000):013d}-{secrets.token_hex(4)}"

    def _next_seq(self) -> int:
        """Monotonic sequence number for deterministic newest-first ordering."""
        with self._lock:
            seq = 0
            try:
                if self._state_file.is_file():
                    seq = int(json.loads(self._state_file.read_text()).get("seq", 0))
            except Exception:
                seq = 0
            seq += 1
            try:
                self._state_file.write_text(json.dumps({"seq": seq}))
            except Exception as e:
                print(f"  Soundboard: session store — seq write failed: {e}")
            return seq

    def _is_valid_id(self, session_id) -> bool:
        """Reject anything that is not a plain id (no path traversal)."""
        s = str(session_id or "")
        return 0 < len(s) <= 64 and all(c in self._ID_CHARS for c in s)

    def _entry_dir(self, session_id) -> Optional[Path]:
        """Directory of one entry, or None for an invalid / escaping id."""
        if not self._is_valid_id(session_id):
            return None
        entry_dir = self.root / str(session_id)
        try:
            if entry_dir.resolve().parent != self.root.resolve():
                return None
        except Exception:
            return None
        return entry_dir

    @staticmethod
    def _read_manifest(entry_dir: Path) -> Optional[dict]:
        """Read one entry's manifest.json (None when missing/corrupt)."""
        try:
            path = entry_dir / "manifest.json"
            if not path.is_file():
                return None
            data = json.loads(path.read_text())
            return data if isinstance(data, dict) else None
        except Exception as e:
            print(f"  Soundboard: session store — bad manifest in {entry_dir.name}: {e}")
            return None

    def _scan(self) -> list:
        """Every entry as [(manifest, dir)] sorted NEWEST first."""
        entries: list = []
        try:
            children = list(self.root.iterdir())
        except Exception as e:
            print(f"  Soundboard: session store — scan failed: {e}")
            return []
        for child in children:
            if not child.is_dir() or child.name.startswith("."):
                continue
            manifest = self._read_manifest(child)
            if manifest is None:
                continue
            entries.append((manifest, child))
        entries.sort(key=lambda item: (
            int(item[0].get("seq", 0) or 0),
            float(item[0].get("created", 0) or 0),
            str(item[0].get("id", "")),
        ), reverse=True)
        return entries

    @staticmethod
    def _safe_stem(channel: str) -> str:
        """Filesystem-safe stem for a channel name."""
        stem = "".join(c for c in str(channel or "") if c.isalnum() or c in "-_")
        return stem or "ch"

    # ─── public reads ───

    def _public_entry(self, manifest: dict, entry_dir: Path) -> dict:
        """Route-shaped view of an entry (SPEC §3.2 /clip/sessions item).

        ``path`` is the user's own file for user_single and null for a PF
        multichannel session (it has no single file until it is exported); the
        additive keys below save the editor a second round-trip.
        """
        kind = str(manifest.get("kind", self.PF_MULTICHANNEL))
        channels = list(manifest.get("channels", []) or [])
        entry = {
            "id": str(manifest.get("id", entry_dir.name)),
            "name": str(manifest.get("name", "")),
            "kind": kind,
            "channels": channels,
            "duration": float(manifest.get("duration", 0.0) or 0.0),
            "created": float(manifest.get("created", 0.0) or 0.0),
            "edited": bool(manifest.get("edited", False)),
            "path": (str(manifest.get("source_path", "")) or None)
                    if kind == self.USER_SINGLE else None,
            # Additive extras (harmless to a caller that ignores them).
            "trim_start": float(manifest.get("trim_start", 0.0) or 0.0),
            "trim_end": float(manifest.get("trim_end", 0.0) or 0.0),
            "gain": float(manifest.get("gain", 1.0) or 1.0),
            "levels": dict(manifest.get("levels", {}) or {}),
            "excluded": dict(manifest.get("excluded", {}) or {}),
            "soloed": dict(manifest.get("soloed", {}) or {}),
            "channel_trims": dict(manifest.get("channel_trims", {}) or {}),
            "dir": str(entry_dir),
        }
        return entry

    def list_sessions(self, limit: int = MAX_SESSIONS) -> list:
        """Newest-first entries for the memory drop-down / last-5 (§2.16/§2.18)."""
        entries = self._scan()
        try:
            n = int(limit)
        except (TypeError, ValueError):
            n = self.max_sessions
        if n <= 0:
            n = self.max_sessions
        return [self._public_entry(m, d) for m, d in entries[:n]]

    def count(self) -> int:
        """Number of entries currently on disk."""
        return len(self._scan())

    def load_session(self, session_id) -> Optional[dict]:
        """Read one entry's manifest plus its resolved paths. No side effects.

        Returns None for an unknown/invalid id. The returned dict carries the
        route-shaped keys, plus ``sample_rate``, ``stems`` (channel -> WAV path,
        PF only) and ``source_path`` (user_single only).
        """
        entry_dir = self._entry_dir(session_id)
        if entry_dir is None or not entry_dir.is_dir():
            return None
        manifest = self._read_manifest(entry_dir)
        if manifest is None:
            return None
        entry = self._public_entry(manifest, entry_dir)
        entry["sample_rate"] = int(manifest.get("sample_rate", SAMPLE_RATE) or SAMPLE_RATE)
        if entry["kind"] == self.PF_MULTICHANNEL:
            entry["stems"] = {
                ch: str(entry_dir / f"{self._safe_stem(ch)}.wav") for ch in entry["channels"]
            }
            entry["source_path"] = ""
        else:
            entry["stems"] = {}
            entry["source_path"] = str(manifest.get("source_path", ""))
        return entry

    # ─── erase ───

    def forget_session(self, session_id) -> bool:
        """Erase one entry (privacy, §2.14). PF stems are deleted with it; a
        user entry only loses its sidecar — the user's own audio is never
        touched. Returns True when something was removed."""
        entry_dir = self._entry_dir(session_id)
        if entry_dir is None or not entry_dir.is_dir():
            return False
        return self._erase_dir(entry_dir, reason="forgotten")

    # ─── rename ───

    def rename_session(self, session_id, name) -> bool:
        """Rewrite one entry's display name in its manifest (SPEC §9).

        Only ``manifest.name`` changes — every other key is carried over
        verbatim, the stems stay where they are, and a user entry's own audio
        file is never touched. The rewrite is crash-safe the way the bundle
        writes are: the new manifest goes to a temp file INSIDE the entry dir
        and is ``os.replace()``d over the old one in a single step, so a crash
        mid-write cannot leave a truncated manifest behind.

        Returns True when the name was applied, False for an unknown/invalid id
        or a blank name (nothing is written in either case).
        """
        new_name = str(name or "").strip()
        if not new_name:
            return False
        entry_dir = self._entry_dir(session_id)
        if entry_dir is None or not entry_dir.is_dir():
            return False
        manifest = self._read_manifest(entry_dir)
        if manifest is None:
            return False

        manifest["name"] = new_name
        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(prefix=".manifest-", suffix=".json",
                                            dir=str(entry_dir))
            with os.fdopen(fd, "w") as handle:
                handle.write(json.dumps(manifest, indent=2))
            os.replace(tmp_path, str(entry_dir / "manifest.json"))
            tmp_path = ""  # consumed by os.replace
        except Exception as e:
            print(f"  Soundboard: session store — rename failed for {entry_dir.name}: {e}")
            return False
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass
        print(f"  Soundboard: session store — renamed '{entry_dir.name}' → '{new_name}'")
        return True

    def _erase_dir(self, entry_dir: Path, reason: str = "") -> bool:
        try:
            shutil.rmtree(entry_dir)
            print(f"  Soundboard: session store — erased '{entry_dir.name}'"
                  + (f" ({reason})" if reason else ""))
            return True
        except Exception as e:
            print(f"  Soundboard: session store — erase failed for {entry_dir.name}: {e}")
            return False

    def _prune(self) -> list:
        """Erase entries past the retention window; returns the erased ids."""
        erased: list = []
        for manifest, entry_dir in self._scan()[self.max_sessions:]:
            if self._erase_dir(entry_dir, reason=f"retention {self.max_sessions}"):
                erased.append(str(manifest.get("id", entry_dir.name)))
        return erased

    # ─── writes ───

    def _commit_bundle(self, tmp: Path, target: Path):
        """Atomically move a finished temp bundle into place (§9 crash-safety)."""
        if target.exists():
            old = self.root / f".old-{target.name}-{secrets.token_hex(2)}"
            os.rename(target, old)
            try:
                os.rename(tmp, target)
            except Exception:
                os.rename(old, target)  # roll back, never lose the old bundle
                raise
            shutil.rmtree(old, ignore_errors=True)
        else:
            os.rename(tmp, target)

    @staticmethod
    def _write_stem(path: Path, samples, sample_rate: int) -> bool:
        """Write one channel's float32 buffer as a 16-bit PCM WAV stem."""
        try:
            frames = np.asarray(samples)
            if frames.ndim == 1:
                frames = frames.reshape(-1, 1)
            if frames.shape[1] not in (1, 2):
                frames = frames[:, :2]
            int_samples = (frames.astype(np.float32) * 32767).clip(-32768, 32767).astype(np.int16)
            with wave.open(str(path), "w") as wf:
                wf.setnchannels(frames.shape[1])
                wf.setsampwidth(2)
                wf.setframerate(int(sample_rate))
                wf.writeframes(int_samples.tobytes())
            return True
        except Exception as e:
            print(f"  Soundboard: session store — stem write failed: {e}")
            return False

    def load_stems(self, entry: dict) -> Optional[dict]:
        """Read a PF entry's stems back as {channel: float32 (N, ch)}.

        Returns None when nothing could be read.
        """
        entry_dir = self._entry_dir(entry.get("id", ""))
        if entry_dir is None:
            return None
        out: dict = {}
        for channel, rel in (entry.get("stems") or {}).items():
            path = entry_dir / Path(str(rel)).name
            try:
                with wave.open(str(path), "r") as wf:
                    nch = wf.getnchannels()
                    data = wf.readframes(wf.getnframes())
                arr = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                usable = (len(arr) // nch) * nch
                if usable == 0:
                    continue
                out[channel] = arr[:usable].reshape(-1, nch)
            except Exception as e:
                print(f"  Soundboard: session store — stem read failed ({channel}): {e}")
        return out or None

    @staticmethod
    def _manifest_edited(manifest: dict) -> bool:
        """True when a manifest carries edits beyond a whole-length unity clip."""
        duration = float(manifest.get("duration", 0.0) or 0.0)
        if abs(float(manifest.get("gain", 1.0) or 1.0) - 1.0) > 1e-9:
            return True
        if abs(float(manifest.get("trim_start", 0.0) or 0.0)) > 1e-9:
            return True
        if duration > 0.0 and abs(float(manifest.get("trim_end", 0.0) or 0.0) - duration) > 1e-6:
            return True
        if any(abs(float(v) - 1.0) > 1e-9 for v in (manifest.get("levels") or {}).values()):
            return True
        if any(bool(v) for v in (manifest.get("excluded") or {}).values()):
            return True
        if any(bool(v) for v in (manifest.get("soloed") or {}).values()):
            return True
        return bool(manifest.get("channel_trims"))

    def save_pf_multichannel(self, clip: "MultiChannelClip", name: str = "") -> Optional[dict]:
        """Write a capture as a PF multichannel session (§2.13–2.15).

        Stores the FULL untrimmed stems (so trim/exclude/gain stay re-editable)
        as 16-bit PCM WAV — one per channel — plus manifest.json carrying the
        edit state. The live clip object is the single source of truth for the
        edit state. Returns the new entry's public dict (with its ``id``), or
        None when there is nothing to store.
        """
        if clip is None or not getattr(clip, "buffers", None):
            return None
        channels = clip.channel_list()
        if not channels:
            return None

        session_id = self._new_id()
        target = self.root / session_id
        tmp = self.root / f".tmp-{session_id}"
        try:
            tmp.mkdir(parents=True, exist_ok=False)
            for channel in channels:
                self._write_stem(tmp / f"{self._safe_stem(channel)}.wav",
                                 clip.buffers[channel], clip.sample_rate)
            manifest = {
                "id": session_id,
                "kind": self.PF_MULTICHANNEL,
                "seq": self._next_seq(),
                "name": (name or "").strip() or f"Capture {time.strftime('%H:%M:%S')}",
                "created": time.time(),
                "duration": float(clip.duration),
                "sample_rate": int(clip.sample_rate),
                "channels": channels,
                "trim_start": float(clip.trim_start),
                "trim_end": float(clip.trim_end),
                "gain": float(clip.gain),
                "levels": {c: clip.level_of(c) for c in channels},
                "excluded": {c: clip.is_excluded(c) for c in channels},
                "soloed": {c: clip.is_soloed(c) for c in channels},
                "channel_trims": {
                    c: [clip.channel_trims[c][0], clip.channel_trims[c][1]]
                    for c in channels if c in clip.channel_trims
                },
                "stems": {c: f"{self._safe_stem(c)}.wav" for c in channels},
            }
            manifest["edited"] = self._manifest_edited(manifest)
            (tmp / "manifest.json").write_text(json.dumps(manifest, indent=2))
            self._commit_bundle(tmp, target)
        except Exception as e:
            print(f"  Soundboard: session store — save failed: {e}")
            shutil.rmtree(tmp, ignore_errors=True)
            return None

        self._prune()
        print(f"  Soundboard: session store — saved '{session_id}' "
              f"({len(channels)} ch, {clip.duration:.1f}s)")
        return self._public_entry(manifest, target)

    def update_pf_multichannel_state(self, session_id, clip: "MultiChannelClip") -> Optional[dict]:
        """Persist the live edit state onto an EXISTING PF session (R3).

        Rewrites only the manifest's edit-state keys (trim/gain/levels/exclude/
        solo/channel_trims/edited) from ``clip`` — the stems stay exactly where
        they are and ``seq``/``created``/``name`` are preserved, so saving does
        not re-order the memory list or evict another entry. The rewrite is
        crash-safe (temp file inside the entry dir, os.replace). Returns the
        public entry, or None for an unknown/non-PF id or an empty clip.
        """
        if clip is None or not getattr(clip, "buffers", None):
            return None
        entry_dir = self._entry_dir(session_id)
        if entry_dir is None or not entry_dir.is_dir():
            return None
        manifest = self._read_manifest(entry_dir)
        if manifest is None or manifest.get("kind") != self.PF_MULTICHANNEL:
            return None
        channels = list(manifest.get("channels", []) or [])
        if not channels:
            return None
        manifest["trim_start"] = float(clip.trim_start)
        manifest["trim_end"] = float(clip.trim_end)
        manifest["gain"] = float(clip.gain)
        manifest["levels"] = {c: clip.level_of(c) for c in channels}
        manifest["excluded"] = {c: clip.is_excluded(c) for c in channels}
        manifest["soloed"] = {c: clip.is_soloed(c) for c in channels}
        manifest["channel_trims"] = {
            c: [clip.channel_trims[c][0], clip.channel_trims[c][1]]
            for c in channels if c in clip.channel_trims
        }
        manifest["edited"] = self._manifest_edited(manifest)
        tmp_path = ""
        try:
            fd, tmp_path = tempfile.mkstemp(prefix=".manifest-", suffix=".json",
                                            dir=str(entry_dir))
            with os.fdopen(fd, "w") as handle:
                handle.write(json.dumps(manifest, indent=2))
            os.replace(tmp_path, str(entry_dir / "manifest.json"))
            tmp_path = ""  # consumed by os.replace
        except Exception as e:
            print(f"  Soundboard: session store — state update failed for "
                  f"{entry_dir.name}: {e}")
            return None
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass
        return self._public_entry(manifest, entry_dir)

    def save_user_single(self, source_path: str, name: str = "", *,
                         duration: float = 0.0, trim_start: float = 0.0,
                         trim_end: float = None, gain: float = 1.0) -> Optional[dict]:
        """Register a user's own single-channel file (path ref + sidecar).

        The audio file is NEVER copied, rewritten or deleted — only a small
        manifest (the sidecar carrying trim/gain/edits) is stored. Re-saving the
        same path UPDATES the existing entry (same id) instead of duplicating
        it, which keeps an edit loop from filling the memory list. Returns the
        entry's public dict, or None when the path is not a readable file.
        """
        raw = str(source_path or "").strip()
        if not raw:
            return None
        path = Path(raw).expanduser()
        if not path.is_file():
            print(f"  Soundboard: session store — not a file: {raw}")
            return None
        resolved = str(path)
        duration = float(duration or 0.0)
        end = duration if trim_end is None else float(trim_end)

        existing = None
        for manifest, entry_dir in self._scan():
            if manifest.get("kind") == self.USER_SINGLE \
                    and str(manifest.get("source_path", "")) == resolved:
                existing = (manifest, entry_dir)
                break
        old_id = str(existing[0].get("id", "")) if existing else ""
        session_id = old_id if self._is_valid_id(old_id) else self._new_id()
        target = self.root / session_id
        tmp = self.root / f".tmp-{session_id}"
        try:
            tmp.mkdir(parents=True, exist_ok=False)
            # Re-registering an ALREADY-known file (e.g. a pad ✎ re-open) must
            # NOT bump seq/created: that would jump the entry to the top of the
            # memory list and could evict the oldest real capture just because a
            # file was opened for editing. Preserve the original ordering.
            existing_manifest = existing[0] if existing else None
            manifest = {
                "id": session_id,
                "kind": self.USER_SINGLE,
                "seq": int(existing_manifest.get("seq", 0) or 0) if existing_manifest
                       else self._next_seq(),
                "name": (name or "").strip() or path.stem,
                "created": float(existing_manifest.get("created", 0.0) or 0.0)
                           if existing_manifest else time.time(),
                "duration": duration,
                "sample_rate": SAMPLE_RATE,
                "channels": ["file"],
                "source_path": resolved,
                "trim_start": float(trim_start),
                "trim_end": end,
                "gain": max(0.0, min(2.0, float(gain))),
                "levels": {},
                "excluded": {},
                "soloed": {},
                "channel_trims": {},
                "stems": {},
            }
            manifest["edited"] = self._manifest_edited(manifest)
            (tmp / "manifest.json").write_text(json.dumps(manifest, indent=2))
            self._commit_bundle(tmp, target)
        except Exception as e:
            print(f"  Soundboard: session store — save failed: {e}")
            shutil.rmtree(tmp, ignore_errors=True)
            return None

        self._prune()
        print(f"  Soundboard: session store — {'updated' if existing else 'saved'} "
              f"user clip '{resolved}' as '{session_id}'")
        return self._public_entry(manifest, target)

    def save_session(self, kind: str, clip: "MultiChannelClip" = None,
                     source_path: str = "", name: str = "", **kwargs) -> Optional[dict]:
        """Save one entry by kind — the single entry point the routes call.

        ``kind`` is ``"pf_multichannel"`` (pass ``clip``) or ``"user_single"``
        (pass ``source_path``; extras: duration/trim_start/trim_end/gain).
        Returns the entry's public dict, or None for an unknown kind / bad input.
        """
        if kind == self.PF_MULTICHANNEL:
            return self.save_pf_multichannel(clip, name)
        if kind == self.USER_SINGLE:
            return self.save_user_single(source_path, name, **kwargs)
        print(f"  Soundboard: session store — unknown kind '{kind}'")
        return None


def _ordered_mono(tail: np.ndarray, head: Optional[np.ndarray],
                  channels: int) -> np.ndarray:
    """Oldest-first mono downmix of a (possibly wrapped) ring snapshot.

    ``tail`` is the older physical segment (the oldest sample up to the end of
    the buffer); ``head`` is the newer segment (buffer start up to the write
    cursor), or ``None`` when the snapshot does not wrap. The result is exactly
    ``np.concatenate([tail, head]).reshape(-1, channels).mean(axis=1)`` —
    including when the wrap point falls mid-frame — but the intermediate
    interleaved array is never materialised as Python bytes (PF-perf-4).
    """
    if head is None or len(head) == 0:
        ordered = tail
    else:
        ordered = np.concatenate((tail, head))
    if channels > 1:
        usable = (len(ordered) // channels) * channels
        ordered = ordered[:usable].reshape(-1, channels).mean(axis=1)
    return ordered


def _waveform_buckets(mono: np.ndarray, num_peaks: int) -> list:
    """Peak/RMS per bucket for a mono waveform — vectorised, no Python loop."""
    if len(mono) == 0:
        return []
    chunk = max(1, len(mono) // num_peaks)
    nblocks = len(mono) // chunk
    if nblocks < 1:
        return []
    trimmed = mono[:nblocks * chunk].reshape(nblocks, chunk)
    peaks = np.abs(trimmed).max(axis=1)
    rms = np.sqrt((trimmed.astype(np.float32) ** 2).mean(axis=1))
    return [{"peak": float(p), "rms": float(r)} for p, r in zip(peaks, rms)]


def _terminate_procs(procs) -> None:
    """Terminate then reap a snapshot of child handles.

    PF-hardening-4: callers snapshot the handles they want to stop under
    ``SoundboardBackend._lock``, clear the owning list, release the lock, and
    only THEN call this. ``wait(timeout=1)`` is the blocking part, so it must
    never run while the shared-state lock is held.
    """
    for proc in procs:
        try:
            proc.terminate()
            proc.wait(timeout=1)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


class ChannelRecorder:
    """Records a 15-second ring buffer from a PipeWire channel sink monitor.

    Uses pw-cat --record --target=<source> to capture audio. For sink channels
    (game/chat/media/aux) this is the sink's .monitor source. For mic, it's
    the pulseforge.mic.processed source directly (1 channel mono).
    The ring buffer holds the last BUFFER_SECONDS of audio.
    Always running once started — captures continuously.
    """

    def __init__(self, channel: str, source_name: str, channels: int = CHANNELS):
        self.channel = channel
        self.source_name = source_name  # e.g. "pulseforge_game.monitor" or "pulseforge.mic.processed"
        self.channels = channels  # 2 for stereo monitors, 1 for mono mic
        # Raw interleaved float32 ring buffer. Storing raw bytes instead of a
        # deque of boxed Python floats keeps each recorder at a fixed
        # (SAMPLE_RATE * channels * BUFFER_SECONDS * 4) bytes slice of memory
        # and makes snapshots a cheap memcpy instead of an O(N) object walk.
        self._max_samples = SAMPLE_RATE * channels * BUFFER_SECONDS
        self._buf = bytearray(self._max_samples * 4)
        self._write_pos = 0
        self._filled = 0
        self._proc: Optional[subprocess.Popen] = None
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._lock = threading.Lock()

    def start(self):
        """Start capturing audio from the channel sink."""
        if self._running:
            return
        self._running = True
        with self._lock:
            self._buf = bytearray(self._max_samples * 4)
            self._write_pos = 0
            self._filled = 0
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

    def stop(self):
        """Stop capturing audio."""
        self._running = False
        if self._proc:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=2)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None

    def _capture_loop(self):
        """Capture loop: read raw float32 from pw-cat stdout into ring buffer.

        Uses the VU meter technique: start pw-cat without --target, then
        redirect the source-output to the monitor source using pactl
        move-source-output. This is required because --target doesn't
        work for PulseAudio compat monitor sources.
        """
        target = self.source_name
        # Only append .monitor if target is a sink name (not already a source)
        if not target.endswith(".monitor") and not target.startswith("pulseforge.mic"):
            target = f"{target}.monitor"

        app_tag = f"pulseforge_sb_{self.channel}"
        try:
            # Start pw-cat WITHOUT --target (connects to default source)
            self._proc = subprocess.Popen(
                [
                    "pw-cat", "--record",
                    "--format", "f32",
                    "--rate", str(SAMPLE_RATE),
                    "--channels", str(self.channels),
                    *pwcat.raw_flags(),  # [] on old PipeWire; header stripped below
                    "--latency", "480",
                    "-P", f"application.name={app_tag}",
                    "-P", f"node.name={app_tag}",
                    "-",  # stdout
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )

            # stop() may have raced us during startup (the 0.5s + up to 1.5s
            # redirect window) — it would have seen _proc still None and
            # returned, leaving this process to leak. Bail out here; the
            # finally clause below terminates the process either way.
            if not self._running:
                return

            # Wait for pw-cat to create its source-output, then redirect
            time.sleep(0.5)
            redirected = self._redirect_to_monitor(target, app_tag)
            if not redirected:
                # Retry a few times
                for _ in range(5):
                    time.sleep(0.3)
                    if self._redirect_to_monitor(target, app_tag):
                        redirected = True
                        break
            if not redirected:
                # NEVER keep recording the DEFAULT source (typically the
                # physical mic) into this channel's ring buffer: a failed
                # redirect would silently store default-source audio as e.g.
                # 'game', and capture_all() would persist it as that channel's
                # stem. Fail the recorder instead of recording the wrong source.
                print(f"  ChannelRecorder[{self.channel}]: failed to redirect to "
                      f"{target} — recorder stopped (refusing to capture the "
                      f"default source)")
                return

            # Discard whatever the pre-redirect window captured from the
            # default source (the ~0.5–2s startup audio) so the ring holds only
            # audio routed from THIS channel's monitor, not stray default-source
            # frames that would otherwise be frozen into a stem by capture_all().
            with self._lock:
                self._buf = bytearray(self._max_samples * 4)
                self._write_pos = 0
                self._filled = 0

            chunk_size = 480 * self.channels * 4  # 480 frames * Nch * 4 bytes (float32)
            stripper = pwcat.HeaderStripper()  # drop the WAV header on old PipeWire
            while self._running and self._proc.poll() is None:
                data = self._proc.stdout.read(chunk_size)
                if not data:
                    break
                data = stripper.feed(data)
                if not data:
                    continue
                with self._lock:
                    self._write_bytes(data)
        except Exception as e:
            print(f"  ChannelRecorder[{self.channel}]: capture error: {e}")
        finally:
            self._running = False
            # R6: always reap the pw-cat process. stop() only terminates a
            # process it can already see; a stop() that lands during the
            # startup window (before _proc was set) would otherwise orphan this
            # process, which keeps holding the monitor source. Terminating here
            # is idempotent with the normal stop() path (poll() is not None).
            proc = self._proc
            if proc is not None:
                try:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=2)
                        except Exception:
                            proc.kill()
                except Exception:
                    pass

    def _write_bytes(self, data: bytes):
        """Append raw f32 bytes into the ring buffer (called under self._lock)."""
        n = len(data) // 4  # sample frames (drop any partial trailing sample)
        if n == 0:
            return
        data = data[:n * 4]
        mv = memoryview(self._buf)
        pos = self._write_pos  # sample index
        cap = self._max_samples
        if pos + n <= cap:
            mv[pos * 4:(pos + n) * 4] = data
        else:
            first = cap - pos
            mv[pos * 4:] = data[:first * 4]
            mv[0:(n - first) * 4] = data[first * 4:]
        self._write_pos = (pos + n) % cap
        self._filled = min(cap, self._filled + n)

    def _snapshot(self) -> Optional[np.ndarray]:
        """Return the ring buffer contents oldest-first as a float32 array.

        Cheap: copies raw bytes out under the lock, then views them as f32
        (zero-copy) so callers get a stable snapshot without holding the lock
        across numpy work. Returns None when the recorder has no data yet.
        """
        with self._lock:
            filled = self._filled
            if filled == 0:
                return None
            mv = memoryview(self._buf)
            start = self._write_pos - filled  # sample index; may be negative
            if start >= 0:
                raw = bytes(mv[start * 4:(start + filled) * 4])
            else:
                # Wrapped ring: oldest bytes live at the tail of the buffer.
                raw = bytes(mv[start * 4:]) + bytes(mv[0:self._write_pos * 4])
        return np.frombuffer(raw, dtype=np.float32)

    def _redirect_to_monitor(self, target_source: str, app_tag: str) -> bool:
        """Find our pw-cat source-output by app tag and redirect to target source.

        Must match the EXACT app tag to avoid grabbing another channel's recorder.
        """
        try:
            r = subprocess.run(
                ["pactl", "list", "source-outputs"],
                capture_output=True, text=True, timeout=5
            )
            blocks = r.stdout.split("Source Output #")
            for block in blocks[1:]:
                idx = block.split("\n")[0].strip()
                # Match EXACT tag — use quotes to avoid partial matches
                if f'application.name = "{app_tag}"' in block:
                    r2 = subprocess.run(
                        ["pactl", "move-source-output", idx, target_source],
                        capture_output=True, text=True, timeout=5
                    )
                    if r2.returncode == 0:
                        print(f"  ChannelRecorder[{self.channel}]: redirected to {target_source}")
                        return True
                    else:
                        print(f"  ChannelRecorder[{self.channel}]: move failed: {r2.stderr.strip()}")
                        return False
            return False
        except Exception as e:
            print(f"  ChannelRecorder[{self.channel}]: redirect error: {e}")
            return False

    def get_clip(self, duration: float = None) -> Optional[AudioClip]:
        """Get an audio clip from the ring buffer.

        Args:
            duration: Length of clip in seconds. None = full buffer (15s).
        """
        samples = self._snapshot()
        if samples is None:
            return None
        ch = self.channels
        usable = (len(samples) // ch) * ch
        samples = samples[:usable].reshape(-1, ch)
        if duration is not None:
            n = int(duration * SAMPLE_RATE)
            samples = samples[-n:]
        clip = AudioClip(
            channel=self.channel,
            samples=samples,
            start_time=time.time() - len(samples) / SAMPLE_RATE,
            duration=len(samples) / SAMPLE_RATE,
        )
        clip.trim_end = clip.duration
        return clip

    def get_waveform(self, num_peaks: int = 200) -> list:
        """Return waveform peaks for QML display.

        Returns list of {peak, rms} values, 0.0-1.0 normalized.

        Reduces straight off zero-copy views of the ring buffer while holding
        the lock for the duration of the (small) reduction, instead of copying
        the whole 15 s buffer to Python ``bytes`` first (PF-perf-4). The result
        is numerically identical to snapshot→reshape→mean→bucket.
        """
        with self._lock:
            filled = self._filled
            if filled == 0:
                return []
            ch = self.channels
            cap = self._max_samples
            mv = memoryview(self._buf)
            start = self._write_pos - filled  # sample index; may be negative
            if start >= 0:
                tail = np.frombuffer(
                    mv[start * 4:(start + filled) * 4], dtype=np.float32)
                head = None
            else:
                head = np.frombuffer(mv[0:self._write_pos * 4], dtype=np.float32)
                tail = np.frombuffer(
                    mv[(cap + start) * 4:cap * 4], dtype=np.float32)
            mono = _ordered_mono(tail, head, ch)
            return _waveform_buckets(mono, num_peaks)

    @property
    def is_running(self) -> bool:
        return self._running


class SoundboardBackend:
    """Main soundboard controller — manages slots, playback, and recording.

    Manages:
      - N tabs × 3x3 grid of sound slots (min 3 tabs, dynamic beyond that)
      - Sound file playback via pw-play (dual-output to main mix + stream)
      - Per-channel ring buffer recording (game, chat, media, aux, mic)
        — ALL channels record constantly, always-on
      - Clip capture → trim/edit → publish to MP3 → slot assignment
    """

    def __init__(self, config_dir: Path, session_store: "ClipSessionStore" = None):
        self._config_dir = config_dir / "soundboard"
        self._config_dir.mkdir(parents=True, exist_ok=True)
        self._config_file = self._config_dir / "soundboard.json"

        # PF-hardening-4 — one reentrant lock protecting ALL shared backend
        # state that HTTP handler threads (ThreadingHTTPServer), the ~30 fps VU
        # push thread (playing_state → _reap) and the Qt bridge slots mutate
        # concurrently: `pages`/`tab_names`, `_current_clip`/`_multi_clip`,
        # `_recorders`, the `_preview_procs`/`_clip_procs` child lists, each
        # slot's `_procs` handle list, the persisted config fields and the
        # `_playing_dirty`/`_last_playing_state` cache.
        #
        # SCOPE / ORDERING: this lock absolutely must NOT be held across a
        # blocking subprocess call (pw-play/ffmpeg/pactl wait) — those are
        # snapshotted under the lock, the lock is released, then the blocking
        # work runs. ChannelRecorder._lock and ClipSessionStore._lock are only
        # ever taken *after* this lock (backend → recorder/store); no path takes
        # them in the reverse order, so the ordering cannot deadlock. It is an
        # RLock because guarded public methods legitimately call other guarded
        # helpers (e.g. play_sound → _reap, *_tab → _save_config).
        self._lock = threading.RLock()

        # N tabs × 9 slots (3x3 per tab). Minimum 3 tabs; grown by add_tab().
        self.pages: list[list[SoundSlot]] = [
            [SoundSlot() for _ in range(self.SLOTS_PER_TAB)] for _ in range(self.MIN_TABS)
        ]
        self.tab_names: list[str] = [f"Tab {i + 1}" for i in range(self.MIN_TABS)]
        self.current_page = 0
        self.last_active_tab = 0
        self.delete_confirm_disabled = False

        # Output routing (SPEC §3.3). AUX is a 2-way XOR with Stream; Main mix
        # is an independent add that only bites on the Stream target.
        self.output_target: str = "pulseforge_stream"
        self.main_mix: bool = True

        # Root folder scanned by the sound browser (auto-created on read).
        self.sound_folder: str = str(PUBLISH_DIR)

        # Browser-preview children (separate from slot playback).
        self._preview_procs: list = []

        # Playing-state cache (PF-perf-10). `playing_state(force=False)` reuses
        # the last computed list unless something changed it — set on every
        # play/stop so the aurora updates immediately, while idle sessions skip
        # the 810-slot reap + poll walk every frame. A naturally ended clip is
        # still noticed by the forced ~1 s safety tick in the web push loop.
        self._playing_dirty = True
        self._last_playing_state: Optional[dict] = None

        # Channel recorders — always running
        self._recorders: dict[str, ChannelRecorder] = {}
        # channel -> (source, channels) from the last start_all_recording(), so
        # a capture-wing chip can start one channel on demand (SPEC §2.17).
        self._recorder_sources: dict = {}

        # Current clip being edited
        self._current_clip: Optional[AudioClip] = None

        # Last synchronised multi-channel snapshot (capture_all → publish_mix)
        self._multi_clip: Optional[MultiChannelClip] = None

        # Multi-channel mixer ceiling in dBFS (SPEC §2.26). Default −3 dB, the
        # historical fixed MIX_HEADROOM value, so an untouched mix is bit-identical.
        self.mix_ceiling_db: float = self.MIX_HEADROOM_DB

        # Id of the session entry the loaded mix came from / was captured as
        # ("" when the mix is a fresh capture or was discarded).
        self._loaded_session_id: str = ""

        # Session store (SPEC §2.13–2.15): last 10 clips, newest first, held
        # OUTSIDE the sound folder in a private data dir so a privacy erase is
        # complete. Redirect with $PULSEFORGE_CLIPS_DIR (tests / non-standard deploy).
        self.session_store = session_store or ClipSessionStore()

        # Last published clip (for slot assignment flow)
        self._last_published_path: str = ""
        self._last_published_name: str = ""

        # Last name conflict (so the UI can explain why a save was blocked)
        self._last_publish_conflict: dict = {}

        # Recording enabled (persisted, starts with this state)
        self.recording_enabled: bool = True

        # Master soundboard volume (0.0–1.0), stacks multiplicatively with the
        # per-clip editor gain at playback time. Persisted in soundboard.json.
        self.master_volume: float = 1.0

        # Load config
        self._load_config()

    # ─── Tab model constants ───
    MIN_TABS = 3
    # Backend cap on the number of tabs. The UI draws the same 16-page rail as
    # a hint, but `add_tab` refuses past this so the state (and the persisted
    # config) cannot be inflated by a non-UI/HTTP caller (PF-hardening-6,
    # PF-bug-15). A board loaded from an OLDER config may exceed it; only new
    # tabs are refused — reorder/delete of an oversized board still work.
    MAX_TABS = 16
    SLOTS_PER_TAB = 9
    MAX_TAB_NAME_LEN = 24

    def _load_config(self):
        """Load soundboard config from JSON.

        Backward compatible: an old config with a bare `pages` array (3 pages,
        no `tab_names`) loads as Tab 1 / Tab 2 / Tab 3 with all sounds intact.
        The number of pages is no longer capped at 3.
        """
        if not self._config_file.exists():
            return
        try:
            with open(self._config_file) as f:
                data = json.load(f)
            self.recording_enabled = data.get("recording_enabled", True)
            self.delete_confirm_disabled = bool(data.get("delete_confirm_disabled", False))
            self.master_volume = float(data.get("master_volume", 1.0))
            self.master_volume = max(0.0, min(1.0, self.master_volume))

            # Output model with legacy migration (SPEC §3.3): the shipped
            # default was pulseforge_gaming, i.e. the old dual main+stream
            # route. Mapping it to stream + main_mix=True keeps exactly the
            # behaviour a working config already had. Unknown values fall
            # back to stream so a hand-edited file can never break playback.
            stored_target = str(data.get("output_target", "pulseforge_stream"))
            if stored_target in ("pulseforge_gaming", "pulseforge_game",
                                 "pulseforge_chat", "pulseforge_media"):
                stored_target = "pulseforge_stream"
                stored_main_mix = True
            elif stored_target in (AUX_BUS, STREAM_SINK):
                stored_main_mix = bool(data.get("main_mix", True))
            else:
                stored_target = "pulseforge_stream"
                stored_main_mix = bool(data.get("main_mix", True))
            self.output_target = stored_target
            self.main_mix = bool(stored_main_mix)

            stored_folder = data.get("sound_folder", "")
            if isinstance(stored_folder, str) and stored_folder.strip():
                self.sound_folder = str(Path(stored_folder).expanduser())

            pages: list[list[SoundSlot]] = []
            for page_data in data.get("pages", []):
                slots = [SoundSlot() for _ in range(self.SLOTS_PER_TAB)]
                for slot_idx, slot_data in enumerate(page_data.get("slots", [])):
                    if slot_idx >= self.SLOTS_PER_TAB:
                        break
                    slots[slot_idx].file_path = slot_data.get("file_path", "")
                    slots[slot_idx].name = slot_data.get("name", "")
                    slots[slot_idx].volume = slot_data.get("volume", 1.0)
                pages.append(slots)
            while len(pages) < self.MIN_TABS:
                pages.append([SoundSlot() for _ in range(self.SLOTS_PER_TAB)])
            self.pages = pages

            saved_names = data.get("tab_names", [])
            self.tab_names = []
            for idx in range(len(self.pages)):
                name = ""
                if idx < len(saved_names) and isinstance(saved_names[idx], str):
                    name = saved_names[idx].strip()
                self.tab_names.append(name or f"Tab {idx + 1}")

            try:
                last = int(data.get("last_active_tab", 0))
            except (TypeError, ValueError):
                last = 0
            self.last_active_tab = max(0, min(last, len(self.pages) - 1))
            self.current_page = self.last_active_tab
        except Exception as e:
            print(f"  Soundboard: config load error: {e}")

    def _save_config(self):
        """Save soundboard config to JSON.

        Guarded by self._lock (PF-hardening-4): the snapshot of `pages` /
        `tab_names` / scalars is built and written atomically with respect to
        concurrent tab mutation, so a background add_tab()/move_tab() can never
        mutate the list mid-iteration ("list changed size") or leave a
        half-updated soundboard.json.
        """
        with self._lock:
            data = {
                "recording_enabled": self.recording_enabled,
                "delete_confirm_disabled": self.delete_confirm_disabled,
                "tab_names": list(self.tab_names),
                "last_active_tab": self.last_active_tab,
                "master_volume": self.master_volume,
                "output_target": self.output_target,
                "main_mix": self.main_mix,
                "sound_folder": self.sound_folder,
                "pages": [],
            }
            for page in self.pages:
                page_data = {"slots": []}
                for slot in page:
                    page_data["slots"].append({
                        "file_path": slot.file_path,
                        "name": slot.name,
                        "volume": slot.volume,
                    })
                data["pages"].append(page_data)
            try:
                with open(self._config_file, "w") as f:
                    json.dump(data, f, indent=2)
            except Exception as e:
                print(f"  Soundboard: config save error: {e}")

    # ─── Tab model ───

    def _next_free_tab_name(self) -> str:
        """First unused auto name of the form 'Tab N'."""
        n = 1
        while f"Tab {n}" in self.tab_names:
            n += 1
        return f"Tab {n}"

    def _dedupe_tab_name(self, base: str, exclude_index: int = -1) -> str:
        """Return base, or 'base (2)', 'base (3)', ... if base is already used.

        Trims the base as needed so the de-duplicated result stays within
        MAX_TAB_NAME_LEN characters.
        """
        def taken(candidate: str) -> bool:
            for i, existing in enumerate(self.tab_names):
                if i != exclude_index and existing == candidate:
                    return True
            return False

        if not taken(base):
            return base
        n = 2
        while True:
            suffix = f" ({n})"
            candidate = base[: max(1, self.MAX_TAB_NAME_LEN - len(suffix))] + suffix
            if not taken(candidate):
                return candidate
            n += 1

    def add_tab(self) -> int:
        """Append a new empty tab (auto-named) and return its index.

        Refuses with ``TabLimitReached`` once ``MAX_TABS`` (16) tabs exist
        (PF-hardening-6, PF-bug-15). The UI's own 16-page check stays as an
        early hint; this is the authoritative cap, since the state lives here.
        """
        with self._lock:
            self._reap_locked()
            if len(self.pages) >= self.MAX_TABS:
                raise TabLimitReached(self.MAX_TABS)
            self.pages.append([SoundSlot() for _ in range(self.SLOTS_PER_TAB)])
            self.tab_names.append(self._next_free_tab_name())
            self._save_config()
            return len(self.pages) - 1

    def delete_tab(self, index: int) -> bool:
        """Delete a tab, unbinding its slots.

        Refuses when only MIN_TABS remain, and refuses to delete the active
        (last active) tab. MP3 files on disk are never touched. Any playback
        belonging to the tab is stopped first.

        PF-hardening-4: the list surgery runs under self._lock; the doomed
        child handles are snapshotted + dropped under the lock and only
        terminate()d after it is released, so the blocking wait never runs
        while the shared-state lock is held.
        """
        with self._lock:
            doomed: list = []
            if not (0 <= index < len(self.pages)):
                return False
            if len(self.pages) <= self.MIN_TABS:
                return False
            if index == self.last_active_tab:
                return False
            for slot in self.pages[index]:
                if slot._procs:
                    doomed.extend(slot._procs)
                    slot._procs.clear()
            if doomed:
                self._playing_dirty = True
            del self.pages[index]
            del self.tab_names[index]
            if self.last_active_tab > index:
                self.last_active_tab -= 1
            self.current_page = self.last_active_tab
            self._save_config()
        _terminate_procs(doomed)
        return True

    def rename_tab(self, index: int, name: str) -> str:
        """Rename a tab. Returns the final (de-duplicated) name.

        Empty input falls back to 'Tab <n>'. Names are capped at
        MAX_TAB_NAME_LEN and silently de-duplicated.
        """
        with self._lock:
            if not (0 <= index < len(self.pages)):
                return ""
            clean = (name or "").strip()[: self.MAX_TAB_NAME_LEN]
            if not clean:
                clean = f"Tab {index + 1}"
            final = self._dedupe_tab_name(clean, exclude_index=index)
            self.tab_names[index] = final
            self._save_config()
            return final

    def move_tab(self, from_index: int, to_index: int) -> bool:
        """Reorder a page: move `from_index` to `to_index` (SPEC POPOUT §3.1).

        `self.pages` and `self.tab_names` are INDEX-PARALLEL, so both arrays
        move together — the whole slot-list object travels (insert/pop), which
        is what keeps a page's clips bound to its name. Refuses an out-of-range
        index (returns False, changing nothing); a no-op move (from == to)
        returns True and touches nothing. If the moved page was the active one,
        `last_active_tab` follows it to its new index; an active page sitting
        between from and to shifts by one so the SAME page stays visible.

        Reordering is ALWAYS allowed — MIN_TABS / MAX 16 constrain how many
        pages exist, never their order. Persists with _save_config().
        """
        with self._lock:
            count = len(self.pages)
            if not (0 <= from_index < count) or not (0 <= to_index < count):
                return False
            if from_index == to_index:
                return True

            # Repoint the active marker BEFORE the arrays shift, using the move
            # semantics (not the resulting list) so the same page stays selected.
            active = self.last_active_tab
            if active == from_index:
                active = to_index
            elif from_index < active <= to_index:
                active -= 1
            elif to_index <= active < from_index:
                active += 1

            self.pages.insert(to_index, self.pages.pop(from_index))
            self.tab_names.insert(to_index, self.tab_names.pop(from_index))
            self.last_active_tab = active
            self.current_page = active
            self._save_config()
            return True

    def get_tab_names(self) -> list:
        with self._lock:
            return list(self.tab_names)

    def get_tab_clip_counts(self) -> list:
        """Number of BOUND (set) slots per page, in tab order.

        For a surface that LISTS every page (the pop-out's PAGES rail), so each
        row can show its clip count without loading all 16 pages' slots.
        """
        with self._lock:
            return [sum(1 for slot in page if slot.file_path) for page in self.pages]

    def get_tab_count(self) -> int:
        with self._lock:
            return len(self.pages)

    def set_last_active_tab(self, index: int):
        with self._lock:
            if 0 <= index < len(self.pages):
                self.last_active_tab = index
                self.current_page = index
                self._save_config()

    def get_last_active_tab(self) -> int:
        with self._lock:
            if 0 <= self.last_active_tab < len(self.pages):
                return self.last_active_tab
            return 0

    def tab_has_sounds(self, index: int) -> bool:
        with self._lock:
            if not (0 <= index < len(self.pages)):
                return False
            return any(slot.file_path for slot in self.pages[index])

    def get_delete_confirm_disabled(self) -> bool:
        with self._lock:
            return self.delete_confirm_disabled

    def set_delete_confirm_disabled(self, disabled: bool):
        with self._lock:
            self.delete_confirm_disabled = bool(disabled)
            self._save_config()

    def get_slot(self, page: int, index: int) -> Optional[SoundSlot]:
        with self._lock:
            if 0 <= page < len(self.pages) and 0 <= index < self.SLOTS_PER_TAB:
                return self.pages[page][index]
            return None

    def assign_sound(self, page: int, index: int, file_path: str, name: str = ""):
        """Bind a sound file to a slot."""
        with self._lock:
            slot = self.get_slot(page, index)
            if slot:
                slot.file_path = file_path
                slot.name = name or Path(file_path).stem
                self._save_config()

    def clear_slot(self, page: int, index: int):
        """Remove a sound from a slot."""
        # Stop first (its blocking wait runs outside the shared-state lock),
        # then mutate the slot under the lock.
        self.stop_playback(page, index)
        with self._lock:
            slot = self.get_slot(page, index)
            if slot:
                slot.file_path = ""
                slot.name = ""
                self._save_config()

    # ─── Playback ───

    def _get_playback_targets(self) -> list:
        """Deduped sinks for the current output model (SPEC §2.18).

        Aux is always audible in main through the permanent
        pulseforge_aux.monitor → pulseforge_gaming loopback, so it is never
        also sent to MAIN_MIX_SINK (that would double it).
        """
        if self.output_target == AUX_BUS:
            return [AUX_BUS]
        targets = [STREAM_SINK]
        if self.main_mix:
            targets.append(MAIN_MIX_SINK)
        return targets

    def _reap(self):
        """Reap exited pw-play children so they don't linger as zombies.

        Popen.poll() calls waitpid(WNOHANG), which reaps the child. Without
        this, a sound that finishes on its own leaves a defunct process behind.
        Guarded by self._lock (PF-hardening-4): it walks every slot's `_procs`
        and reassigns the handle lists that play_sound() appends to.
        """
        with self._lock:
            self._reap_locked()

    def _reap_locked(self):
        """Body of _reap(); the caller must already hold self._lock."""
        for page in self.pages:
            for slot in page:
                if slot._procs:
                    slot._procs = [p for p in slot._procs if p.poll() is None]
        clip_procs = getattr(self, "_clip_procs", None)
        if clip_procs:
            for p in clip_procs:
                try:
                    p.poll()  # reap if it already exited
                except Exception:
                    pass
            self._clip_procs = [p for p in clip_procs if p.poll() is None]
        preview_procs = getattr(self, "_preview_procs", None)
        if preview_procs:
            self._preview_procs = [p for p in preview_procs if p.poll() is None]

    def play_sound(self, page: int, index: int):
        """Play the sound assigned to a slot, routed to the output target(s).

        PF-hardening-4: the slot's live handle list is reaped and the new
        pw-play handles appended under self._lock, so a concurrent _reap()
        cannot drop a just-spawned handle (which would orphan it — Stop-all
        could then never silence the slot). Spawning is a plain Popen (no
        wait); the blocking terminate() of the PREVIOUS handles is deferred
        until after the lock is released.
        """
        with self._lock:
            slot = self.get_slot(page, index)
            if not slot or not slot.is_assigned:
                return
            self._reap_locked()
            old = list(slot._procs)
            slot._procs.clear()
            master = max(0.0, min(1.0, self.master_volume))
            for target in self._get_playback_targets():
                try:
                    cmd = ["pw-play", slot.file_path, "--target", target,
                           "--volume", str(master)]
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    slot._procs.append(proc)
                except Exception as e:
                    print(f"  Soundboard: playback error ({target}): {e}")
            self._playing_dirty = True
        _terminate_procs(old)

    def stop_playback(self, page: int, index: int):
        """Stop playback of a slot.

        PF-hardening-4: the handle list is snapshotted and cleared under
        self._lock; the blocking terminate/wait for the snapshot runs after
        the lock is released.
        """
        with self._lock:
            slot = self.get_slot(page, index)
            if not slot or not slot._procs:
                return
            procs = list(slot._procs)
            slot._procs.clear()
            self._playing_dirty = True
        _terminate_procs(procs)

    def is_playing(self, page: int, index: int) -> bool:
        with self._lock:
            self._reap_locked()
            slot = self.get_slot(page, index)
            if slot and slot._procs:
                return any(p.poll() is None for p in slot._procs)
            return False

    def stop_all_sounds(self) -> int:
        """Stop playback of every soundboard slot. Returns the number stopped.

        Used by the /api/soundboard/stop-all route (there is no QML slot for
        this yet). Saves a running process walk by only touching slots that
        actually hold a live handle. PF-hardening-4: handles are collected and
        cleared under self._lock, then terminate()d after it is released.
        """
        with self._lock:
            doomed: list = []
            stopped = 0
            for page in self.pages:
                for slot in page:
                    if slot._procs:
                        doomed.extend(slot._procs)
                        slot._procs.clear()
                        stopped += 1
            if doomed:
                self._playing_dirty = True
        _terminate_procs(doomed)
        # A preview is a sound too: Stop all must silence it as well so the
        # pushed playing state goes empty immediately (stop_preview takes the
        # lock itself).
        self.stop_preview()
        self._reap()
        print(f"  Soundboard: stop-all — stopped {stopped} slot(s)")
        return stopped

    # ─── Always-On Channel Recording ───

    def start_all_recording(self, channel_monitor_map: dict):
        """Start recording all channels at once (if recording is enabled).

        Staggers start by 1s per channel to avoid move-source-output races.
        """
        if not self.recording_enabled:
            print(f"  Soundboard: recording disabled, skipping")
            return
        # Remember the source map so a capture-wing chip can start a single
        # channel later without a second source registry (SPEC §2.17).
        with self._lock:
            self._recorder_sources = dict(channel_monitor_map)
        import threading
        def _start_channel(ch, source_name, channels, delay):
            time.sleep(delay)  # stagger outside the lock
            # PF-hardening-4: the check-then-start window is closed by holding
            # the lock across the create + start + register sequence.
            # ChannelRecorder.start() only flips _running and spawns its capture
            # THREAD (the pw-cat Popen happens inside that thread), so it is
            # non-blocking and safe to run under the lock.
            with self._lock:
                existing = self._recorders.get(ch)
                if existing is not None and existing.is_running:
                    return
                recorder = ChannelRecorder(ch, source_name, channels)
                recorder.start()
                self._recorders[ch] = recorder
            print(f"  Soundboard: always-on recording started for '{ch}' ({channels}ch)")

        delay = 0.0
        for channel, (source_name, channels) in channel_monitor_map.items():
            threading.Thread(
                target=_start_channel, args=(channel, source_name, channels, delay),
                daemon=True
            ).start()
            delay += 1.0  # 1s stagger between channels

    def stop_all_recording(self):
        """Stop all channel recordings.

        PF-hardening-4: the recorder map is drained under self._lock, then the
        (blocking) recorder.stop() calls run after the lock is released.
        """
        with self._lock:
            recorders = list(self._recorders.values())
            self._recorders.clear()
        for recorder in recorders:
            recorder.stop()
            print(f"  Soundboard: recording stopped for '{recorder.channel}'")

    def start_channel_recording(self, channel: str) -> bool:
        """Start recording ONE channel (capture-wing chip on, SPEC §2.17).

        The capture-wing chips control which channels are being captured. The
        recorder is created from the already-registered source map so the chip
        path and the startup path build identical recorders. Returns True when
        the channel is recording afterwards (already-recording counts as True).
        """
        # PF-hardening-4: hold the lock across the whole check-create-start-
        # register sequence so two concurrent starts cannot both pass the
        # emptiness check and orphan one recorder. start() is non-blocking (it
        # only flips _running and spawns the capture thread).
        with self._lock:
            existing = self._recorders.get(channel)
            if existing is not None and existing.is_running:
                return True
            mapping = dict(getattr(self, "_recorder_sources", None) or {})
            if channel not in mapping:
                # Fall back to the built-in registry so a chip can start a
                # recorder even when recording was disabled at boot (the source
                # map was never stored). Rejects an unknown channel (R8).
                fallback = _DEFAULT_CHANNEL_MONITORS.get(channel)
                if fallback is None:
                    print(f"  Soundboard: no source known for channel '{channel}'")
                    return False
                mapping[channel] = fallback
                # Remember it so a subsequent startup-map-less call is cheap.
                self._recorder_sources = dict(
                    getattr(self, "_recorder_sources", None) or {})
                self._recorder_sources[channel] = fallback
            source_name, channels = mapping[channel]
            recorder = ChannelRecorder(channel, source_name, channels)
            recorder.start()
            self._recorders[channel] = recorder
        print(f"  Soundboard: recording started for '{channel}' ({channels}ch)")
        return recorder.is_running

    def stop_channel_recording(self, channel: str) -> bool:
        """Stop recording ONE channel (capture-wing chip off, SPEC §2.17)."""
        with self._lock:
            recorder = self._recorders.pop(channel, None)
        if recorder is None:
            return False
        recorder.stop()
        print(f"  Soundboard: recording stopped for '{channel}'")
        return True

    def get_recording_channels(self) -> list:
        """Return list of currently recording channel names."""
        with self._lock:
            return [ch for ch, r in self._recorders.items() if r.is_running]

    def is_channel_recording(self, channel: str) -> bool:
        with self._lock:
            rec = self._recorders.get(channel)
            return rec is not None and rec.is_running

    def get_waveform(self, channel: str, num_peaks: int = 200) -> list:
        """Get waveform peaks for a channel's current buffer."""
        with self._lock:
            recorder = self._recorders.get(channel)
        if not recorder:
            return []
        return recorder.get_waveform(num_peaks)

    # ─── Clip Capture & Editing ───

    def capture_clip(self, channel: str, duration: float = None) -> Optional[AudioClip]:
        """Capture a clip from the ring buffer for editing.

        Takes a snapshot of the last 15 seconds (or specified duration).
        """
        with self._lock:
            recorder = self._recorders.get(channel)
        if not recorder:
            print(f"  Soundboard: no recorder for channel '{channel}'")
            return None
        clip = recorder.get_clip(duration)
        with self._lock:
            self._current_clip = clip
        if clip:
            print(f"  Soundboard: captured {clip.duration:.1f}s clip from {channel}")
        return clip

    def get_current_clip(self) -> Optional[AudioClip]:
        """Return the currently captured clip for editing."""
        with self._lock:
            return self._current_clip

    # ─── Multi-Channel Mix Capture (WP-J) ───

    # Headroom applied to the summed mix before the ±1.0 safety clamp (−3 dB).
    # All recorders share the same rate (48 kHz) and channel layout, so the mix
    # is a plain sample-wise sum. Uncorrelated channels sum well below 0 dBFS;
    # two perfectly correlated channels hit it exactly, and a fixed −3 dB keeps
    # that worst case in range. The final clamp is a safety net for pathological
    # sums, not the primary level control.
    #
    # SPEC §2.26 gives this same −3 dB a real, adjustable meaning as the mix
    # CEILING (the editor's Limiter slider). The Limiter control posts
    # ``ceiling`` to mix/trim, so it must no longer wipe the trim window
    # (defect 26) and the meter now reports both the pre-ceiling mix peak (the
    # level normalize_mix targets) and the ceilinged output peak (what the
    # exported file will actually carry).
    MIX_HEADROOM = 0.7071067811865476
    MIX_HEADROOM_DB = -3.0

    def capture_all(self) -> Optional[MultiChannelClip]:
        """Freeze a synchronised snapshot of ALL recording channels at one instant.

        Snapshots every live ChannelRecorder ring buffer, then aligns them to
        their common (shortest) length so the tracks stay sample-accurate with
        each other. The result is kept as self._multi_clip for
        get_multi_clip_info() / set_multi_clip_trim() / publish_mix().

        capture_clip() is untouched: this is the multi-channel sibling and does
        not become the single-clip editor state.
        """
        with self._lock:
            self._reap_locked()
            recorders = list(self._recorders.items())
        buffers: dict = {}
        for channel, recorder in recorders:
            if not recorder.is_running:
                continue
            samples = recorder._snapshot()
            if samples is None:
                continue
            ch = recorder.channels
            usable = (len(samples) // ch) * ch
            if usable == 0:
                continue
            buffers[channel] = samples[:usable].reshape(-1, ch)

        if not buffers:
            print("  Soundboard: capture_all — no live channel buffers")
            return None

        # Align to the shortest snapshot (keep the most recent frames).
        frames = min(len(b) for b in buffers.values())
        for channel in list(buffers.keys()):
            buffers[channel] = buffers[channel][-frames:]

        clip = MultiChannelClip(
            buffers=buffers,
            start_time=time.time() - frames / SAMPLE_RATE,
            duration=frames / SAMPLE_RATE,
            sample_rate=SAMPLE_RATE,
        )
        clip.trim_start = 0.0
        clip.trim_end = clip.duration
        with self._lock:
            self._multi_clip = clip
            # A fresh capture IS the editor subject now; retire any single clip
            # so clip/info and edit/state (kind=clip) cannot keep answering
            # with a stale clip the surface is no longer showing (§2.27).
            self._current_clip = None
        print(f"  Soundboard: captured multi-channel snapshot "
              f"({len(buffers)} channels, {clip.duration:.1f}s)")
        # Remember the capture (SPEC §2.13–2.15). Written whole, once, on
        # capture — never incrementally (no streaming recorder, §2.4).
        self._remember_capture(clip)
        return clip

    def get_multi_clip(self) -> Optional[MultiChannelClip]:
        """Return the last capture_all() snapshot (None if there is none)."""
        with self._lock:
            return self._multi_clip

    def clear_multi_clip(self):
        """Discard the current multi-channel snapshot (SPEC §2.27).

        Stops the mix preview too so "Discard" cannot leave audio playing, and
        drops the loaded-session id (the on-disk bundle is the store's job, not
        this method's)."""
        self.stop_clip_preview()
        with self._lock:
            self._multi_clip = None
            self._loaded_session_id = ""

    def set_multi_clip_trim(self, trim_start: float, trim_end: float):
        """Set the shared trim region on the multi-channel snapshot (seconds)."""
        with self._lock:
            clip = self._multi_clip
            if not clip:
                return
            clip.trim_start = max(0.0, min(float(trim_start), clip.duration))
            clip.trim_end = max(clip.trim_start, min(float(trim_end), clip.duration))

    def set_multi_clip_gain(self, gain: float):
        """Set the editor gain on the multi-channel snapshot (clamped 0.0–2.0)."""
        with self._lock:
            clip = self._multi_clip
            if not clip:
                return
            clip.gain = max(0.0, min(2.0, float(gain)))

    def set_multi_clip_channel_level(self, channel: str, level: float):
        """Set one channel's mix level (0.0–2.0) on the multi-channel snapshot.

        Unknown channels are ignored so a stale wire key cannot invent a stem.
        """
        with self._lock:
            clip = self._multi_clip
            if not clip or channel not in clip.buffers:
                return
            clip.set_level(channel, level)

    def set_multi_clip_channel_excluded(self, channel: str, excluded: bool):
        """Include/exclude one channel of the mix (SPEC §2.6)."""
        with self._lock:
            clip = self._multi_clip
            if not clip or channel not in clip.buffers:
                return
            clip.set_excluded(channel, excluded)

    def set_multi_clip_channel_soloed(self, channel: str, soloed: bool):
        """Solo one channel of the mix — any solo hides the rest (SPEC §9)."""
        with self._lock:
            clip = self._multi_clip
            if not clip or channel not in clip.buffers:
                return
            clip.set_soloed(channel, soloed)

    def set_multi_clip_channel_trim(self, channel: str, start: float, end: float):
        """Set a per-channel trim on the mix (SPEC §3.2 `clip/trim?channel=`)."""
        with self._lock:
            clip = self._multi_clip
            if not clip or channel not in clip.buffers:
                return
            clip.set_channel_trim(channel, start, end)

    def normalize_mix(self) -> float:
        """Set the MIX gain so the trimmed mix peak lands at −1 dBFS.

        Mirrors normalize_clip() for the MultiChannelClip (SPEC §3.3): measures
        the trimmed peak with the mix AT UNITY GAIN, then sets
        ``gain = 10**(-1/20) / peak`` clamped to 0.0–2.0 and returns the applied
        gain. Works in both directions (boosts quiet mixes, quietens hot ones).
        No-op returning the current gain when there is no snapshot or the
        trimmed peak is 0.

        PF-hardening-4: guarded by self._lock like its single-clip sibling
        normalize_clip() — it reads `_multi_clip` and writes `clip.gain`, so a
        concurrent capture_all()/recall/clear_multi_clip() could otherwise swap
        the snapshot and the gain would land on an orphaned clip (lost update).
        """
        with self._lock:
            clip = self._multi_clip
            if not clip:
                return 1.0
            # Peak measured at unity gain and BEFORE the ceiling safety margin,
            # exactly like normalize_clip() measures its trimmed samples raw.
            base_peak = self._mix_peak(clip, 1.0, with_ceiling=False)
            if base_peak <= 0.0:
                return float(clip.gain)
            target = 10.0 ** (-1.0 / 20.0)  # −1 dBFS ≈ 0.8913
            gain = target / base_peak
            clip.gain = max(0.0, min(2.0, gain))
            return clip.gain

    def _cdbfs_factor(self) -> float:
        """Amplitude factor of the optional mix ceiling (−3 dB default, §2.26).

        ``self.mix_ceiling_db`` is the SAME level publish_mix() folds into the
        mix as a limiter/ceiling: the meter ``get_waveform`` reports and the
        ``./ceiling`` preview endpoint both agree with the exported file, so the
        gain slider can be reasoned about against what will actually be written.
        """
        try:
            db = float(getattr(self, "mix_ceiling_db", -3.0))
        except (TypeError, ValueError):
            db = -3.0
        return float(10.0 ** (db / 20.0))

    def _mix_sum(self, clip: "MultiChannelClip", names: list, gain: float,
                 with_ceiling: bool = True, full_span: bool = False) -> Optional[np.ndarray]:
        """Unclamped sample-wise sum of the selected channels' trim windows.

        One place owns the "what is the mix" arithmetic so the rendered mix
        (mix_channels), the meter (get_multi_clip_state) and normalize_mix()
        can never disagree: per-channel trim window, per-channel level, the mix
        gain and (optionally) the ceiling factor. Channels with differing
        per-channel trims are summed into the mean window, matching the render.
        Returns float32 (N, 2), or None when nothing contributes.
        """
        if clip is None or not names:
            return None
        g = float(gain)
        if with_ceiling:
            g *= self._cdbfs_factor()
        segments: list = []
        for name in names:
            if full_span:
                # Whole-buffer span (waveform display maps peaks across the
                # FULL clip duration) — no per-channel/shared trim applied.
                start = 0
                end = clip.frame_count
            else:
                start_s, end_s = clip.channel_trim(name)
                start = max(0, min(int(start_s * clip.sample_rate), clip.frame_count))
                end = max(start, min(int(end_s * clip.sample_rate), clip.frame_count))
            if end <= start:
                continue
            segment = self._as_stereo(clip.buffers[name][start:end], CHANNELS)
            segments.append(segment.astype(np.float32, copy=False)
                            * (clip.level_of(name) * g))
        if not segments:
            return None
        lengths = {len(s) for s in segments}
        if len(lengths) == 1:
            total = np.zeros((len(segments[0]), CHANNELS), dtype=np.float32)
        else:
            frames = max(1, min(int(round(sum(len(s) for s in segments) / len(segments))),
                                max(lengths)))
            total = np.zeros((frames, CHANNELS), dtype=np.float32)
        for segment in segments:
            usable = min(len(total), len(segment))
            if usable > 0:
                total[:usable] += segment[:usable]
        return total

    def _mix_peak(self, clip: "MultiChannelClip", gain: float = None,
                  with_ceiling: bool = True) -> float:
        """Peak of the trimmed MIX at a given gain, without clamping.

        The mix is the SUM of its channels, so this peaks the summed buffer —
        exactly what normalize_clip() does for its single trimmed clip.
        ``gain=None`` uses the clip's current gain. Reads channel level/exclude/
        solo and per-channel trims, all defaulting to the old behaviour.
        ``with_ceiling=False`` leaves out the ceiling safety margin, which is
        the level ``normalize_mix()`` targets (mirroring normalize_clip(),
        which measures its trimmed samples raw); the default includes it, which
        is what the exported file actually carries.
        """
        if clip is None:
            return 0.0
        names = [c for c in clip.active_channels() if c in clip.buffers]
        total = self._mix_sum(clip, names,
                              float(clip.gain if gain is None else gain),
                              with_ceiling=with_ceiling)
        if total is None or total.size == 0:
            return 0.0
        return float(np.max(np.abs(total)))

    @staticmethod
    def _db(peak: float) -> float:
        """dBFS of a linear peak, with the guarded −inf the clip meter uses."""
        return 20.0 * float(np.log10(peak)) if peak > 0.0 else -999.0

    def get_multi_clip_state(self) -> dict:
        """Gain/peak/clipping info for the mix (mirrors get_clip_clip_state).

        ``peak`` is the gained trimmed mix peak BEFORE the ceiling margin — the
        level ``normalize_mix()`` drives to −1 dBFS. ``output_peak`` is the same
        mix with the ceiling applied, i.e. what the exported file carries. The
        clipping lamp follows the output, so it lights only when the file really
        would clip (SPEC §9).

        PF-hardening-4: the whole snapshot (clip reference AND its gain/trim/
        channel fields) is read under self._lock so a concurrent set_* cannot
        produce a torn meter reading.
        """
        with self._lock:
            clip = self._multi_clip
            if not clip:
                return {"gain": 1.0, "peak": 0.0, "peak_db": -999.0,
                        "output_peak": 0.0, "output_peak_db": -999.0,
                        "clipping": False}
            peak = self._mix_peak(clip, with_ceiling=False)
            output_peak = self._mix_peak(clip, with_ceiling=True)
            return {
                "gain": float(clip.gain),
                "peak": peak,
                "peak_db": self._db(peak),
                "output_peak": output_peak,
                "output_peak_db": self._db(output_peak),
                "clipping": output_peak > 1.0,
            }

    def get_multi_clip_channel_state(self) -> list:
        """Per-channel mix state for the rack: level/exclude/solo/trim/peak.

        The rack reads one list instead of one call per channel.

        PF-hardening-4: built entirely under self._lock so the clip reference,
        gain, trim and per-channel state are one consistent snapshot.
        """
        with self._lock:
            clip = self._multi_clip
            if not clip:
                return []
            # Per-channel peaks are reported pre-ceiling, like the mix meter.
            g = float(clip.gain)
            solos = [c for c in clip.channel_list() if clip.is_soloed(c)]
            rows: list = []
            for name in clip.channel_list():
                start_s, end_s = clip.channel_trim(name)
                start = max(0, min(int(start_s * clip.sample_rate), clip.frame_count))
                end = max(start, min(int(end_s * clip.sample_rate), clip.frame_count))
                peak = 0.0
                if end > start:
                    segment = np.asarray(clip.buffers[name][start:end], dtype=np.float32)
                    if segment.size:
                        peak = float(np.max(np.abs(segment))) * clip.level_of(name) * g
                rows.append({
                    "channel": name,
                    "level": clip.level_of(name),
                    "excluded": clip.is_excluded(name),
                    "soloed": clip.is_soloed(name),
                    "in_mix": name in clip.active_channels(),
                    "muted_by_solo": bool(solos) and name not in solos,
                    "trim_start": start_s,
                    "trim_end": end_s,
                    "peak": peak,
                    "peak_db": self._db(peak),
                    "clipping": peak > 1.0,
                })
            return rows

    def get_multi_clip_info(self) -> dict:
        """Return info about the multi-channel snapshot for the UI.

        PF-hardening-4: built entirely under self._lock so `_loaded_session_id`,
        the clip's trim/gain and the per-channel state are read as one
        consistent snapshot (not torn against a concurrent set_*/clear).
        """
        with self._lock:
            clip = self._multi_clip
            if not clip:
                return {
                    "available": False, "channels": [], "channel_count": 0,
                    "duration": 0.0, "sample_rate": SAMPLE_RATE,
                    "trim_start": 0.0, "trim_end": 0.0,
                    "trimmed_duration": 0.0, "gain": 1.0,
                    # Same additive keys as the loaded branch so a route can read
                    # any of them without a KeyError on the empty state.
                    "peak": 0.0, "peak_db": -999.0,
                    "output_peak": 0.0, "output_peak_db": -999.0,
                    "clipping": False,
                    "ceiling_db": float(getattr(self, "mix_ceiling_db", -3.0)),
                    "session_id": self._loaded_session_id,
                    "name": self._loaded_session_name(),
                    "edited": False,
                    # Per-channel mix state (§2.6): so the editor's rack shows the
                    # REAL levels/exclude/solo of the loaded clip, not the resting
                    # markup. Empty dicts on the empty state.
                    "levels": {}, "excluded": {}, "soloed": {},
                }
            state = self.get_multi_clip_state()
            return {
                "available": True,
                "channels": clip.channel_list(),
                "channel_count": len(clip.buffers),
                "duration": clip.duration,
                "sample_rate": clip.sample_rate,
                "trim_start": clip.trim_start,
                "trim_end": clip.trim_end,
                "trimmed_duration": clip.trimmed_duration,
                "gain": float(clip.gain),
                # Additive (SPEC §6.5 / §9): the clipping lamp + the applied ceiling
                # and the memory id this mix was loaded from (or captured as).
                "peak": state["peak"],
                "peak_db": state["peak_db"],
                "output_peak": state["output_peak"],
                "output_peak_db": state["output_peak_db"],
                "clipping": state["clipping"],
                "ceiling_db": float(getattr(self, "mix_ceiling_db", -3.0)),
                "session_id": self._loaded_session_id,
                "name": self._loaded_session_name(),
                "edited": clip.is_edited(),
                # Per-channel mix state (§2.6) — the rack hydrates from these so the
                # sliders/IN/S reflect the loaded clip instead of the resting markup.
                "levels": {c: clip.level_of(c) for c in clip.channel_list()},
                "excluded": {c: clip.is_excluded(c) for c in clip.channel_list()},
                "soloed": {c: clip.is_soloed(c) for c in clip.channel_list()},
            }

    # ─── Session store (SPEC §2.13–2.15 / §3.3) ───

    def _loaded_session_name(self) -> str:
        """Display name of the memory entry the editor currently holds.

        Surfaced on `mix/info` so a surface that hydrates (or re-reads on an
        `editor` nudge) paints the REAL clip name instead of the generic
        "Capture mix" placeholder. Best-effort: an unknown id / a store miss
        yields "" (the editor then keeps its placeholder).
        """
        with self._lock:
            sid = str(getattr(self, "_loaded_session_id", "") or "")
        if not sid:
            return ""
        try:
            entry = self.session_store.load_session(sid)
            if isinstance(entry, dict):
                return str(entry.get("name", "") or "")
        except Exception:
            pass
        return ""

    def _remember_capture(self, clip: "MultiChannelClip"):
        """Store a fresh capture as a PF multichannel session (best effort).

        Called once, on capture — never incrementally (no streaming recorder,
        §2.4). A store failure must never break a capture, so any error is
        reported and swallowed.
        """
        try:
            entry = self.session_store.save_pf_multichannel(clip)
            if entry:
                with self._lock:
                    self._loaded_session_id = entry["id"]
        except Exception as e:
            print(f"  Soundboard: session store — capture not remembered: {e}")

    def get_recorders(self) -> dict:
        """Live ChannelRecorder map (channel -> recorder) for channel discovery."""
        with self._lock:
            return dict(self._recorders)

    def list_sessions(self, limit: int = SESSION_KEEP) -> list:
        """Newest-first session entries (SPEC §3.2 GET /clip/sessions)."""
        return self.session_store.list_sessions(limit)

    def load_session(self, session_id: str) -> Optional[dict]:
        """Read one session entry (SPEC §3.2 POST /clip/load).

        Pure read, so E2 is free to compose the editor shape the route returns
        from it (mix/info-like for PF, clip/info-like for user). Returns None
        for an unknown id (the route answers `available: false`).
        """
        return self.session_store.load_session(session_id)

    def load_session_stems(self, session_id: str) -> Optional[dict]:
        """Read a PF entry's stems back as {channel: float32 array}."""
        entry = self.session_store.load_session(session_id)
        if not entry or entry.get("kind") != ClipSessionStore.PF_MULTICHANNEL:
            return None
        return self.session_store.load_stems(entry)

    def is_loaded_session(self, session_id: str) -> bool:
        """True when ``session_id`` is the mix currently loaded in the editor.

        Used by export-with-id to SKIP a redundant reload: reloading would
        rebuild `_multi_clip` from the stored manifest and throw away the
        editor's un-saved live edits (R3).
        """
        if not session_id:
            return False
        with self._lock:
            return (self._multi_clip is not None
                    and str(getattr(self, "_loaded_session_id", "")) == str(session_id))

    def persist_loaded_session(self, session_id: str, name: str = "") -> Optional[dict]:
        """Persist the loaded mix's live edit state back to its session (R3).

        No-op returning None when nothing is loaded or no session id is known.
        Optionally applies a new display name. Callers resolve the session id
        from the request (see web_server /clip/export).
        """
        sid = str(session_id or "").strip()
        if not sid:
            return None
        with self._lock:
            clip = self._multi_clip
        entry = self.session_store.update_pf_multichannel_state(sid, clip)
        if entry is not None and str(name or "").strip():
            if self.session_store.rename_session(sid, name):
                entry["name"] = str(name).strip()
        return entry

    def restore_session(self, session_id: str, make_editable: bool = True) -> Optional[dict]:
        """Load a PF session into the editor and make it re-mixable (SPEC §1).

        Rebuilds the MultiChannelClip from the stored stems, re-applies the
        saved trim/gain/level/exclude/solo state, and (by default) makes it
        ``self._multi_clip`` so the mixer rack is SHOWN for a PF session and
        every mix route acts on it. Returns the public entry with an extra
        ``available`` flag (False when the stems could not be read), or None for
        an unknown id. A ``user_single`` entry is NOT loaded here — that path is
        a single-channel file and belongs to ``load_sound_file``.
        """
        entry = self.session_store.load_session(session_id)
        if not entry:
            return None
        if entry.get("kind") != ClipSessionStore.PF_MULTICHANNEL:
            return entry

        stems = self.session_store.load_stems(entry)
        if not stems:
            entry["available"] = False
            return entry

        frames = min(len(v) for v in stems.values())
        buffers = {ch: arr[-frames:] for ch, arr in stems.items()}
        clip = MultiChannelClip(
            buffers=buffers,
            start_time=0.0,
            duration=frames / float(entry.get("sample_rate", SAMPLE_RATE) or SAMPLE_RATE),
            sample_rate=int(entry.get("sample_rate", SAMPLE_RATE) or SAMPLE_RATE),
        )
        clip.trim_start = float(entry.get("trim_start", 0.0) or 0.0)
        clip.trim_end = float(entry.get("trim_end", clip.duration) or clip.duration)
        clip.gain = max(0.0, min(2.0, float(entry.get("gain", 1.0) or 1.0)))
        for name, level in (entry.get("levels") or {}).items():
            clip.set_level(name, level)
        for name, excluded in (entry.get("excluded") or {}).items():
            clip.set_excluded(name, bool(excluded))
        for name, soloed in (entry.get("soloed") or {}).items():
            clip.set_soloed(name, bool(soloed))
        for name, window in (entry.get("channel_trims") or {}).items():
            try:
                clip.set_channel_trim(name, window[0], window[1])
            except (TypeError, ValueError, IndexError):
                pass

        if make_editable:
            with self._lock:
                self._multi_clip = clip
                self._loaded_session_id = str(entry.get("id", ""))
        entry["available"] = True
        entry["buffer_channels"] = clip.channel_list()
        return entry

    def open_session(self, session_id: str) -> Optional[dict]:
        """Open a memory entry into the editor (SPEC §3.2 POST /clip/load).

        For a PF multichannel entry this restores the re-mixable mix (rack
        SHOWN). For a user_single entry there is no mix: the user's own file is
        decoded into the single-clip editor with ``load_sound_file`` (rack
        HIDDEN), and the stored edit state (trim/gain) is re-applied — the file
        itself is never modified. Returns a single dict describing what happened,
        or None for an unknown id.
        """
        entry = self.session_store.load_session(session_id)
        if not entry:
            return None
        if entry.get("kind") == ClipSessionStore.PF_MULTICHANNEL:
            return self.restore_session(session_id)

        result = self.load_session(session_id)
        source = entry.get("source_path", "")
        # PF-hardening-2: a user_single session is decoded from its stored
        # path. The web surface must not load a file outside the sound/publish
        # folder through this route either, so a source that escapes the anchor
        # is treated as missing (never decoded).
        if source and not self.is_allowed_source_path(source):
            print(f"  Soundboard: session '{session_id}' source is outside the "
                  f"sound folder — not loading")
            source = ""
        loaded = bool(source) and self.load_sound_file(source)
        if loaded:
            clip = self.get_current_clip()
            if clip is not None:
                # Re-apply the saved edit state without touching the file.
                self.clear_multi_clip()
                with self._lock:
                    self._loaded_session_id = str(entry.get("id", ""))
                end = float(entry.get("trim_end", 0.0) or 0.0) or clip.duration
                self.set_clip_trim(float(entry.get("trim_start", 0.0) or 0.0), end)
                self.set_clip_gain(float(entry.get("gain", 1.0) or 1.0))
        if result is not None:
            result["available"] = loaded
            result["loaded"] = loaded
            if not loaded:
                result["missing"] = True
        return result

    def forget_session(self, session_id: str) -> dict:
        """Erase one memory entry (SPEC §3.2 POST /clip/forget; §2.14).

        Removes the bundle from disk (PF stems included) and clears the loaded
        session id when it pointed at this entry.
        """
        removed = self.session_store.forget_session(session_id)
        with self._lock:
            if removed and self._loaded_session_id == str(session_id):
                self._loaded_session_id = ""
        return {"status": "ok", "removed": removed}

    def rename_session(self, session_id: str, name: str) -> dict:
        """Rename one memory entry (SPEC §9; route POST /api/clip/rename).

        The store is the only writer of the private clips dir, so the rename
        goes through ClipSessionStore.rename_session() and the applied name is
        echoed back so the caller can re-fetch list() and prove persistence.
        A store refusal — unknown/invalid id, or a blank name — answers
        ``status: error`` with ``renamed: false`` rather than a false ok.
        """
        applied = str(name or "").strip()
        if not self.session_store.rename_session(session_id, applied):
            return {"status": "error", "name": "", "renamed": False,
                    "message": "unknown session id or blank name"}
        return {"status": "ok", "name": applied, "renamed": True}

    def save_session(self, kind: str, name: str = "", *,
                     clip: "MultiChannelClip" = None,
                     source_path: str = "") -> Optional[dict]:
        """Save one memory entry by kind (SPEC §3.3).

        kind="pf_multichannel" (default: the loaded mix) stores the capture's
        stems + manifest; kind="user_single" stores a path reference + sidecar
        (the user's audio file is never rewritten). Returns the entry (with its
        stable ``id``), or None when there is nothing to save.
        """
        if kind == ClipSessionStore.PF_MULTICHANNEL:
            if clip is None:
                with self._lock:
                    clip = self._multi_clip
            return self.session_store.save_pf_multichannel(clip, name)
        if kind == ClipSessionStore.USER_SINGLE:
            source = source_path or self.get_current_source()
            clip_cur = self.get_current_clip()
            duration = clip_cur.duration if (clip_cur and source == self.get_current_source()) else 0.0
            return self.session_store.save_user_single(
                source, name,
                duration=duration,
                trim_start=clip_cur.trim_start if duration else 0.0,
                trim_end=clip_cur.trim_end if duration else None,
                gain=clip_cur.gain if duration else 1.0,
            )
        print(f"  Soundboard: save_session — unknown kind '{kind}'")
        return None

    def set_mix_ceiling(self, ceiling_db: float):
        """Set the mix ceiling in dBFS (the editor's Limiter slider, SPEC §2.26).

        Clamped to a sane window; the default −3 dB reproduces the historical
        fixed headroom exactly. Returns the applied value.
        """
        try:
            value = float(ceiling_db)
        except (TypeError, ValueError):
            return self.get_mix_ceiling()
        with self._lock:
            self.mix_ceiling_db = max(-24.0, min(0.0, value))
            return float(self.mix_ceiling_db)

    def get_mix_ceiling(self) -> float:
        """Return the mix ceiling in dBFS (default −3 dB, SPEC §2.26)."""
        with self._lock:
            return float(getattr(self, "mix_ceiling_db", self.MIX_HEADROOM_DB))

    def get_clip_ceiling(self) -> float:
        """Clipping ceiling in dBFS (−1 dBFS) for a SINGLE clip.

        The single-clip path has no adjustable limiter (that is a mix-only
        control, SPEC §2.26), so this is the fixed target the normalize clip
        branch drives to. Exposed so `edit/state` can report an applied
        `ceiling_db` for a clip subject without inventing a mix value.
        """
        return -1.0

    @staticmethod
    def _as_stereo(segment: np.ndarray, channels: int) -> np.ndarray:
        """Return a (N, CHANNELS) view of a channel segment (mono duplicates L/R)."""
        if segment.ndim == 2 and segment.shape[1] == CHANNELS:
            return segment
        if segment.ndim == 1 or segment.shape[1] == 1:
            mono = segment if segment.ndim == 1 else segment[:, 0]
            return np.repeat(mono.reshape(-1, 1), CHANNELS, axis=1)
        # Non-stereo layout (e.g. 5.1): take the front pair.
        return segment[:, :CHANNELS]

    def mix_channels(self, channels: list = None) -> Optional[np.ndarray]:
        """Sum selected channels of the last capture_all() into one stereo array.

        Strategy: per-channel sample-wise sum over each channel's trim window,
        scaled by that channel's level, the mix gain and the ceiling factor
        (−3 dB by default), then hard-clamped to ±1.0. Exclude/solo are honoured
        only when the caller does not pass an explicit channel list (a caller
        that names its channels has already made the selection).
        Returns float32 (N, 2), or None when there is no usable snapshot.
        """
        with self._lock:
            clip = self._multi_clip
        if clip is None:
            return None
        names = [c for c in (channels or clip.active_channels()) if c in clip.buffers]
        out = self._mix_sum(clip, names, clip.gain, with_ceiling=True)
        if out is None:
            return None

        clipped = int(np.count_nonzero(np.abs(out) > 1.0))
        if clipped:
            print(f"  Soundboard: mix clamped {clipped} sample(s) at full scale")
            np.clip(out, -1.0, 1.0, out=out)
        return out

    @staticmethod
    def _auto_mix_base_name(channels: list) -> str:
        """Default name for a mix publish when the UI leaves the name empty."""
        timestamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        tag = "-".join(channels) if channels else "mix"
        return f"mix_{tag}_{timestamp}"

    def _export_mix_wav(self, samples: np.ndarray, output_path: str,
                        sample_rate: int = SAMPLE_RATE) -> bool:
        """Write an already-mixed float32 array to a 16-bit PCM WAV file.

        Writes to a temp file in the target directory first and os.replace()s it
        into place, so a crash / disk-full / mid-write failure during an
        ``overwrite`` can never destroy the existing file (R7): the old bytes
        survive until the new file is complete.
        """
        out = Path(output_path)
        tmp = ""
        try:
            int_samples = (samples * 32767).clip(-32768, 32767).astype(np.int16)
            fd, tmp = tempfile.mkstemp(
                prefix=".pf_mix_", suffix=".wav", dir=str(out.parent))
            os.close(fd)
            with wave.open(tmp, "w") as wf:
                wf.setnchannels(samples.shape[1] if samples.ndim == 2 else 1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(int_samples.tobytes())
            os.replace(tmp, output_path)
            tmp = ""  # consumed by os.replace
            return True
        except Exception as e:
            print(f"  Soundboard: mix WAV export error: {e}")
            return False
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except Exception:
                    pass
    def publish_mix(self, channels: list = None, name: str = "",
                    trim_start: float = None, trim_end: float = None,
                    gain: float = None, overwrite: bool = False) -> Optional[str]:
        """Mix a subset of the last capture_all() snapshot into ONE WAV file.

        Args:
            channels:   Channel names to include (default: all captured).
            name:       Output filename stem. Empty → mix_<channels>_<timestamp>.
            trim_start/trim_end: Override the snapshot's trim region (seconds).
            gain:       Override the mix gain (0.0–2.0).
            overwrite:  False (default) aborts on a name collision instead of
                        replacing the existing file.
        Returns the path to the written WAV, or None on failure/conflict.

        WAV (not MP3) on purpose: a mix is a raw multi-source capture and MP3
        adds encoder padding, which would break exact trim-window lengths.
        """
        with self._lock:
            clip = self._multi_clip
        if clip is None:
            print("  Soundboard: publish_mix — no multi-channel capture")
            return None

        if trim_start is not None or trim_end is not None:
            self.set_multi_clip_trim(
                clip.trim_start if trim_start is None else trim_start,
                clip.trim_end if trim_end is None else trim_end,
            )
        if gain is not None:
            self.set_multi_clip_gain(gain)

        # R1: default to the mix's ACTIVE channels (exclude/solo honoured), not
        # ALL channels. The docstring promised exclude/solo are respected when
        # the caller passes no list, but this defaulted to channel_list() — so
        # the exported WAV included excluded/solo-muted channels that the
        # preview, meter and waveform all dropped. An explicit list still wins
        # (the caller named its channels).
        names = [c for c in (channels or clip.active_channels()) if c in clip.buffers]
        if not names:
            print("  Soundboard: publish_mix — no channels selected")
            return None

        mix = self.mix_channels(names)
        if mix is None or len(mix) == 0:
            print("  Soundboard: publish_mix — empty mix window")
            return None

        base = self._sanitize_name(name) if (name and name.strip()) \
            else self._auto_mix_base_name(names)
        ext = "wav"
        folder = self._publish_dir()
        folder.mkdir(parents=True, exist_ok=True)
        out_path = folder / f"{base}.{ext}"

        if out_path.exists() and not overwrite:
            suggestion_stem = self._unique_name(base, ext)
            with self._lock:
                self._last_publish_conflict = {
                    "name": out_path.name,
                    "stem": base,
                    "exists": True,
                    "suggestion": f"{suggestion_stem}.{ext}",
                    "suggestion_stem": suggestion_stem,
                    "dir": str(folder),
                }
            print(f"  Soundboard: mix publish blocked — '{out_path.name}' already "
                  f"exists (suggest '{suggestion_stem}.{ext}')")
            return None

        if not self._export_mix_wav(mix, str(out_path), clip.sample_rate):
            return None

        with self._lock:
            self._last_publish_conflict = {}
            self._last_published_path = str(out_path)
            self._last_published_name = Path(out_path).stem
        print(f"  Soundboard: published mix '{' + '.join(names)}' → {out_path}")
        return str(out_path)

    def get_clip_waveform(self, num_peaks: int = 200) -> list:
        """Return waveform peaks for whatever the editor is SHOWING.

        The editor shows EITHER a loaded multi-channel mix OR a single clip. The
        old body always read the single clip, so once a mix was loaded (capture
        or a Memory entry) this returned `[]` and the editor fell back to the
        static markup bars — the reported "placeholder waveforms". Prefer the mix
        when one is available; fall back to the single clip.

        PF-hardening-4: the clip reference and its samples are read under
        self._lock so a concurrent swap/set cannot yield a torn frame.
        """
        with self._lock:
            multi = self._multi_clip
            if multi is not None and multi.frame_count > 0:
                peaks = self._mix_waveform(multi, num_peaks)
                if peaks:
                    return peaks
            clip = self.get_current_clip()
            if not clip:
                return []
            mono = clip.samples.mean(axis=1) if clip.samples.ndim == 2 else clip.samples
            chunk = max(1, len(mono) // num_peaks)
            peaks = []
            for i in range(0, len(mono), chunk):
                block = mono[i:i+chunk]
                if len(block) > 0:
                    peak = float(np.max(np.abs(block)))
                    rms = float(np.sqrt(np.mean(block**2)))
                    peaks.append({"peak": peak, "rms": rms})
            return peaks

    def get_clip_waveform_scoped(self, num_peaks: int = 200) -> list:
        """Waveform peaks for the SINGLE current clip, over its TRIM window.

        Subject-scoped sibling of get_clip_waveform() (P5): the old body is
        mix-first and reads the clip's WHOLE buffer, so a single-clip load
        returned the mix when one was loaded and raw (un-normalised) peaks
        otherwise — a quiet MP3 read as a flat line. This always reads the
        single clip, measures only the trimmed region, and normalises to the
        window's own max (Q6: window-max basis) so the shape is visible at any
        level. The UI carries the gain separately, exactly like _mix_waveform().

        PF-hardening-4: read under self._lock (clip reference + its trim window).
        """
        with self._lock:
            clip = self.get_current_clip()
            if not clip:
                return []
            samples = clip.samples
            if samples is None or samples.size == 0:
                return []
            # TIME-AXIS FIX: the client draws peaks across the FULL clip
            # duration (its window model is {0, duration}), so the server must
            # return FULL-span peaks — the old body measured only the TRIM
            # window, stretching that slice across the whole waveform after a
            # reload with a trimmed clip (bars / green keep band / snap targets
            # all landed at the wrong times). Display normalisation still uses
            # the TRIM window's max so a quiet kept region stays visible.
            mono = samples.mean(axis=1) if samples.ndim == 2 else samples
            trimmed = clip.trimmed_samples
            win = trimmed.mean(axis=1) if trimmed.ndim == 2 else trimmed
            n = len(mono)
            if n == 0:
                return []
            chunk = max(1, n // num_peaks)
            nblocks = n // chunk
            if nblocks < 1:
                return []
            blocks = mono[:nblocks * chunk].reshape(nblocks, chunk)
            peaks_abs = np.abs(blocks).max(axis=1)
            rms = np.sqrt(np.mean(blocks.astype(np.float64) ** 2, axis=1))
            top = float(np.max(np.abs(win))) if win.size else 0.0
            if top <= 0.0:
                top = float(peaks_abs.max()) if peaks_abs.size else 0.0
            scale = (1.0 / top) if top > 0.0 else 1.0
            return [{"peak": float(peaks_abs[i]) * scale, "rms": float(rms[i]) * scale}
                    for i in range(nblocks)]

    def _mix_waveform(self, clip: "MultiChannelClip", num_peaks: int = 200) -> list:
        """Peaks for the SUMMED mix over the shared trim window.

        Uses the same `_mix_sum` arithmetic as the render/meter/normalize so the
        drawn shape matches the exported file. Normalised to the window's own
        max so a quiet capture still shows its shape (the UI labels the gain
        separately; a raw 0.15 peak would otherwise read as a flat line).

        Callers hold self._lock (or call it from a locked method); the clip
        fields read here must be one consistent snapshot.
        """
        names = [c for c in clip.active_channels() if c in clip.buffers]
        # TIME-AXIS FIX: the client maps peaks across the FULL clip duration, so
        # measure the whole span (not the shared trim window) and normalise to
        # the TRIM window's max so the kept region stays visible. Measuring only
        # the trim window stretched that slice across the whole waveform after a
        # reload with a trimmed clip.
        mix = self._mix_sum(clip, names, clip.gain, with_ceiling=True, full_span=True)
        if mix is None or len(mix) == 0:
            return []
        ref = self._mix_sum(clip, names, clip.gain, with_ceiling=True)
        mono = mix.mean(axis=1) if mix.ndim == 2 else mix
        n = len(mono)
        if n == 0:
            return []
        chunk = max(1, n // num_peaks)
        nblocks = n // chunk
        if nblocks < 1:
            return []
        trimmed = mono[:nblocks * chunk].reshape(nblocks, chunk)
        peaks_abs = np.abs(trimmed).max(axis=1)
        rms = np.sqrt(np.mean(trimmed.astype(np.float64) ** 2, axis=1))
        top = float(np.max(np.abs(ref))) if ref is not None and ref.size else 0.0
        if top <= 0.0:
            top = float(peaks_abs.max()) if peaks_abs.size else 0.0
        scale = (1.0 / top) if top > 0.0 else 1.0
        return [{"peak": float(peaks_abs[i]) * scale, "rms": float(rms[i]) * scale}
                for i in range(nblocks)]

    def get_clip_channel_waveforms(self, num_peaks: int = 160) -> dict:
        """Per-channel peaks for the editor's rack rows.

        The rack shows ONE waveform PER channel, so the rows must NOT all reuse
        the summed mix shape (the reported "every waveform shows the same thing,
        even though the rest should be silent"). Each channel's own buffer is
        measured over its trim window and scaled by its own level; the values are
        normalised to a SHARED maximum so a quiet channel reads visibly QUIETER
        than a loud one (per-channel normalisation would hide the difference).
        Returns {channel: [{peak,rms}, ...]}; empty when no mix is loaded.

        PF-hardening-4: built under self._lock so the clip reference, its
        per-channel trim and level are one consistent snapshot.
        """
        with self._lock:
            clip = self._multi_clip
            if clip is None or clip.frame_count == 0:
                return {}
            out: dict = {}
            shared_top = 0.0
            for name in clip.channel_list():
                # TIME-AXIS FIX: rack rows must map across the FULL clip duration
                # too, so measure the whole channel buffer (not its trim window).
                start = 0
                end = clip.frame_count
                if end <= start:
                    out[name] = []
                    continue
                seg = clip.buffers[name][start:end]
                seg = self._as_stereo(seg, CHANNELS) if seg.ndim == 1 else seg
                mono = seg.mean(axis=1) if seg.ndim == 2 else seg
                n = len(mono)
                chunk = max(1, n // num_peaks)
                nblocks = n // chunk
                if nblocks < 1:
                    out[name] = []
                    continue
                trimmed = mono[:nblocks * chunk].reshape(nblocks, chunk)
                peaks_abs = np.abs(trimmed).max(axis=1)
                rms = np.sqrt(np.mean(trimmed.astype(np.float64) ** 2, axis=1))
                try:
                    level = float(clip.level_of(name))
                except Exception:
                    level = 1.0
                peaks_abs = peaks_abs * level
                rms = rms * level
                top = float(peaks_abs.max()) if peaks_abs.size else 0.0
                if top > shared_top:
                    shared_top = top
                out[name] = [{"peak": float(peaks_abs[i]), "rms": float(rms[i])}
                             for i in range(nblocks)]
            if shared_top > 0.0:
                scale = 1.0 / shared_top
                for name, peaks in out.items():
                    for p in peaks:
                        p["peak"] *= scale
                        p["rms"] *= scale
            return out

    def set_clip_trim(self, trim_start: float, trim_end: float):
        """Set the trim region on the current clip (seconds)."""
        with self._lock:
            clip = self.get_current_clip()
            if not clip:
                return
            clip.trim_start = max(0.0, min(trim_start, clip.duration))
            clip.trim_end = max(clip.trim_start, min(trim_end, clip.duration))

    # ─── Editor Gain (clip level) ───

    def set_clip_gain(self, gain: float):
        """Set the editor gain on the current clip (clamped 0.0–2.0)."""
        with self._lock:
            clip = self.get_current_clip()
            if not clip:
                return
            clip.gain = max(0.0, min(2.0, float(gain)))

    def get_clip_gain(self) -> float:
        """Return the current clip's editor gain (1.0 if no clip)."""
        with self._lock:
            clip = self.get_current_clip()
            return float(clip.gain) if clip else 1.0

    def normalize_clip(self) -> float:
        """Set gain so the loudest trimmed peak lands at −1 dBFS.

        Works both directions (boosts quiet clips, quietens hot clips).
        Returns the applied gain. No-op (returns current gain) when there is
        no clip or the trimmed peak is zero.
        """
        with self._lock:
            clip = self.get_current_clip()
            if not clip:
                return 1.0
            # Peak measured at unity gain, independent of the current gain.
            trimmed = clip.trimmed_samples
            if trimmed.size == 0:
                return self.get_clip_gain()
            base_peak = float(np.max(np.abs(trimmed)))
            if base_peak <= 0.0:
                return self.get_clip_gain()
            target = 10.0 ** (-1.0 / 20.0)  # −1 dBFS ≈ 0.8913
            gain = target / base_peak
            clip.gain = max(0.0, min(2.0, gain))
            return clip.gain

    def get_clip_clip_state(self) -> dict:
        """Return gain/peak/clipping info for the current clip (gained region)."""
        with self._lock:
            clip = self.get_current_clip()
            if not clip:
                return {"gain": 1.0, "peak": 0.0, "clipping": False, "peak_db": -999.0}
            peak = clip.peak()
            if peak > 0.0:
                peak_db = 20.0 * float(np.log10(peak))
            else:
                peak_db = -999.0  # guarded −inf
            return {
                "gain": float(clip.gain),
                "peak": peak,
                "clipping": clip.is_clipping(),
                "peak_db": peak_db,
            }

    # ─── Master Volume ───

    def set_master_volume(self, v: float):
        """Set the master soundboard volume (clamped 0.0–1.0) and persist it."""
        with self._lock:
            self.master_volume = max(0.0, min(1.0, float(v)))
            self._save_config()

    def get_master_volume(self) -> float:
        """Return the master soundboard volume (0.0–1.0)."""
        with self._lock:
            return float(self.master_volume)

    def _clip_identity(self, clip) -> str:
        """Stable subject id for a single clip (additive to `clip/info`).

        `clip/info` previously carried NO id, so the client's clip-subject doc
        posted `subject.id: ""` on the second write — which defeated the P3
        cross-subject isolation. Preference: the loaded session id, else the
        source file path, else the clip's channel. Callers that ignore the key
        keep working unchanged.
        """
        with self._lock:
            sid = str(getattr(self, "_loaded_session_id", "") or "")
        if sid:
            return sid
        src = str(getattr(clip, "source_path", "") or "")
        if src:
            return src
        return str(getattr(clip, "channel", "") or "")

    def get_clip_info(self) -> dict:
        """Return info about the current clip for QML.

        Carries an additive `id` (see `_clip_identity`) so the P3 subject doc
        keeps a non-empty id for a loaded clip.
        """
        with self._lock:
            clip = self.get_current_clip()
            if not clip:
                return {
                    "available": False, "duration": 0, "channel": "",
                    "trim_start": 0, "trim_end": 0, "gain": 1.0,
                    "peak": 0.0, "clipping": False, "peak_db": -999.0,
                    "id": "",
                }
            state = self.get_clip_clip_state()
            return {
                "available": True,
                "duration": clip.duration,
                "channel": clip.channel,
                "trim_start": clip.trim_start,
                "trim_end": clip.trim_end,
                "trimmed_duration": clip.trimmed_duration,
                "gain": state["gain"],
                "peak": state["peak"],
                "clipping": state["clipping"],
                "peak_db": state["peak_db"],
                "id": self._clip_identity(clip),
            }

    def _export_clip_wav(self, clip: AudioClip, output_path: str) -> bool:
        """Export an AudioClip to a WAV file (trimmed + gained, clipped to ±1).

        Applies the editor gain then hard-clips to [-1, 1] before int16
        conversion, so both the preview and the published MP3 carry the gain.
        """
        try:
            samples = clip.gained_samples
            # Convert float32 to int16 (clip boosted samples to full scale)
            int_samples = (samples * 32767).clip(-32768, 32767).astype(np.int16)
            with wave.open(output_path, "w") as wf:
                wf.setnchannels(samples.shape[1] if samples.ndim == 2 else 1)
                wf.setsampwidth(2)
                wf.setframerate(clip.sample_rate)
                wf.writeframes(int_samples.tobytes())
            return True
        except Exception as e:
            print(f"  Soundboard: WAV export error: {e}")
            return False

    def play_clip_preview(self, offset: float = 0.0) -> bool:
        """Play the current trimmed clip via a temp WAV + pw-play.

        Mix-aware: the editor shows EITHER a multi-channel mix OR a single clip.
        The old body always read `get_current_clip()`, so Preview played NOTHING
        once a mix was loaded (the reported "preview is non functional"). Prefer
        the loaded mix; fall back to the single clip.

        ``offset`` (seconds, from the clip's own start) drops that much audio
        from the front so Preview resumes from the seek position.
        """
        self.stop_clip_preview()
        tmp_path = str(self._config_dir / "_preview.wav")
        with self._lock:
            multi = self._multi_clip
        rendered = False
        off = max(0.0, float(offset or 0.0))
        if multi is not None and multi.frame_count > 0:
            # mix_channels() ALREADY returns the TRIMMED window (its _mix_sum
            # sums each channel's trim window). Do NOT slice it again by
            # trimmed_frames — that indexes a trimmed-length buffer with
            # full-clip sample indices, so any trim with start > 0 produced an
            # empty (or wrong) segment and Preview rendered nothing (the
            # reported "clip fails to play after the handles are moved").
            seg = self.mix_channels(None)
            if seg is not None and len(seg) > 0:
                if off > 0.0:
                    skip = min(int(off * multi.sample_rate), max(0, len(seg) - 1))
                    seg = seg[skip:]
                if len(seg) > 0:
                    rendered = self._export_mix_wav(seg, tmp_path, multi.sample_rate)
        if not rendered:
            with self._lock:
                clip = self.get_current_clip()
            if not clip:
                return False
            export_clip = clip
            if off > 0.0:
                # Drop `off` seconds from the trim start for the single-clip path.
                try:
                    samples = clip.trimmed_samples
                    skip = min(int(off * clip.sample_rate), max(0, len(samples) - 1))
                    if skip > 0 and len(samples) - skip > 0:
                        import copy as _copy
                        export_clip = _copy.copy(clip)
                        # R4: _export_clip_wav reads `gained_samples`, which
                        # re-applies the trim window [trim_start:trim_end] to
                        # `samples`. `samples` here is ALREADY the trimmed
                        # buffer, so leaving the clip's trim in place sliced it
                        # AGAIN with full-clip indices (trim 2–7s + 1s seek →
                        # slice [2s:7s] of a 4s buffer) — wrong audio or none.
                        # Replace the buffer with the seek-dropped audio and
                        # neutralise the trim so it is applied exactly once.
                        export_clip.samples = samples[skip:]
                        export_clip.trim_start = 0.0
                        export_clip.trim_end = len(export_clip.samples) / clip.sample_rate
                except Exception:
                    export_clip = clip
            if not self._export_clip_wav(export_clip, tmp_path):
                return False
        procs: list = []
        # Preview must go to the gaming mix ONLY — never Stream, never Mic.
        # Deliberately bypass _get_playback_targets() (which dual-routes to
        # gaming + stream). Preview carries the clip gain baked into the WAV;
        # it is intentionally independent of the master soundboard volume.
        for target in ["pulseforge_gaming"]:
            try:
                cmd = ["pw-play", tmp_path, "--target", target]
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                procs.append(proc)
            except Exception as e:
                print(f"  Soundboard: clip preview error ({target}): {e}")
        with self._lock:
            self._clip_procs = procs
        return bool(procs)

    def stop_clip_preview(self):
        """Stop clip preview playback.

        PF-hardening-4: the handle list is snapshotted + cleared under
        self._lock; the blocking terminate/wait runs after it is released.
        """
        with self._lock:
            procs = list(getattr(self, '_clip_procs', []))
            self._clip_procs = []
        _terminate_procs(procs)

    def is_clip_playing(self) -> bool:
        with self._lock:
            procs = getattr(self, '_clip_procs', [])
            if procs:
                for p in procs:
                    try:
                        p.poll()  # reap finished previews so they don't linger as zombies
                    except Exception:
                        pass
                self._clip_procs = [p for p in procs if p.poll() is None]
            return any(p.poll() is None for p in getattr(self, '_clip_procs', []))

    def clear_clip(self):
        """Discard the current clip."""
        self.stop_clip_preview()
        with self._lock:
            self._current_clip = None

    # ─── Load an existing file into the editor ───

    # Formats the assign dialog accepts — kept in sync with
    # main.py openSoundFileDialog and the QML file filter.
    SUPPORTED_FILE_EXTS = (".mp3", ".wav", ".ogg", ".flac", ".opus")

    def load_sound_file(self, path: str) -> bool:
        """Decode an audio file into the editor as the current clip.

        Uses ffmpeg to decode any supported container to raw float32 PCM
        (stereo, 48 kHz). Bounded by `-t`/`timeout` (PF-hardening-8): the decode
        is capped at MAX_CLIP_SECONDS and a wedged ffmpeg is killed after
        CLIP_DECODE_TIMEOUT, so a crafted/long input can neither hang the
        request thread nor grow the buffer without limit. Re-uses
        self._current_clip so every existing editor API (info, waveform, trim,
        preview, publish) works unchanged. Returns True on success; on failure
        the previous clip (if any) is left untouched.
        """
        if not path:
            return False
        try:
            if not os.path.isfile(path):
                return False
            cmd = [
                "ffmpeg", "-v", "error", "-i", path,
                "-t", str(MAX_CLIP_SECONDS),
                "-f", "f32le", "-acodec", "pcm_f32le",
                "-ac", str(CHANNELS), "-ar", str(SAMPLE_RATE), "-",
            ]
            result = subprocess.run(
                cmd, capture_output=True, timeout=CLIP_DECODE_TIMEOUT
            )
            if result.returncode != 0 or not result.stdout:
                err = result.stderr.decode("utf-8", "replace")[:200]
                print(f"  Soundboard: load failed for '{Path(path).name}': {err}")
                return False
            # Belt-and-braces: a stream longer than the cap (e.g. a muxer that
            # ignored `-t`) is refused rather than loaded whole.
            if len(result.stdout) > MAX_CLIP_BYTES:
                print(f"  Soundboard: load refused for '{Path(path).name}': "
                      f"decoded {len(result.stdout)} bytes > cap {MAX_CLIP_BYTES}")
                return False
            samples = np.frombuffer(result.stdout, dtype=np.float32)
            usable = (len(samples) // CHANNELS) * CHANNELS
            samples = samples[:usable].reshape(-1, CHANNELS)
            if len(samples) == 0:
                return False

            duration = len(samples) / float(SAMPLE_RATE)
            clip = AudioClip(
                channel="file",
                samples=samples,
                sample_rate=SAMPLE_RATE,
                duration=duration,
            )
            # Whole file selected by default; waveform scales to clip length
            # because get_clip_waveform() normalizes against clip.samples.
            clip.trim_start = 0.0
            clip.trim_end = duration
            clip.source_path = str(path)
            with self._lock:
                self._current_clip = clip
            print(f"  Soundboard: loaded '{Path(path).name}' ({duration:.1f}s) into editor")
            return True
        except Exception as e:
            print(f"  Soundboard: load file error: {e}")
            return False

    def get_current_source(self) -> str:
        """Return the source file path of the current clip, or '' for a capture."""
        with self._lock:
            clip = self._current_clip
        if clip is None:
            return ""
        return getattr(clip, "source_path", "") or ""

    def _overwrite_encode_cmd(self, wav_in: str, out_path: str, ext: str) -> list:
        """Pick the ffmpeg command that preserves the original container/codec."""
        ext = (ext or "").lower()
        if ext == ".wav":
            return ["ffmpeg", "-y", "-i", wav_in, "-codec:a", "pcm_s16le", out_path]
        if ext == ".mp3":
            return ["ffmpeg", "-y", "-i", wav_in, "-codec:a", "libmp3lame", "-b:a", "192k", out_path]
        if ext == ".flac":
            return ["ffmpeg", "-y", "-i", wav_in, "-codec:a", "flac", out_path]
        if ext in (".ogg", ".opus"):
            # Both are Ogg-based; libopus writes a valid Ogg/Opus stream.
            return ["ffmpeg", "-y", "-i", wav_in, "-codec:a", "libopus", "-b:a", "192k", out_path]
        # Unknown container: let ffmpeg infer the muxer from the extension.
        return ["ffmpeg", "-y", "-i", wav_in, "-b:a", "192k", out_path]

    def overwrite_source_file(self) -> bool:
        """Re-encode the trimmed clip over its original file, atomically.

        Preserves the original container/codec (by extension). Writes to a
        temp file in the target directory first and os.replace()s it over the
        original, so a failure can never destroy the existing file. Returns
        False when the current clip has no source_path.
        """
        clip = self.get_current_clip()
        if not clip:
            return False
        source_path = getattr(clip, "source_path", "") or ""
        if not source_path:
            return False
        src = Path(source_path)
        if not src.is_file():
            print(f"  Soundboard: overwrite failed — source gone: {source_path}")
            return False

        # Intermediate trimmed WAV (shared export path — composes with the
        # gain/normalize feature if that feature makes _export_clip_wav
        # gain-aware). NOTE: _export_clip_wav DOES apply the editor gain
        # (clip.gained_samples = trimmed × gain) — overwrite bakes the gain in,
        # matching the preview and publish paths.
        tmp_wav = str(self._config_dir / "_overwrite.wav")
        if not self._export_clip_wav(clip, tmp_wav):
            return False

        ext = src.suffix.lower()
        tmp_out = ""
        try:
            fd, tmp_out = tempfile.mkstemp(
                prefix=".pf_overwrite_", suffix=ext or ".tmp", dir=str(src.parent)
            )
            os.close(fd)
            cmd = self._overwrite_encode_cmd(tmp_wav, tmp_out, ext)
            result = subprocess.run(cmd, capture_output=True)
            if result.returncode != 0 or not os.path.exists(tmp_out) \
                    or os.path.getsize(tmp_out) == 0:
                err = result.stderr.decode("utf-8", "replace")[:200]
                print(f"  Soundboard: overwrite encode error: {err}")
                return False
            os.replace(tmp_out, str(src))
            tmp_out = ""  # consumed by os.replace
            print(f"  Soundboard: overwrote {src}")
            return True
        except Exception as e:
            print(f"  Soundboard: overwrite error: {e}")
            return False
        finally:
            if tmp_out:
                try:
                    os.unlink(tmp_out)
                except Exception:
                    pass
            try:
                os.unlink(tmp_wav)
            except Exception:
                pass

    def retarget_slots_for_file(self, path: str, new_name: str) -> int:
        """Update the displayed name of every slot bound to `path`.

        Overwrite keeps the same path, so this is only needed when the caller
        supplies a new name. Returns the number of slots changed.
        """
        if not path:
            return 0
        count = 0
        for page in self.pages:
            for slot in page:
                if slot.file_path == path:
                    slot.name = new_name
                    count += 1
        if count:
            self._save_config()
        return count

    # ─── Publish to MP3 ───

    def _publish_dir(self) -> Path:
        """Folder new clips are written to: the configured sound folder.

        Defaults to PUBLISH_DIR, so existing installs keep their exact path;
        when the user changes the sound folder, publishes land inside the
        tree the browser scans (otherwise new sounds would never show up).
        """
        return Path(self.get_sound_folder())

    # ─── Web-API source containment (PF-hardening-2) ───
    #
    # The HTTP surface is unauthenticated (PF-hardening-1 is a separate design
    # decision), so a client-supplied path must not be allowed to READ or
    # OVERWRITE arbitrary files. These helpers define the one intended
    # directory (the configured sound folder, which is also the publish dir);
    # local, trusted callers — the QML "edit a file" dialog and session
    # restore — are not routed through them.

    def allowed_source_roots(self) -> list:
        """Resolved directories the web API may load/overwrite audio inside."""
        roots: list = []
        for get in (self.get_sound_folder, self._publish_dir):
            try:
                r = Path(get()).resolve()
            except Exception:
                continue
            if r not in roots:
                roots.append(r)
        return roots

    def is_allowed_source_path(self, path: str) -> bool:
        """True when ``path`` resolves inside an allowed source root.

        Resolution follows symlinks and normalizes ``..``, so ``../`` traversal,
        a symlink that escapes the folder, and an absolute path outside the
        roots are all rejected.
        """
        raw = str(path or "").strip()
        if not raw:
            return False
        try:
            target = Path(os.path.expanduser(raw)).resolve()
        except Exception:
            return False
        for root in self.allowed_source_roots():
            if target == root or root in target.parents:
                return True
        return False

    @staticmethod
    def _sanitize_name(name: str) -> str:
        """Make a user-supplied name filesystem-safe (no extension handling)."""
        safe = "".join(c for c in name if c not in "/\\:*?\"<>|").strip()
        return safe or "clip"

    @staticmethod
    def _auto_base_name(clip: "AudioClip") -> str:
        """Default name when the user leaves the name field empty."""
        timestamp = time.strftime("%Y-%m-%d_%H-%M-%S")
        return f"{clip.channel or 'clip'}_{timestamp}"

    def _unique_name(self, base: str, ext: str = "mp3") -> str:
        """Return a non-colliding filename stem: 'name', 'name (1)', 'name (2)'..."""
        folder = self._publish_dir()
        if not (folder / f"{base}.{ext}").exists():
            return base
        i = 1
        while (folder / f"{base} ({i}).{ext}").exists():
            i += 1
        return f"{base} ({i})"

    def resolve_publish_name(self, custom_name: str = "") -> dict:
        """Resolve the final MP3 filename without writing anything.

        Lets the UI check for collisions *before* saving so it can offer an
        in-app rename / overwrite dialog instead of silently replacing a file.
        """
        clip = self.get_current_clip()
        if clip is None:
            return {
                "available": False, "name": "", "stem": "", "exists": False,
                "suggestion": "", "suggestion_stem": "", "dir": str(self._publish_dir()),
            }
        if custom_name and custom_name.strip():
            base = self._sanitize_name(custom_name)
        else:
            base = self._auto_base_name(clip)
        name = f"{base}.mp3"
        folder = self._publish_dir()
        exists = (folder / name).exists()
        suggestion_stem = self._unique_name(base, "mp3") if exists else base
        return {
            "available": True,
            "name": name,
            "stem": base,
            "exists": exists,
            "suggestion": f"{suggestion_stem}.mp3",
            "suggestion_stem": suggestion_stem,
            "dir": str(folder),
        }

    def _encode_clip_mp3(self, clip: "AudioClip", mp3_path: Path) -> bool:
        """Render the trimmed clip to an MP3 file at mp3_path. Returns success.

        Encodes to a temp file in the target directory then os.replace()s it
        into place, so an ``overwrite`` that fails mid-encode (ffmpeg error,
        disk full, crash) cannot destroy the existing file (R7).
        """
        tmp_wav = str(self._config_dir / "_publish.wav")
        if not self._export_clip_wav(clip, tmp_wav):
            return False
        out = Path(mp3_path)
        tmp_out = ""
        try:
            fd, tmp_out = tempfile.mkstemp(
                prefix=".pf_mp3_", suffix=out.suffix or ".mp3", dir=str(out.parent))
            os.close(fd)
            cmd = [
                "ffmpeg", "-y", "-i", tmp_wav,
                "-codec:a", "libmp3lame", "-b:a", "192k",
                tmp_out
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if result.returncode != 0 or not os.path.exists(tmp_out) \
                    or os.path.getsize(tmp_out) == 0:
                print(f"  Soundboard: ffmpeg error: {result.stderr[:200]}")
                return False
            os.replace(tmp_out, str(out))
            tmp_out = ""  # consumed by os.replace
        except Exception as e:
            print(f"  Soundboard: MP3 publish error: {e}")
            return False
        finally:
            if tmp_out:
                try:
                    os.unlink(tmp_out)
                except Exception:
                    pass
            try:
                os.unlink(tmp_wav)
            except Exception:
                pass
        return True
    def publish_clip(self, custom_name: str = "", overwrite: bool = False) -> Optional[str]:
        """Export the current trimmed clip as MP3 to ~/Music/Soundboard REC/.

        Args:
            custom_name: User-specified filename (without extension). If empty,
                        uses channel_YYYY-MM-DD_HH-MM-SS.mp3.
            overwrite:   When False (default) a name collision aborts the save
                        instead of replacing the existing file. Callers should
                        first use resolve_publish_name() to detect collisions.
        Returns the path to the MP3 file, or None on failure/conflict.
        The published clip is stored as _last_published for slot assignment.
        """
        clip = self.get_current_clip()
        if not clip:
            return None

        # Ensure the target folder exists
        folder = self._publish_dir()
        folder.mkdir(parents=True, exist_ok=True)

        info = self.resolve_publish_name(custom_name)
        if not info["available"]:
            return None
        mp3_name = info["name"]
        mp3_path = folder / mp3_name

        # Refuse to clobber unless the caller explicitly asked to overwrite.
        if mp3_path.exists() and not overwrite:
            with self._lock:
                self._last_publish_conflict = dict(info)
            print(f"  Soundboard: publish blocked — '{mp3_name}' already exists "
                  f"(suggest '{info['suggestion']}')")
            return None

        if not self._encode_clip_mp3(clip, mp3_path):
            return None

        with self._lock:
            self._last_publish_conflict = {}
            self._last_published_path = str(mp3_path)
            self._last_published_name = Path(mp3_path).stem
        print(f"  Soundboard: published {mp3_path}")
        return str(mp3_path)

    def get_last_conflict(self) -> dict:
        """Return the most recent blocked-save info ({"name":..., "suggestion":...})."""
        with self._lock:
            return dict(self._last_publish_conflict)

    def get_last_published(self) -> dict:
        """Return info about the last published clip for slot assignment."""
        with self._lock:
            return {
                "path": self._last_published_path,
                "name": self._last_published_name,
                "available": bool(self._last_published_path),
            }

    def assign_published_clip(self, page: int, index: int) -> bool:
        """Assign the last published MP3 to a soundboard slot.

        Returns True on success.
        """
        if not self._last_published_path:
            return False
        if not Path(self._last_published_path).exists():
            return False
        self.assign_sound(page, index, self._last_published_path, self._last_published_name)
        print(f"  Soundboard: assigned '{self._last_published_name}' to page {page} slot {index}")
        return True

    def clear_published(self):
        """Clear the last published clip (cancel assignment mode)."""
        with self._lock:
            self._last_published_path = ""
            self._last_published_name = ""

    # ─── Output Target ───

    def set_output_target(self, target: str):
        """Set the output bus. Only Aux or Stream; anything else → Stream."""
        target = str(target or "")
        with self._lock:
            self.output_target = target if target in (AUX_BUS, STREAM_SINK) else STREAM_SINK
            self._save_config()

    def get_output_target(self) -> str:
        with self._lock:
            return self.output_target

    def set_main_mix(self, enabled: bool):
        """Toggle the independent Main-mix add (only audible on Stream)."""
        with self._lock:
            self.main_mix = bool(enabled)
            self._save_config()

    def get_main_mix(self) -> bool:
        with self._lock:
            return bool(self.main_mix)

    # ─── Sound folder + browser scan (SPEC §2.1–5) ───

    def get_sound_folder(self) -> str:
        """Return the configured sound folder, creating it if missing."""
        with self._lock:
            path = Path(self.sound_folder).expanduser()
        if not path.is_absolute():
            path = Path.home() / path
        try:
            path.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            print(f"  Soundboard: could not create sound folder '{path}': {e}")
        with self._lock:
            self.sound_folder = str(path)
            return self.sound_folder

    def set_sound_folder(self, path: str) -> str:
        """Set the sound folder. Returns the resolved absolute path.

        PF-hardening-2: this folder is the containment ANCHOR for the web API
        (``is_allowed_source_path``), so it must not be repointed at a
        filesystem root or a non-directory, and a missing target is refused
        rather than silently created. A refused write leaves the folder
        unchanged.

        NOTE: a running LAN caller can still choose any *existing* directory
        until PF-hardening-1 lands (localhost-by-default + LAN auth). That
        auth decision is what ultimately makes the anchor trustworthy; this
        guard only removes the root/missing/non-directory footguns.
        """
        raw = str(path or "").strip()
        if not raw:
            return self.get_sound_folder()
        target = Path(raw).expanduser()
        if not target.is_absolute():
            target = Path.home() / target
        target = target.resolve()
        current = self.get_sound_folder()
        # Reject: a filesystem root (parent == self), a path that is not a
        # directory, or a path that does not exist.
        if target.parent == target or not target.is_dir():
            print(f"  Soundboard: refusing sound folder '{target}' "
                  "(root, missing, or not a directory)")
            return current
        with self._lock:
            self.sound_folder = str(target)
            self._save_config()
            return self.sound_folder

    def _clear_missing_slots(self) -> list:
        """Clear every slot whose bound file is gone (SPEC §2.3/§2.4).

        Returns [{"page","index","file"}] for the caller to report. Saves
        the config once when anything changed.
        """
        with self._lock:
            cleared: list = []
            doomed: list = []
            for page_idx, page in enumerate(self.pages):
                for slot_idx, slot in enumerate(page):
                    if not slot.file_path:
                        continue
                    if not Path(slot.file_path).is_file():
                        cleared.append({
                            "page": page_idx,
                            "index": slot_idx,
                            "file": slot.file_path,
                        })
                        if slot._procs:
                            doomed.extend(slot._procs)
                            slot._procs.clear()
                            self._playing_dirty = True
                        slot.file_path = ""
                        slot.name = ""
            if cleared:
                self._save_config()
                print(f"  Soundboard: cleared {len(cleared)} slot(s) with missing files")
        _terminate_procs(doomed)
        return cleared

    def scan_sound_folder(self) -> dict:
        """Recursively scan the sound folder, grouped by relative folder.

        Shape: {"folders":[{"name","path","files":[{"name","file"}]}],
                "cleared":[{"page","index","file"}]}

        The root is its own group (named after the folder itself), then
        subfolders alphabetically; files alphabetical within a group. Also
        auto-clears slots whose files disappeared. No-op safe when the
        folder cannot be read.
        """
        root = Path(self.get_sound_folder())
        cleared = self._clear_missing_slots()

        # Recursive walk; group every file by its relative parent folder.
        # os.walk lets an unreadable subfolder fail alone instead of aborting
        # the whole scan.
        groups: dict = {}
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                (d for d in dirnames if not d.startswith(".")),
                key=str.lower,
            )
            directory = Path(dirpath)
            for filename in filenames:
                if filename.startswith(".") or filename in SCRATCH_FILES:
                    continue
                entry = directory / filename
                if entry.suffix.lower() not in AUDIO_EXTS:
                    continue
                if not entry.is_file():
                    continue
                rel_parent = directory.relative_to(root)
                groups.setdefault(rel_parent, []).append(
                    {"name": entry.stem, "file": str(entry)}
                )

        # Root group first, then subfolders alphabetically by folder name
        # (relative path breaks name ties deterministically).
        rels = sorted(
            groups.keys(),
            key=lambda p: (str(p) != ".", p.name.lower(), str(p).lower()),
        )
        folders: list = []
        for rel in rels:
            directory = root if str(rel) == "." else root / rel
            folders.append({
                "name": directory.name,
                "path": str(directory),
                "files": sorted(groups[rel], key=lambda f: f["name"].lower()),
            })
        if not folders:
            folders.append({"name": root.name, "path": str(root), "files": []})

        return {"folders": folders, "cleared": cleared}

    # ─── Browser preview (SPEC §3.2) ───

    def preview_sound(self, file: str) -> bool:
        """Play a browser file through the CURRENT output targets + master vol.

        Own child list (_preview_procs) so a preview never fights slot
        playback; a new preview replaces the previous one.
        """
        if not file or not Path(file).is_file():
            return False
        self.stop_preview()
        with self._lock:
            self._reap_locked()
            master = max(0.0, min(1.0, self.master_volume))
            procs: list = []
            for target in self._get_playback_targets():
                try:
                    proc = subprocess.Popen(
                        ["pw-play", file, "--target", target,
                         "--volume", str(master)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    procs.append(proc)
                except Exception as e:
                    print(f"  Soundboard: preview error ({target}): {e}")
            self._preview_procs = procs
            self._playing_dirty = True
        return bool(procs)

    def stop_preview(self):
        """Stop browser preview playback.

        PF-hardening-4: handles are snapshotted + cleared under self._lock; the
        blocking terminate/wait runs after the lock is released.
        """
        with self._lock:
            procs = list(getattr(self, "_preview_procs", []))
            self._preview_procs = []
            self._playing_dirty = True
        _terminate_procs(procs)

    def is_previewing(self) -> bool:
        with self._lock:
            self._reap_locked()
            return any(p.poll() is None for p in getattr(self, "_preview_procs", []))

    def get_playing_slots(self) -> list:
        """Slots whose playback children are still alive ([{page,index}])."""
        with self._lock:
            self._reap_locked()
            playing: list = []
            for page_idx, page in enumerate(self.pages):
                for slot_idx, slot in enumerate(page):
                    if slot._procs and any(p.poll() is None for p in slot._procs):
                        playing.append({"page": page_idx, "index": slot_idx})
            return playing

    def playing_state(self, force: bool = True) -> dict:
        """Push payload for the aurora (SPEC §3.2).

        ``force=True`` (the default, so every API read is fresh) always
        recomputes. The web push loop calls ``force=False`` so an idle session
        reuses the last computed list instead of walking every slot + calling
        ``poll()`` at 30 fps (PF-perf-10); any play/stop marks it dirty and the
        forced ~1 s safety tick still notices a clip that ended on its own.
        """
        with self._lock:
            if not force and not self._playing_dirty and self._last_playing_state is not None:
                return self._last_playing_state
            state = {"playing": self.get_playing_slots(),
                     "preview": self.is_previewing()}
            self._playing_dirty = False
            self._last_playing_state = state
            return state

    def is_recording_enabled(self) -> bool:
        """Whether soundboard recording is enabled (persisted flag).

        Restored 2026-10-19: a bulk edit to this file accidentally dropped this
        2-line method while inserting scan_sound_folder(), so main.py's
        isRecordingEnabled slot raised AttributeError and GET
        /api/soundboard/recording returned 500.
        """
        with self._lock:
            return self.recording_enabled

    def set_recording_enabled(self, enabled: bool):
        """Toggle recording on/off. Starts/stops all channel recorders."""
        with self._lock:
            self.recording_enabled = enabled
            self._save_config()
        if enabled:
            print(f"  Soundboard: recording enabled")
        else:
            print(f"  Soundboard: recording disabled")
            # stop_all_recording() takes the lock itself and does its blocking
            # recorder.stop() calls outside it — do not call it under the lock.
            self.stop_all_recording()

    # ─── Lifecycle ───

    def cleanup(self):
        """Stop all playback and recording."""
        for page in range(len(self.pages)):
            for i in range(self.SLOTS_PER_TAB):
                self.stop_playback(page, i)
        self.stop_preview()
        self.stop_clip_preview()
        self.stop_all_recording()
        # Remove transient scratch WAVs so they don't litter the config dir
        for scratch in ("_preview.wav", "_publish.wav"):
            try:
                (self._config_dir / scratch).unlink()
            except FileNotFoundError:
                pass
            except Exception:
                pass
