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
import subprocess
import threading
import time
import wave
import json
import os
import tempfile
import numpy as np
from pathlib import Path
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
                    "--container", "raw",
                    "--latency", "480",
                    "-P", f"application.name={app_tag}",
                    "-P", f"node.name={app_tag}",
                    "-",  # stdout
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )

            # Wait for pw-cat to create its source-output, then redirect
            time.sleep(0.5)
            if not self._redirect_to_monitor(target, app_tag):
                # Retry a few times
                for _ in range(5):
                    time.sleep(0.3)
                    if self._redirect_to_monitor(target, app_tag):
                        break
                else:
                    print(f"  ChannelRecorder[{self.channel}]: failed to redirect to {target}")

            chunk_size = 480 * self.channels * 4  # 480 frames * Nch * 4 bytes (float32)
            while self._running and self._proc.poll() is None:
                data = self._proc.stdout.read(chunk_size)
                if not data:
                    break
                with self._lock:
                    self._write_bytes(data)
        except Exception as e:
            print(f"  ChannelRecorder[{self.channel}]: capture error: {e}")
        finally:
            self._running = False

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
        """
        samples = self._snapshot()
        if samples is None or len(samples) == 0:
            return []
        ch = self.channels
        usable = (len(samples) // ch) * ch
        samples = samples[:usable].reshape(-1, ch)
        mono = samples.mean(axis=1) if ch > 1 else samples
        # Vectorized peak/RMS per bucket — no Python per-block loop.
        chunk = max(1, len(mono) // num_peaks)
        nblocks = len(mono) // chunk
        if nblocks < 1:
            return []
        trimmed = mono[:nblocks * chunk].reshape(nblocks, chunk)
        peaks = np.abs(trimmed).max(axis=1)
        rms = np.sqrt((trimmed.astype(np.float32) ** 2).mean(axis=1))
        return [{"peak": float(p), "rms": float(r)}
                for p, r in zip(peaks, rms)]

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

    def __init__(self, config_dir: Path):
        self._config_dir = config_dir / "soundboard"
        self._config_dir.mkdir(parents=True, exist_ok=True)
        self._config_file = self._config_dir / "soundboard.json"

        # N tabs × 9 slots (3x3 per tab). Minimum 3 tabs; grown by add_tab().
        self.pages: list[list[SoundSlot]] = [
            [SoundSlot() for _ in range(self.SLOTS_PER_TAB)] for _ in range(self.MIN_TABS)
        ]
        self.tab_names: list[str] = [f"Tab {i + 1}" for i in range(self.MIN_TABS)]
        self.current_page = 0
        self.last_active_tab = 0
        self.delete_confirm_disabled = False

        # Output target for soundboard playback (default: main mix)
        self.output_target: str = "pulseforge_gaming"

        # Channel recorders — always running
        self._recorders: dict[str, ChannelRecorder] = {}

        # Current clip being edited
        self._current_clip: Optional[AudioClip] = None

        # Last synchronised multi-channel snapshot (capture_all → publish_mix)
        self._multi_clip: Optional[MultiChannelClip] = None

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
        """Save soundboard config to JSON."""
        data = {
            "recording_enabled": self.recording_enabled,
            "delete_confirm_disabled": self.delete_confirm_disabled,
            "tab_names": list(self.tab_names),
            "last_active_tab": self.last_active_tab,
            "master_volume": self.master_volume,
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

        No backend cap — the UI enforces its own 16-tab display limit.
        """
        self._reap()
        self.pages.append([SoundSlot() for _ in range(self.SLOTS_PER_TAB)])
        self.tab_names.append(self._next_free_tab_name())
        self._save_config()
        return len(self.pages) - 1

    def delete_tab(self, index: int) -> bool:
        """Delete a tab, unbinding its slots.

        Refuses when only MIN_TABS remain, and refuses to delete the active
        (last active) tab. MP3 files on disk are never touched. Any playback
        belonging to the tab is stopped first.
        """
        if not (0 <= index < len(self.pages)):
            return False
        if len(self.pages) <= self.MIN_TABS:
            return False
        if index == self.last_active_tab:
            return False
        for slot_idx in range(self.SLOTS_PER_TAB):
            self.stop_playback(index, slot_idx)
        del self.pages[index]
        del self.tab_names[index]
        if self.last_active_tab > index:
            self.last_active_tab -= 1
        self.current_page = self.last_active_tab
        self._save_config()
        return True

    def rename_tab(self, index: int, name: str) -> str:
        """Rename a tab. Returns the final (de-duplicated) name.

        Empty input falls back to 'Tab <n>'. Names are capped at
        MAX_TAB_NAME_LEN and silently de-duplicated.
        """
        if not (0 <= index < len(self.pages)):
            return ""
        clean = (name or "").strip()[: self.MAX_TAB_NAME_LEN]
        if not clean:
            clean = f"Tab {index + 1}"
        final = self._dedupe_tab_name(clean, exclude_index=index)
        self.tab_names[index] = final
        self._save_config()
        return final

    def get_tab_names(self) -> list:
        return list(self.tab_names)

    def get_tab_count(self) -> int:
        return len(self.pages)

    def set_last_active_tab(self, index: int):
        if 0 <= index < len(self.pages):
            self.last_active_tab = index
            self.current_page = index
            self._save_config()

    def get_last_active_tab(self) -> int:
        if 0 <= self.last_active_tab < len(self.pages):
            return self.last_active_tab
        return 0

    def tab_has_sounds(self, index: int) -> bool:
        if not (0 <= index < len(self.pages)):
            return False
        return any(slot.file_path for slot in self.pages[index])

    def get_delete_confirm_disabled(self) -> bool:
        return self.delete_confirm_disabled

    def set_delete_confirm_disabled(self, disabled: bool):
        self.delete_confirm_disabled = bool(disabled)
        self._save_config()

    def get_slot(self, page: int, index: int) -> Optional[SoundSlot]:
        if 0 <= page < len(self.pages) and 0 <= index < self.SLOTS_PER_TAB:
            return self.pages[page][index]
        return None

    def assign_sound(self, page: int, index: int, file_path: str, name: str = ""):
        """Bind a sound file to a slot."""
        slot = self.get_slot(page, index)
        if slot:
            slot.file_path = file_path
            slot.name = name or Path(file_path).stem
            self._save_config()

    def clear_slot(self, page: int, index: int):
        """Remove a sound from a slot."""
        slot = self.get_slot(page, index)
        if slot:
            self.stop_playback(page, index)
            slot.file_path = ""
            slot.name = ""
            self._save_config()

    # ─── Playback ───

    _DUAL_OUTPUT_TARGETS = {"pulseforge_gaming"}

    def _get_playback_targets(self) -> list:
        """Determine which PipeWire sinks to play to based on output_target."""
        if self.output_target in self._DUAL_OUTPUT_TARGETS:
            return ["pulseforge_gaming", "pulseforge_stream"]
        return [self.output_target]

    def _reap(self):
        """Reap exited pw-play children so they don't linger as zombies.

        Popen.poll() calls waitpid(WNOHANG), which reaps the child. Without
        this, a sound that finishes on its own leaves a defunct process behind.
        """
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

    def play_sound(self, page: int, index: int):
        """Play the sound assigned to a slot, routed to the output target(s)."""
        slot = self.get_slot(page, index)
        if not slot or not slot.is_assigned:
            return
        self._reap()
        self.stop_playback(page, index)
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

    def stop_playback(self, page: int, index: int):
        """Stop playback of a slot."""
        slot = self.get_slot(page, index)
        if slot and slot._procs:
            for proc in slot._procs:
                try:
                    proc.terminate()
                    proc.wait(timeout=1)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            slot._procs.clear()

    def is_playing(self, page: int, index: int) -> bool:
        self._reap()
        slot = self.get_slot(page, index)
        if slot and slot._procs:
            return any(p.poll() is None for p in slot._procs)
        return False

    def stop_all_sounds(self) -> int:
        """Stop playback of every soundboard slot. Returns the number stopped.

        Used by the /api/soundboard/stop-all route (there is no QML slot for
        this yet). Saves a running process walk by only touching slots that
        actually hold a live handle.
        """
        stopped = 0
        for page_idx, page in enumerate(self.pages):
            for slot_idx, slot in enumerate(page):
                if slot._procs:
                    self.stop_playback(page_idx, slot_idx)
                    stopped += 1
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
        import threading
        def _start_channel(ch, source_name, channels, delay):
            time.sleep(delay)
            if ch not in self._recorders or not self._recorders[ch].is_running:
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
        """Stop all channel recordings."""
        for channel in list(self._recorders.keys()):
            self._recorders[channel].stop()
            print(f"  Soundboard: recording stopped for '{channel}'")
        self._recorders.clear()

    def get_recording_channels(self) -> list:
        """Return list of currently recording channel names."""
        return [ch for ch, r in self._recorders.items() if r.is_running]

    def is_channel_recording(self, channel: str) -> bool:
        rec = self._recorders.get(channel)
        return rec is not None and rec.is_running

    def get_waveform(self, channel: str, num_peaks: int = 200) -> list:
        """Get waveform peaks for a channel's current buffer."""
        recorder = self._recorders.get(channel)
        if not recorder:
            return []
        return recorder.get_waveform(num_peaks)

    # ─── Clip Capture & Editing ───

    def capture_clip(self, channel: str, duration: float = None) -> Optional[AudioClip]:
        """Capture a clip from the ring buffer for editing.

        Takes a snapshot of the last 15 seconds (or specified duration).
        """
        recorder = self._recorders.get(channel)
        if not recorder:
            print(f"  Soundboard: no recorder for channel '{channel}'")
            return None
        self._current_clip = recorder.get_clip(duration)
        if self._current_clip:
            print(f"  Soundboard: captured {self._current_clip.duration:.1f}s clip from {channel}")
        return self._current_clip

    def get_current_clip(self) -> Optional[AudioClip]:
        """Return the currently captured clip for editing."""
        return self._current_clip

    # ─── Multi-Channel Mix Capture (WP-J) ───

    # Headroom applied to the summed mix before the ±1.0 safety clamp (−3 dB).
    # All recorders share the same rate (48 kHz) and channel layout, so the mix
    # is a plain sample-wise sum. Uncorrelated channels sum well below 0 dBFS;
    # two perfectly correlated channels hit it exactly, and a fixed −3 dB keeps
    # that worst case in range. The final clamp is a safety net for pathological
    # sums, not the primary level control.
    MIX_HEADROOM = 0.7071067811865476

    def capture_all(self) -> Optional[MultiChannelClip]:
        """Freeze a synchronised snapshot of ALL recording channels at one instant.

        Snapshots every live ChannelRecorder ring buffer, then aligns them to
        their common (shortest) length so the tracks stay sample-accurate with
        each other. The result is kept as self._multi_clip for
        get_multi_clip_info() / set_multi_clip_trim() / publish_mix().

        capture_clip() is untouched: this is the multi-channel sibling and does
        not become the single-clip editor state.
        """
        self._reap()
        buffers: dict = {}
        for channel, recorder in list(self._recorders.items()):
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
        self._multi_clip = clip
        print(f"  Soundboard: captured multi-channel snapshot "
              f"({len(buffers)} channels, {clip.duration:.1f}s)")
        return clip

    def get_multi_clip(self) -> Optional[MultiChannelClip]:
        """Return the last capture_all() snapshot (None if there is none)."""
        return self._multi_clip

    def clear_multi_clip(self):
        """Discard the current multi-channel snapshot."""
        self._multi_clip = None

    def set_multi_clip_trim(self, trim_start: float, trim_end: float):
        """Set the shared trim region on the multi-channel snapshot (seconds)."""
        clip = self._multi_clip
        if not clip:
            return
        clip.trim_start = max(0.0, min(float(trim_start), clip.duration))
        clip.trim_end = max(clip.trim_start, min(float(trim_end), clip.duration))

    def set_multi_clip_gain(self, gain: float):
        """Set the editor gain on the multi-channel snapshot (clamped 0.0–2.0)."""
        clip = self._multi_clip
        if not clip:
            return
        clip.gain = max(0.0, min(2.0, float(gain)))

    def get_multi_clip_info(self) -> dict:
        """Return info about the multi-channel snapshot for the UI."""
        clip = self._multi_clip
        if not clip:
            return {
                "available": False, "channels": [], "channel_count": 0,
                "duration": 0.0, "sample_rate": SAMPLE_RATE,
                "trim_start": 0.0, "trim_end": 0.0,
                "trimmed_duration": 0.0, "gain": 1.0,
            }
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
        }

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

        Strategy: plain sample-wise sum of the trimmed regions, scaled by
        MIX_HEADROOM (−3 dB) and then the mix gain, hard-clamped to ±1.0.
        Returns float32 (N, 2), or None when there is no usable snapshot.
        """
        clip = self._multi_clip
        if clip is None:
            return None
        names = [c for c in (channels or clip.channel_list()) if c in clip.buffers]
        if not names:
            return None
        start, end = clip.trimmed_frames
        if end <= start:
            return None

        out = np.zeros((end - start, CHANNELS), dtype=np.float32)
        for name in names:
            segment = self._as_stereo(clip.buffers[name][start:end], CHANNELS)
            out += segment.astype(np.float32, copy=False)

        out *= self.MIX_HEADROOM * float(clip.gain)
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
        """Write an already-mixed float32 array to a 16-bit PCM WAV file."""
        try:
            int_samples = (samples * 32767).clip(-32768, 32767).astype(np.int16)
            with wave.open(output_path, "w") as wf:
                wf.setnchannels(samples.shape[1] if samples.ndim == 2 else 1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(int_samples.tobytes())
            return True
        except Exception as e:
            print(f"  Soundboard: mix WAV export error: {e}")
            return False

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

        names = [c for c in (channels or clip.channel_list()) if c in clip.buffers]
        if not names:
            print("  Soundboard: publish_mix — no channels selected")
            return None

        mix = self.mix_channels(names)
        if mix is None or len(mix) == 0:
            print("  Soundboard: publish_mix — empty mix window")
            return None

        PUBLISH_DIR.mkdir(parents=True, exist_ok=True)
        base = self._sanitize_name(name) if (name and name.strip()) \
            else self._auto_mix_base_name(names)
        ext = "wav"
        out_path = PUBLISH_DIR / f"{base}.{ext}"

        if out_path.exists() and not overwrite:
            suggestion_stem = self._unique_name(base, ext)
            self._last_publish_conflict = {
                "name": out_path.name,
                "stem": base,
                "exists": True,
                "suggestion": f"{suggestion_stem}.{ext}",
                "suggestion_stem": suggestion_stem,
                "dir": str(PUBLISH_DIR),
            }
            print(f"  Soundboard: mix publish blocked — '{out_path.name}' already "
                  f"exists (suggest '{suggestion_stem}.{ext}')")
            return None

        if not self._export_mix_wav(mix, str(out_path), clip.sample_rate):
            return None

        self._last_publish_conflict = {}
        self._last_published_path = str(out_path)
        self._last_published_name = Path(out_path).stem
        print(f"  Soundboard: published mix '{' + '.join(names)}' → {out_path}")
        return str(out_path)

    def get_clip_waveform(self, num_peaks: int = 200) -> list:
        """Return waveform peaks for the current clip."""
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

    def set_clip_trim(self, trim_start: float, trim_end: float):
        """Set the trim region on the current clip (seconds)."""
        clip = self.get_current_clip()
        if not clip:
            return
        clip.trim_start = max(0.0, min(trim_start, clip.duration))
        clip.trim_end = max(clip.trim_start, min(trim_end, clip.duration))

    # ─── Editor Gain (clip level) ───

    def set_clip_gain(self, gain: float):
        """Set the editor gain on the current clip (clamped 0.0–2.0)."""
        clip = self.get_current_clip()
        if not clip:
            return
        clip.gain = max(0.0, min(2.0, float(gain)))

    def get_clip_gain(self) -> float:
        """Return the current clip's editor gain (1.0 if no clip)."""
        clip = self.get_current_clip()
        return float(clip.gain) if clip else 1.0

    def normalize_clip(self) -> float:
        """Set gain so the loudest trimmed peak lands at −1 dBFS.

        Works both directions (boosts quiet clips, quietens hot clips).
        Returns the applied gain. No-op (returns current gain) when there is
        no clip or the trimmed peak is zero.
        """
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
        self.master_volume = max(0.0, min(1.0, float(v)))
        self._save_config()

    def get_master_volume(self) -> float:
        """Return the master soundboard volume (0.0–1.0)."""
        return float(self.master_volume)

    def get_clip_info(self) -> dict:
        """Return info about the current clip for QML."""
        clip = self.get_current_clip()
        if not clip:
            return {
                "available": False, "duration": 0, "channel": "",
                "trim_start": 0, "trim_end": 0, "gain": 1.0,
                "peak": 0.0, "clipping": False, "peak_db": -999.0,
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

    def play_clip_preview(self) -> bool:
        """Play the current trimmed clip via a temp WAV + pw-play."""
        clip = self.get_current_clip()
        if not clip:
            return False
        self.stop_clip_preview()
        tmp_path = str(self._config_dir / "_preview.wav")
        if not self._export_clip_wav(clip, tmp_path):
            return False
        self._clip_procs = []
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
                self._clip_procs.append(proc)
            except Exception as e:
                print(f"  Soundboard: clip preview error ({target}): {e}")
        return bool(self._clip_procs)

    def stop_clip_preview(self):
        """Stop clip preview playback."""
        for proc in getattr(self, '_clip_procs', []):
            try:
                proc.terminate()
                proc.wait(timeout=1)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        self._clip_procs = []

    def is_clip_playing(self) -> bool:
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
        self._current_clip = None

    # ─── Load an existing file into the editor ───

    # Formats the assign dialog accepts — kept in sync with
    # main.py openSoundFileDialog and the QML file filter.
    SUPPORTED_FILE_EXTS = (".mp3", ".wav", ".ogg", ".flac", ".opus")

    def load_sound_file(self, path: str) -> bool:
        """Decode an audio file into the editor as the current clip.

        Uses ffmpeg to decode any supported container to raw float32 PCM
        (stereo, 48 kHz) — no length cap, so multi-minute files load whole.
        Re-uses self._current_clip so every existing editor API (info,
        waveform, trim, preview, publish) works unchanged. Returns True on
        success; on failure the previous clip (if any) is left untouched.
        """
        if not path:
            return False
        try:
            if not os.path.isfile(path):
                return False
            cmd = [
                "ffmpeg", "-v", "error", "-i", path,
                "-f", "f32le", "-acodec", "pcm_f32le",
                "-ac", str(CHANNELS), "-ar", str(SAMPLE_RATE), "-",
            ]
            result = subprocess.run(cmd, capture_output=True)
            if result.returncode != 0 or not result.stdout:
                err = result.stderr.decode("utf-8", "replace")[:200]
                print(f"  Soundboard: load failed for '{Path(path).name}': {err}")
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
            self._current_clip = clip
            print(f"  Soundboard: loaded '{Path(path).name}' ({duration:.1f}s) into editor")
            return True
        except Exception as e:
            print(f"  Soundboard: load file error: {e}")
            return False

    def get_current_source(self) -> str:
        """Return the source file path of the current clip, or '' for a capture."""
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
        # gain-aware; no gain is applied here so overwrite stays consistent
        # with the existing publish_clip export).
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
        if not (PUBLISH_DIR / f"{base}.{ext}").exists():
            return base
        i = 1
        while (PUBLISH_DIR / f"{base} ({i}).{ext}").exists():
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
                "suggestion": "", "suggestion_stem": "", "dir": str(PUBLISH_DIR),
            }
        if custom_name and custom_name.strip():
            base = self._sanitize_name(custom_name)
        else:
            base = self._auto_base_name(clip)
        name = f"{base}.mp3"
        exists = (PUBLISH_DIR / name).exists()
        suggestion_stem = self._unique_name(base, "mp3") if exists else base
        return {
            "available": True,
            "name": name,
            "stem": base,
            "exists": exists,
            "suggestion": f"{suggestion_stem}.mp3",
            "suggestion_stem": suggestion_stem,
            "dir": str(PUBLISH_DIR),
        }

    def _encode_clip_mp3(self, clip: "AudioClip", mp3_path: Path) -> bool:
        """Render the trimmed clip to an MP3 file at mp3_path. Returns success."""
        tmp_wav = str(self._config_dir / "_publish.wav")
        if not self._export_clip_wav(clip, tmp_wav):
            return False
        try:
            cmd = [
                "ffmpeg", "-y", "-i", tmp_wav,
                "-codec:a", "libmp3lame", "-b:a", "192k",
                str(mp3_path)
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
            if result.returncode != 0:
                print(f"  Soundboard: ffmpeg error: {result.stderr[:200]}")
                return False
        except Exception as e:
            print(f"  Soundboard: MP3 publish error: {e}")
            return False
        finally:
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

        # Ensure publish directory exists
        PUBLISH_DIR.mkdir(parents=True, exist_ok=True)

        info = self.resolve_publish_name(custom_name)
        if not info["available"]:
            return None
        mp3_name = info["name"]
        mp3_path = PUBLISH_DIR / mp3_name

        # Refuse to clobber unless the caller explicitly asked to overwrite.
        if mp3_path.exists() and not overwrite:
            self._last_publish_conflict = dict(info)
            print(f"  Soundboard: publish blocked — '{mp3_name}' already exists "
                  f"(suggest '{info['suggestion']}')")
            return None

        if not self._encode_clip_mp3(clip, mp3_path):
            return None

        self._last_publish_conflict = {}
        self._last_published_path = str(mp3_path)
        self._last_published_name = Path(mp3_path).stem
        print(f"  Soundboard: published {mp3_path}")
        return str(mp3_path)

    def get_last_conflict(self) -> dict:
        """Return the most recent blocked-save info ({"name":..., "suggestion":...})."""
        return dict(self._last_publish_conflict)

    def get_last_published(self) -> dict:
        """Return info about the last published clip for slot assignment."""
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
        self._last_published_path = ""
        self._last_published_name = ""

    # ─── Output Target ───

    def set_output_target(self, target: str):
        self.output_target = target

    def is_recording_enabled(self) -> bool:
        return self.recording_enabled

    def set_recording_enabled(self, enabled: bool):
        """Toggle recording on/off. Starts/stops all channel recorders."""
        self.recording_enabled = enabled
        self._save_config()
        if enabled:
            print(f"  Soundboard: recording enabled")
        else:
            print(f"  Soundboard: recording disabled")
            self.stop_all_recording()

    def get_output_target(self) -> str:
        return self.output_target

    # ─── Lifecycle ───

    def cleanup(self):
        """Stop all playback and recording."""
        for page in range(len(self.pages)):
            for i in range(self.SLOTS_PER_TAB):
                self.stop_playback(page, i)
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
