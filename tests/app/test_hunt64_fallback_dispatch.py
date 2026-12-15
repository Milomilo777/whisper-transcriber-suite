"""Automatic parallelism must govern assignments to workers already loaded."""
from unittest.mock import Mock

import pytest

from app.app import _queue_approved

from app.services.transcription_service import TranscriptionService
from core.task import TranscriptionTask
from tests.core.test_gpu_fallback_gui import WARNING
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


@pytest.mark.parametrize("changed", [
    {"transcribe_backend": "cloud_stt"},
    {"whisper_model": "tiny.en"},
])
def test_waiting_file_cannot_follow_a_model_switch_into_another_worker(changed, monkeypatch):
    task = TranscriptionTask("interview.wav")
    task.language = "fr"
    app = _app(app_config={"transcribe_backend": "faster_whisper", "whisper_model": "small"}, history=Mock())
    _queue_approved(app, task)
    app.app_config.update(changed)
    app.workers.append({"id": 1, "process": _Alive(), "ready": True, "task": None, "device": "cpu"})
    service = TranscriptionService(app)
    send = Mock()
    monkeypatch.setattr(service, "_dispatch_command_async", send)
    service.dispatch_waiting()
    send.assert_not_called()
    app.history.insert_transcription.assert_not_called()
    assert task.status == "error"
    assert "model changed" in task.error_reason


def test_an_idle_worker_waits_after_both_gpu_workers_fall_back(monkeypatch):
    first, second, third = [TranscriptionTask(name) for name in ("a.wav", "b.wav", "c.wav")]
    first.status = second.status = "running"
    app = _app(queue=[first, second, third], parallel_workers=0,
               app_config={"transcribe_backend": "faster_whisper"})
    service = TranscriptionService(app)
    send = Mock()
    monkeypatch.setattr(service, "_dispatch_command_async", send)
    monkeypatch.setattr(service, "_refresh_device_badge", Mock())
    for number, task in enumerate((first, second), 1):
        app.workers.append({
            "id": number, "process": _Alive(), "ready": True, "task": task,
            "device": "cuda", "temporary": number == 2,
        })
    assert service.worker_limit() == 2
    for worker in app.workers:
        service._handle_worker_warning(worker, WARNING)
    assert service.worker_limit() == 1

    # finish_task frees the slot and retains the worker while a third job waits.
    second.status = "finished"
    app.workers[1]["task"] = None
    service.dispatch_waiting()

    send.assert_not_called()
    assert third.status == "waiting"
