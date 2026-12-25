"""A recording that holds less than its header says, and a time range behind its end."""
from __future__ import annotations

import wave
from types import SimpleNamespace

import pytest

from core import speech_collect, transcriber as tr
from core.backends.base import LanguageInfo
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)


def _length_lines(endpoint_case, monkeypatch, *, announced: float, heard: float, clip=None) -> list[str]:
    task, log = output_task(endpoint_case), []
    task.clip_start = clip
    monkeypatch.setattr(tr, "get_duration", lambda path: announced)
    install_model(monkeypatch, [Segment(0.0, 1.0, "words")])
    monkeypatch.setattr(speech_collect, "decoding_of", lambda path: speech_collect.Decoding(seconds=heard))
    tr.transcribe(task, log_cb=log.append)
    return [line for line in log if "sound ends at" in line]


@pytest.mark.parametrize("announced, heard, told", [
    (4362.0, 2580.0, True), (72.7, 42.0, True),
    (72.7, 70.0, False), (7200.0, 7100.0, False), (53.0, 72.7, False), (0.0, 42.0, False),
])
def test_sound_that_ends_early_is_one_line_in_the_log(endpoint_case, monkeypatch, announced, heard, told):
    lines = _length_lines(endpoint_case, monkeypatch, announced=announced, heard=heard)
    assert len(lines) == told
    if announced == 4362.0:
        assert "1:12:42" in lines[0] and "0:43:00" in lines[0]


def test_a_time_range_is_not_compared_with_the_whole_file(endpoint_case, monkeypatch):
    assert not _length_lines(endpoint_case, monkeypatch, announced=72.7, heard=20.0, clip=5.0)


def test_a_time_range_behind_the_real_end_says_so(endpoint_case, monkeypatch, tmp_path):
    def cut(*args, **kwargs):
        path = tmp_path / f"empty{len(cuts)}.wav"
        with wave.open(str(path), "wb") as out:
            out.setparams((1, 2, 16000, 0, "NONE", ""))
        cuts.append(path)
        return str(path)

    cuts = []
    monkeypatch.setattr(tr, "get_duration", lambda path: 72.7)
    monkeypatch.setattr(tr, "_slice_audio_from", cut)
    install_model(monkeypatch, [])
    task = output_task(endpoint_case)
    task.clip_start, task.clip_end = 50.0, 70.0
    with pytest.raises(RuntimeError, match="contains no audio"):
        tr.transcribe(task)
    assert len(cuts) == 2 and not any(path.exists() for path in cuts)


def _wave_file(path, *, seconds: float, says: int | None = None, before: bytes = b"", rate: int = 32000, block: int = 2):
    """A 16 kHz mono WAV of ``seconds`` whose header states ``says`` bytes of sound."""
    sound = b"\1\0" * int(16000 * seconds)
    size = (len(sound) if says is None else says).to_bytes(4, "little")
    fmt = b"fmt \x10\0\0\0\x01\0\x01\0" + (16000).to_bytes(4, "little") + rate.to_bytes(4, "little") + bytes([block, 0, 16, 0])
    path.write_bytes(b"RIFF\0\0\0\0WAVE" + before + fmt + b"data" + size + sound)
    return str(path)


@pytest.mark.parametrize("says, before, told", [
    (60 * 32000, b"", 60.0), (60 * 32000, b"LIST\3\0\0\0abc\0", 60.0),
    (None, b"", 0.0),  # nothing is missing
    # What a writer leaves that could not go back to the header.
    (0, b"", 0.0), (0xFFFFFFFF, b"", 0.0), (0x7FFFFFFF - 36, b"", 0.0), (0x7FFFF000, b"", 0.0), (0x80000000, b"", 0.0),
    (0x7FE00000, b"", 0.0), (0x70000000, b"", 0.0),
])
def test_the_length_in_a_wave_header(tmp_path, says, before, told):
    assert tr._wave_header_seconds(_wave_file(tmp_path / "a.wav", seconds=2, says=says, before=before)) == told


@pytest.mark.parametrize("rate, block, told", [(16000, 2, 60.0), (0, 2, 60.0), (32000, 1, 0.0), (32000, 0, 0.0)])
def test_the_length_does_not_rest_on_a_wrong_byte_rate(tmp_path, rate, block, told):
    path = _wave_file(tmp_path / "a.wav", seconds=2, says=60 * 32000, rate=rate, block=block)
    assert tr._wave_header_seconds(path) == told
    path = _wave_file(tmp_path / "a.wav", seconds=2, rate=rate, block=block)
    assert tr._wave_header_seconds(path) == 0.0


@pytest.mark.parametrize("data", [b"", b"RIFF", b"RIFF\0\0\0\0WAVE", b"RIFF\0\0\0\0WAVEdata\0\1\0\0", b"ID3\4" * 9])
def test_a_file_without_a_wave_header_states_no_length(tmp_path, data):
    path = tmp_path / "a.wav"
    path.write_bytes(data)
    assert tr._wave_header_seconds(str(path)) == 0.0
    assert tr._wave_header_seconds(str(tmp_path / "missing.wav")) == 0.0


@pytest.mark.parametrize("says, told", [(60 * 32000, True), (None, False), (0xFFFFFFFF, False)])
@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp"])
def test_a_wave_file_that_was_cut_off_says_so(endpoint_case, monkeypatch, says, told, engine):
    # FFprobe reports what a WAV holds, not what its header states.
    _wave_file(endpoint_case.audio, seconds=20, says=says)
    monkeypatch.setattr(tr, "get_duration", lambda path: 20.0)
    monkeypatch.setattr(speech_collect, "decoding_of", lambda path: speech_collect.Decoding(seconds=20.0))
    task, log = output_task(endpoint_case), []
    if engine == "whisper":
        install_model(monkeypatch, [Segment(0.0, 1.0, "words")], duration=20.0)
        tr.transcribe(task, log_cb=log.append)
    else:
        backend = SimpleNamespace(transcribe_to_segments=lambda *a, **kw: (
            [{"start": 0.0, "end": 1.0, "text": "words"}], LanguageInfo("en", 0.9)))
        tr._transcribe_via_alt_backend(engine, task, None, log.append, None, backend=backend)
    lines = [line for line in log if "sound ends at" in line]
    assert len(lines) == told
    assert not told or ("0:01:00" in lines[0] and "0:00:20" in lines[0])
