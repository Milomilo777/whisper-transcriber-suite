"""A WAV written to a pipe, or by a recorder that was killed, has no length in its header."""
from __future__ import annotations

import struct
import wave
from pathlib import Path

import pytest

from core import transcriber as tr, tts_job
from tests.core.test_transcription_endpoint_bounds import (  # noqa: F401
    Segment, endpoint_case, install_model, output_task,
)


def _wav(path: Path, *, seconds: float = 1.0, length: int | None = None) -> Path:
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 16000, 0, "NONE", ""))
        out.writeframes(bytes(int(seconds * 16000) * 2))
    if length is not None:
        data = bytearray(path.read_bytes())
        data[4:8] = data[40:44] = struct.pack("<I", length)
        path.write_bytes(data)
    return path


@pytest.mark.parametrize("length", [0xFFFFFFFF, 0x7FFFFFFF, 0])
def test_an_unknown_length_is_not_an_error(tmp_path, length):
    path = _wav(tmp_path / "pipe.wav", length=length)
    assert tr._pcm_duration(str(path)) is None
    assert tts_job._complete_wav_frames(path) == 0


def test_such_a_file_is_transcribed(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    _wav(Path(task.file_path), length=0xFFFFFFFF)
    install_model(monkeypatch, [Segment(0.0, 1.0, "all words")])
    tr.transcribe(task)
    assert endpoint_case.writes[-1][0]["text"].strip() == "all words"
