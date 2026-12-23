"""A recording that holds less than its header says, and a time range behind its end."""
from __future__ import annotations

import wave

import pytest

from core import speech_collect, transcriber as tr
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
