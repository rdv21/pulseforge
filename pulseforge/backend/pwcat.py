"""pw-cat compatibility for unframed stdout.

`pw-cat --raw` (and `--container raw`) only exist from PipeWire 1.2 on. On
older PipeWire — Ubuntu 24.04 ships 1.0.5 — pw-cat has NO way to disable
container framing: recording to stdout ("-") emits a RIFF/WAVE header first.

Two failure modes follow, and both were observed live on Ubuntu 24.04:

  * Passing `--raw` there is fatal: the option is unrecognised, pw-cat exits
    immediately ("capture retry failed: pw-cat: unrecognized option '--raw'")
    and the mic chain never starts.
  * Passing nothing is silent corruption: the first block read is ASCII
    "RIFF....WAVEfmt" reinterpreted as float32 — full-scale garbage static on
    the mic output, which also poisons the denoiser's recurrent state.

This module centralises the detection and the header strip so every pw-cat
reader (mic chain, VU meters, channel recorders) behaves the same way.
"""
from typing import Optional

import subprocess

_RAW_SUPPORTED: Optional[bool] = None


def supports_raw() -> bool:
    """True when pw-cat accepts --raw (PipeWire >= 1.2). Detected once, cached."""
    global _RAW_SUPPORTED
    if _RAW_SUPPORTED is None:
        try:
            res = subprocess.run(["pw-cat", "--help"], capture_output=True,
                                 text=True, timeout=5)
            _RAW_SUPPORTED = "--raw" in (res.stdout or "") + (res.stderr or "")
        except Exception:
            _RAW_SUPPORTED = False
    return bool(_RAW_SUPPORTED)


def raw_flags() -> list:
    """Flags that request unframed stdout — [] on old PipeWire."""
    return ["--raw"] if supports_raw() else []


def wav_header_len(head: bytes) -> int:
    """Length of a leading RIFF/WAVE header in ``head``.

    Returns:
      0   — not a WAV stream (already raw): nothing to strip
      >0  — number of leading bytes belonging to the header
      -1  — header not fully received yet; caller should read more and retry
    """
    # Distinguish "not RIFF at all" (raw audio) from "RIFF but truncated".
    if not b"RIFF".startswith(head[:4]) and head[:4] != b"RIFF":
        return 0
    if len(head) < 12:
        return -1  # a RIFF magic that is still arriving
    if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return 0  # RIFF of some other form — treat as not-our-header
    pos = 12
    while pos + 8 <= len(head):
        chunk_id = head[pos:pos + 4]
        size = int.from_bytes(head[pos + 4:pos + 8], "little")
        if chunk_id == b"data":
            return pos + 8
        pos += 8 + size + (size & 1)  # chunks are word-aligned
    return -1


class HeaderStripper:
    """Consume a leading WAV header from a pw-cat stdout stream.

    Feed each block to :meth:`feed`; it returns the audio bytes with any header
    removed. A no-op on a raw stream. Stateful because the header can straddle
    the first two reads.
    """

    def __init__(self):
        self._skip: Optional[int] = None  # None = header not yet resolved
        self._pending = b""               # bytes held while the header arrives

    def feed(self, data: bytes) -> bytes:
        if self._skip is None:
            buf = self._pending + data
            n = wav_header_len(buf)
            if n < 0:
                # Header still incomplete: hold everything and wait.
                self._pending = buf
                return b""
            self._skip = n
            self._pending = b""
            data = buf
        if self._skip:
            drop = min(self._skip, len(data))
            data = data[drop:]
            self._skip -= drop
        return data

    @property
    def pending(self) -> bool:
        """True while the header has not been fully consumed."""
        return self._skip is None or self._skip > 0
