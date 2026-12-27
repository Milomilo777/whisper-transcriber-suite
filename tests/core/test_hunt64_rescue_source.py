"""Rescue must read the same recording that supplied the first pass."""

from contextlib import nullcontext
import sys
from types import SimpleNamespace
import wave

import pytest

from core import transcriber as tr
from core.backends import nvidia_asr
from core.transcriber import _rescue_collapsed as real_rescue
from tests.core.test_transcription_endpoint_bounds import (
    Segment, Word, endpoint_case, output_task,  # noqa: F401
)


@pytest.mark.parametrize("only_words", [False, True])
def test_rescue_padding_cannot_replace_the_original(endpoint_case, monkeypatch, only_words):
    task = output_task(endpoint_case)
    task._audio_end = 24.0
    original = [{"start": 3, "end": 24, "text": "Do not sign"}]
    calls = []

    def transcribe(*args, **kwargs):
        calls.append(True)
        text = "one two three four five six"
        words = [Word(10, 11, text)] if only_words else []
        return iter([Segment(9 if only_words else 10, 11, text, words)]), None

    vad = SimpleNamespace(
        VadOptions=lambda **kw: object(),
        get_speech_timestamps=lambda audio, options: [{"start": 11 * 16000, "end": 21 * 16000}],
    )
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)
    monkeypatch.setattr(nvidia_asr, "_decode_window", lambda *a: b"audio")
    monkeypatch.setattr(tr._vad_window, "windowed_vad", lambda seconds: nullcontext())
    monkeypatch.setattr(tr, "_whisper_runner", lambda *a, **kw: SimpleNamespace(transcribe=transcribe))
    monkeypatch.setattr(tr, "MODEL", object())
    rescued = real_rescue(task, original, task.file_path, {}, True, "en", 24, None)
    tr._enforce_audio_end(task, rescued)
    assert calls and rescued == original


@pytest.mark.parametrize("replace_source", [False, True, "during_rescue"])
def test_rescue_does_not_splice_a_replacement_into_first_pass(
    endpoint_case, tmp_path, monkeypatch, replace_source,
):
    source = endpoint_case.audio
    other = tmp_path / "other.wav"
    for path, sample in ((source, b"\1\0"), (other, b"\2\0")):
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            stream.writeframes(sample * (24 * 16000))

    def decode(path, start, end):
        if replace_source == "during_rescue" and start > 0 and other.exists():
            other.replace(source)
        with wave.open(str(path), "rb") as audio:
            audio.setpos(int(start * 16000))
            return audio.readframes(int((end - start) * 16000))

    def initial_segments():
        yield Segment(0, 3, "Original opening")
        yield Segment(3, 24, "Goodbye")
        if replace_source is True:
            other.replace(source)

    class Runner:
        retry_enabled = True

        def transcribe(self, audio, **kwargs):
            info = SimpleNamespace(language="en", language_probability=1.0, duration=24.0)
            if isinstance(audio, str):
                assert decode(audio, 0, 1).startswith(b"\1\0")
                return initial_segments(), info
            label = "first" if audio.startswith(b"\1\0") else "second"
            return iter([Segment(0, 10, f"These words came from the {label} recording")]), info

    vad = SimpleNamespace(
        VadOptions=lambda **kw: object(),
        get_speech_timestamps=lambda audio, options: [{"start": 0, "end": 160000}],
    )
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)
    monkeypatch.setattr(nvidia_asr, "_decode_window", decode)
    monkeypatch.setattr(tr._vad_window, "windowed_vad", lambda seconds: nullcontext())
    monkeypatch.setattr(tr.media_audio, "probe_audio_tracks", lambda path: [])
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda *args: 24.0)
    monkeypatch.setattr(tr, "_rescue_collapsed", real_rescue)
    monkeypatch.setattr(tr, "_whisper_runner", lambda *a, **kw: Runner())
    monkeypatch.setattr(tr, "MODEL", Runner())
    task = output_task(endpoint_case)
    tr.transcribe(task)  # same folder: the first pass is saved either way
    segments = endpoint_case.writes[-1]

    text = " ".join(s["text"] for s in segments)
    assert "Original opening" in text
    if not replace_source:
        assert "first recording" in text
    else:
        assert "Goodbye" in text
        assert not other.exists()
    assert "second recording" not in text


def test_slice_rescue_reads_local_audio_and_keeps_source_clock(endpoint_case, monkeypatch):
    source = endpoint_case.audio
    with wave.open(str(source), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\1\0" * (60 * 16000))
    windows, checkpoints = [], []

    def decode(path, start, end):
        windows.append((start, end))
        return b"audio"

    class Runner:
        retry_enabled = True

        def transcribe(self, audio, **kwargs):
            info = SimpleNamespace(language="fa", language_probability=1.0, duration=60.0)
            if isinstance(audio, str):
                return iter([Segment(0, 3, "start")]), info
            self.before_retry()
            return iter([Segment(1, 9, "من می‌روم به خانه و برمی‌گردم", [Word(1, 2, "من")])]), info

    vad = SimpleNamespace(VadOptions=lambda **kw: object(),
                          get_speech_timestamps=lambda a, o: [{"start": 0, "end": 160000}])
    monkeypatch.setitem(sys.modules, "faster_whisper.vad", vad)
    monkeypatch.setattr(nvidia_asr, "_decode_window", decode)
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda *args: 60.0)
    monkeypatch.setattr(tr, "_write_periodic_checkpoint", lambda *a, **kw: checkpoints.append(a))
    monkeypatch.setattr(tr, "_rescue_collapsed", real_rescue)
    monkeypatch.setattr(tr, "_whisper_runner", lambda *a, **kw: Runner())
    monkeypatch.setattr(tr, "MODEL", Runner())
    task = output_task(endpoint_case)
    task.clip_start, task.clip_end = 20, 44
    tr.transcribe(task)
    assert windows == [(3, 24), (3, 13)]
    assert not checkpoints
    last = endpoint_case.writes[-1][-1]
    assert (last["start"], last["end"], last["words"][0]["start"]) == (24, 32, 24)
