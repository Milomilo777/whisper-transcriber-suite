"""Stop while ffmpeg is preparing a chunk must prevent its first submission."""

import pytest

from core import worker
from core.backends import cloud_stt, google_cloud_stt
from core.task import TranscriptionTask
from tests.core.test_hunt64_cloud_source import cloud_backend


@pytest.mark.parametrize("module", [cloud_stt, google_cloud_stt])
def test_stop_during_successful_encode_prevents_submission(tmp_path, monkeypatch, module):
    source = tmp_path / "source.wav"
    source.touch()
    task = TranscriptionTask(str(source))
    chunk = tmp_path / "chunk.flac"
    sent = []

    def encode(path, start, end):
        chunk.write_bytes(b"audio" * 2000)
        worker._apply_control_flag(task, "cancel")
        return str(chunk)

    backend = cloud_backend(monkeypatch, module, encode, sent.append)
    backend.transcribe_to_segments(str(source), duration=8, cancelled=lambda: task.cancelled)
    assert task.cancelled
    assert not chunk.exists()
    assert not sent, "A new chunk was submitted after the worker applied Stop"
