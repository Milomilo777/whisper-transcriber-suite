"""One whisper.cpp line that ends before it starts must not cost the whole transcript."""
from __future__ import annotations

from types import SimpleNamespace as Segment

import pytest

from core import transcriber as tr
from core.backends import whisper_cpp as wc


def _decode(monkeypatch, segments, duration=20.0):
    monkeypatch.setattr(wc, "_decode_audio", lambda _path: object())
    backend = wc.WhisperCppBackend()
    backend._model = Segment(transcribe=lambda _audio, **_kwargs: iter(segments))
    backend._ready = True
    return backend.transcribe_to_segments("talk.wav", language="en", duration=duration)[0]


@pytest.mark.parametrize("shape", ["ticks", "seconds"])
def test_a_reversed_line_keeps_its_text_and_its_neighbours(monkeypatch, shape):
    clocks = [(0, 200), (200, 199), (250, 400)]
    lines = [Segment(t0=a, t1=b, text=f"line {n}") if shape == "ticks"
             else Segment(start=a / 100, end=b / 100, text=f"line {n}") for n, (a, b) in enumerate(clocks)]
    rows = _decode(monkeypatch, lines)
    assert [(r["start"], r["end"], r["text"]) for r in rows] == [
        (0.0, 2.0, "line 0"), (2.0, 2.5, "line 1"), (2.5, 4.0, "line 2")]
    assert [r["text"] for r in tr._segments_for_writer(rows, 20.0, "srt")] == ["line 0", "line 1", "line 2"]


@pytest.mark.parametrize("line, duration, expected", [
    ((5.0, 4.0), 20.0, (5.0, 6.0)),
    ((5.0, 4.0), 0.0, (5.0, 6.0)),      # the length of the audio is unknown
    ((19.5, 19.4), 20.0, (19.5, 20.0)),
    ((20.02, 19.9), 20.0, (19.9, 20.0)),  # only the end lies inside the audio
])
def test_the_new_end_stays_inside_the_audio(monkeypatch, line, duration, expected):
    row, = _decode(monkeypatch, [Segment(start=line[0], end=line[1], text="last")], duration)
    assert (row["start"], row["end"]) == pytest.approx(expected)
    if duration:
        assert tr._segments_for_writer([row], duration, "srt")[0]["text"] == "last"


def test_valid_and_unusable_clocks_are_passed_on(monkeypatch):
    lines = [Segment(start=1.0, end=1.0, text="a"), Segment(start=float("nan"), end=3.0, text="b")]
    rows = _decode(monkeypatch, lines)
    assert (rows[0]["start"], rows[0]["end"]) == (1.0, 1.0)
    with pytest.raises(tr._TimingBoundsError):
        tr._segments_for_writer(rows, 20.0, "srt")
