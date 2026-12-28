"""A stereo microphone is useful only when one side clearly dominates."""
import struct
import wave

import pytest

from core import media_audio


def record(path, frames, channels=2, width=2):
    with wave.open(str(path), "wb") as f:
        f.setparams((channels, width, 1000, 0, "NONE", ""))
        f.writeframes(b"".join(struct.pack("<hh", *frame) for frame in frames))


def test_channel_sides(tmp_path):
    path = tmp_path / "می‌گوید.wav"
    frames = [(-32768, 8192), (0, -164), (0, 163), (1000, 800), (1000, 251),
              (0, 0), (300, -300), (-300, 300), (1000, -250)]
    record(path, frames)
    cues = [dict(start=i/1000, end=(i+1)/1000) for i in range(len(frames))]
    assert media_audio.channel_sides(str(path), cues, lambda: False) == [
        0, 1, None, None, None, None, None, None, 0]
    assert media_audio.channel_sides(str(path), [dict(start=.0001, end=.0011)], lambda: False) == [1]
    assert media_audio.channel_sides(str(path), cues, lambda: True) == []


@pytest.mark.parametrize("bad", ["mono", "width", "overlap", "past", "nan", "truncated", "frame", "negative", "zero"])
def test_invalid(tmp_path, bad):
    path = tmp_path / "test.wav"
    record(path, [(1000, 0)] * 50000, 1 if bad == "mono" else 2, 1 if bad == "width" else 2)
    if bad == "truncated":
        path.write_bytes(path.read_bytes()[:-1])
    if bad == "frame":
        path.write_bytes(path.read_bytes()[:-4])
    cues = [dict(start=0, end=1), dict(start={"overlap": .9, "negative": -1, "zero": 3,
                                            "nan": float("nan")}.get(bad, 2), end=51 if bad == "past" else 3)]
    assert media_audio.channel_sides(str(path), cues, lambda: False) == []


def test_stream_across_blocks(tmp_path):
    path = tmp_path / "test.wav"
    record(path, [(0, 1000)] * 50000 + [(1000, 0)] * 50000)
    cues = [dict(start=1, end=49), dict(start=49, end=51), dict(start=51, end=100)]
    assert media_audio.channel_sides(str(path), cues, lambda: False) == [1, None, 0]


def test_exact_frame_edge(tmp_path):
    path = tmp_path / "edge.wav"
    record(path, [(1000, 0)] * 2007)
    assert media_audio.channel_sides(str(path), [dict(start=0, end=2.007)], lambda: False) == [0]


def test_not_sixteen_bits(tmp_path):
    path = tmp_path / "format.wav"
    record(path, [(1000, 0)] * 8)
    raw = bytearray(path.read_bytes())
    raw[34] = 12
    path.write_bytes(raw)
    assert media_audio.channel_sides(str(path), [dict(start=0, end=.008)], lambda: False) == []
