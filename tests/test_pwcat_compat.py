"""pw-cat compatibility: WAV-header stripping on PipeWire < 1.2.

pw-cat only gained `--raw` in PipeWire 1.2. On older versions (Ubuntu 24.04
ships 1.0.5) recording to stdout emits a RIFF/WAVE header, so the first block a
reader sees is ASCII "RIFF....WAVEfmt" reinterpreted as float32 — full-scale
garbage. These tests pin the strip logic; they need no PipeWire daemon.
"""
from __future__ import annotations

import numpy as np

from pulseforge.backend import pwcat


def _wav_header(channels=2, rate=48000, bits=32, data_len=0) -> bytes:
    """A minimal RIFF/WAVE header with an fmt and datachunk."""
    block_align = channels * bits // 8
    byte_rate = rate * block_align
    fmt = (b"fmt " + (16).to_bytes(4, "little")
           + (3).to_bytes(2, "little")          # WAVE_FORMAT_IEEE_FLOAT
           + channels.to_bytes(2, "little")
           + rate.to_bytes(4, "little")
           + byte_rate.to_bytes(4, "little")
           + block_align.to_bytes(2, "little")
           + bits.to_bytes(2, "little"))
    data = b"data" + data_len.to_bytes(4, "little")
    body = b"WAVE" + fmt + data
    return b"RIFF" + len(body).to_bytes(4, "little") + body


def test_wav_header_len_finds_data_chunk():
    hdr = _wav_header()
    assert pwcat.wav_header_len(hdr) == len(hdr)


def test_wav_header_len_returns_zero_for_raw_audio():
    # float32 audio whose first bytes are not RIFF
    raw = np.zeros(64, dtype=np.float32).tobytes()
    assert pwcat.wav_header_len(raw) == 0


def test_wav_header_len_negative_when_incomplete():
    hdr = _wav_header()
    assert pwcat.wav_header_len(hdr[:10]) == -1
    # Cut inside the fmt chunk: still unresolved.
    assert pwcat.wav_header_len(hdr[:20]) == -1


def test_stripper_removes_header_when_it_arrives_in_one_block():
    hdr = _wav_header()
    audio = np.arange(16, dtype=np.float32).tobytes()
    s = pwcat.HeaderStripper()
    out = s.feed(hdr + audio)
    assert out == audio
    assert not s.pending


def test_stripper_handles_header_split_across_blocks():
    hdr = _wav_header()
    audio = np.arange(16, dtype=np.float32).tobytes()
    s = pwcat.HeaderStripper()
    # First read: only part of the header -> nothing yet.
    first = s.feed(hdr[:10])
    assert first == b""
    assert s.pending
    # Second read completes the header and carries audio.
    rest = s.feed(hdr[10:] + audio)
    assert rest == audio
    assert not s.pending


def test_stripper_is_noop_on_raw_stream():
    audio = np.arange(32, dtype=np.float32).tobytes()
    s = pwcat.HeaderStripper()
    assert s.feed(audio) == audio
    assert not s.pending
    # And keeps passing data through untouched afterwards.
    more = np.arange(8, dtype=np.float32).tobytes()
    assert s.feed(more) == more


def test_stripped_audio_decodes_to_finite_float32():
    """The whole point: after stripping we must get real audio, not RIFF ASCII."""
    tone = (0.25 * np.sin(np.linspace(0, 2 * np.pi, 480))).astype(np.float32)
    stream = _wav_header() + tone.tobytes()
    s = pwcat.HeaderStripper()
    out = s.feed(stream)
    block = np.frombuffer(out, dtype=np.float32)
    assert block.size == 480
    assert np.all(np.isfinite(block))
    assert float(np.max(np.abs(block))) <= 0.26
