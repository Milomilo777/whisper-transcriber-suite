"""Exact sample ties in the lazy faster-whisper restore path."""
from types import SimpleNamespace

import pytest

from core import vad_window

fw = pytest.importorskip("faster_whisper.transcribe")
pytestmark = pytest.mark.skipif(
    pytest.importorskip("faster_whisper").__version__ != "1.2.1", reason="1.2.1 timestamp adapter",
)
RATE = 16000
CUT = 256960
CHUNKS = [dict(start=0, end=CUT), dict(start=16000000, end=16016000)]


def restore(a, b, words=None, pad=0):
    cue = SimpleNamespace(start=a / RATE, end=b / RATE, words=words)
    with vad_window.clamp_vad_cue_bounds(pad):
        stream = fw.restore_speech_timestamps(iter([cue]), CHUNKS, RATE)
    return next(stream)


@pytest.mark.parametrize("pad", [0, 400])
def test_exact_start_reopens_on_right(pad):
    for _ in range(2):
        cue = restore(CUT, CUT + 1600, pad=pad)
        assert (cue.start, cue.end, cue.words) == (1000., 1000.1, None)


def test_end_left_start_right_and_point_cue():
    assert restore(0, CUT, []).end == 16.06
    assert restore(0, CUT + 1).end == 1000.
    assert restore(CUT - 1, CUT).start == 16.06
    assert restore(CUT + 1, CUT + RATE).end == 1001.
    point = restore(CUT, CUT)
    assert point.start == point.end == 1000.


@pytest.mark.parametrize("text", ["می‌گوید", "يقول", "说", "พูด", "nói", "says"])
def test_word_midpoint_at_cut(text):
    word = fw.Word(16.05, 16.07, text, .9)
    cue = restore(0, CUT + RATE, [word])
    assert (cue.start, cue.end, cue.words[0].word) == (999.99, 1000.01, text)


def test_cancelled_restore_does_not_leak_scope():
    def cancelled():
        raise InterruptedError
        yield

    with vad_window.clamp_vad_cue_bounds(0):
        stream = fw.restore_speech_timestamps(cancelled(), CHUNKS, RATE)
    with pytest.raises(InterruptedError):
        next(stream)
    assert vad_window._CUE_PAD_MS.get() is None
    assert restore(CUT, CUT + 100).start == 1000.


def test_unknown_restore_delegates(monkeypatch):
    def foreign(segments, speech_chunks, sampling_rate, future=None):
        return iter(segments)

    monkeypatch.setattr(fw, "restore_speech_timestamps", foreign)
    assert restore(CUT, CUT + 100).start == 16.06
    assert fw.restore_speech_timestamps is foreign


@pytest.mark.parametrize("changed", ["version", "map"])
def test_unknown_wheel_with_padding(monkeypatch, changed):
    import faster_whisper

    def foreign(segments, speech_chunks, sampling_rate):
        return iter(segments)

    monkeypatch.setattr(fw, "restore_speech_timestamps", foreign)
    if changed == "version":
        monkeypatch.setattr(faster_whisper, "__version__", "9.0")
    else:
        monkeypatch.setattr(fw, "SpeechTimestampsMap", lambda chunks, rate, future: None)
    assert restore(0, CUT + 1600, pad=400).end == (CUT + 1600) / RATE


def test_padding_uses_the_same_sample_as_restore(monkeypatch):
    monkeypatch.setitem(CHUNKS[0], "end", 32000)
    assert restore(31919.75, 33600, pad=400).end == restore(31920, 33600, pad=400).end


def test_required_map_precision_is_not_supported(monkeypatch):
    class Foreign(fw.SpeechTimestampsMap):
        def __init__(self, chunks, sampling_rate, time_precision):
            super().__init__(chunks, sampling_rate, time_precision)

    def foreign(segments, speech_chunks, sampling_rate):
        return iter(segments)

    monkeypatch.setattr(fw, "restore_speech_timestamps", foreign)
    monkeypatch.setattr(fw, "SpeechTimestampsMap", Foreign)
    assert restore(0, CUT + 1600, pad=400).end == (CUT + 1600) / RATE
