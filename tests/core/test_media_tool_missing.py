"""A deleted or blocked FFprobe is named as a missing part of the app, not as a missing recording."""
from __future__ import annotations

import errno
import subprocess

import pytest

from app.services.transcription_service import failure_reason
from core import transcriber


@pytest.mark.parametrize("error", [FileNotFoundError(2, "The system cannot find the file specified"),
                                   PermissionError(13, "Access is denied")])
def test_a_probe_that_cannot_start_is_a_missing_part_of_the_app(tmp_path, monkeypatch, error) -> None:
    talk = tmp_path / "talk.mp3"
    talk.write_bytes(b"x")

    def blocked(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", blocked)
    with pytest.raises(RuntimeError) as caught:
        transcriber.get_duration(str(talk))
    assert str(caught.value) == transcriber.MEDIA_TOOL_MISSING
    assert failure_reason(str(talk), caught.value) == transcriber.MEDIA_TOOL_MISSING


@pytest.mark.parametrize("tool", ["duration", "tracks", "slice", "language"])
@pytest.mark.parametrize("kind", ["win1455", "enomem", "thread"])
def test_media_start_memory_reaches_queue(tmp_path, monkeypatch, tool, kind):
    from app.services import transcription_service as ts
    from core import media_audio, worker
    from tests.app.test_finish_task_paths import _app, _Calls, _task, _worker

    talk = tmp_path / "گفت‌وگو 录音.wav"
    talk.write_bytes(b"x")
    app, hist = _app(tmp_path, _Calls())
    task = _task(str(talk), hist)
    slot = _worker(1, "tok1", task)
    slot.update(model_name="large-v3", spawn_backend="faster_whisper")
    app.workers.append(slot)

    def exhausted(*args, **kwargs):
        if kind == "thread":
            raise RuntimeError("can't start new thread")
        if kind == "enomem":
            raise OSError(errno.ENOMEM, "หน่วยความจำ")
        error = OSError(22, "ذاكرة")
        error.winerror = 1455
        raise error

    monkeypatch.setattr(subprocess, "run", exhausted)
    monkeypatch.setattr(subprocess, "Popen", exhausted)
    monkeypatch.setattr(media_audio, "cut_source", lambda path: path)
    monkeypatch.setattr(worker, "emit", lambda event, **data: app.worker_events.put(
        dict(data, event=event, _token="tok1")))
    with pytest.raises((RuntimeError, OSError, MemoryError)) as caught:
        if tool == "duration":
            transcriber.get_duration(str(talk))
        elif tool == "tracks":
            transcriber._choose_default_track(task, None)
        elif tool == "language":
            transcriber._read_language_window(str(talk), 0, 1)
        else:
            transcriber._slice_audio_from(str(talk), 0, tmp_path)
    assert "missing or blocked" not in str(caught.value) and "binary not available" not in str(caught.value)
    worker._report_error(caught.value, task, site="worker.language" if tool == "language" else "worker.prepare")
    ts.TranscriptionService(app).poll()
    assert task.error_reason == ts.OUT_OF_MEMORY_NOTE and ts.plan_smaller_model_retry(task, {})
