"""Finished Gemini chunks count toward usage even if a later encode fails."""

import pytest

from core import config, transcriber as tr
from core.backends import cloud_stt
from core.backends.base import PartialResultError
from core.task import TranscriptionTask
from tests.core.test_hunt64_cloud_source import cloud_backend


def test_gemini_counts_only_the_recognized_prefix(tmp_path, monkeypatch):
    source = tmp_path / "long.wav"
    source.touch()
    task = TranscriptionTask(str(source))
    disk = {"cloud_stt_minutes_used": 3.0}
    saved, sent = [], []

    def encode(path, start, end):
        if start >= 480:
            raise OSError("disk full")
        chunk = tmp_path / "chunk.flac"
        chunk.write_bytes(b"audio" * 2000)
        return str(chunk)

    backend = cloud_backend(monkeypatch, cloud_stt, encode, sent.append)
    backend._chunk_seconds = 480
    monkeypatch.setattr(tr, "config", {"transcribe_backend": backend.name, **disk})
    monkeypatch.setattr(config, "update_config", lambda change: change(disk))
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda path, cb: 960.0)
    def save_partial(job, cues, cb, language):
        saved.extend(cues)
        return "Partial subtitles saved."

    monkeypatch.setattr(tr, "_save_partial_subtitles", save_partial)
    with pytest.raises(PartialResultError):
        tr._transcribe_via_alt_backend(backend.name, task, None, None, None, backend=backend)
    assert len(sent) == 1
    assert [cue["text"] for cue in saved] == ["first"]
    assert disk["cloud_stt_minutes_used"] == 11.0
