"""An idle heartbeat cannot confirm delivery of Resume."""
from unittest.mock import Mock

import pytest

from app.app import App
from app.services import transcription_service as ts
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


@pytest.mark.parametrize("pause_again", [False, True])
def test_failed_resume_does_not_leave_the_row_running(monkeypatch, pause_again):
    task = TranscriptionTask("meeting.wav")
    task.status = "paused"
    task.paused = True
    task.task_id = "h1"
    proc = _Alive()
    proc.stdin = Mock()
    proc.stdin.write.side_effect = OSError("temporary write failure")
    worker = {"id": 1, "ready": True, "task": task, "process": proc, "token": "one"}
    app = _app(queue=[task], workers=[worker], parallel_workers=1)
    app.transcription_service = service = ts.TranscriptionService(app)

    with monkeypatch.context() as patch:
        patch.setattr(ts.threading.Thread, "start", lambda thread: thread.run())
        App.resume(app, task)
        if pause_again:
            App.pause(app, task)
    assert proc.stdin.write.call_count == 1 + int(pause_again)
    app.worker_events.put({"event": "heartbeat", "_worker_id": 1, "_token": "one"})
    service._poll_once()

    assert task.status in {"paused", "error"}
    assert task.paused


def test_stale_failure_keeps_the_current_pause_request():
    task = TranscriptionTask("meeting.wav")
    task.status = "paused"
    task.paused = True
    task.task_id = "h2"
    worker = {"id": 1, "ready": True, "task": task, "process": _Alive(), "token": "one",
              "pause_task_id": "h2", "pause_requests": {-1: False, 0: True}}
    app = _app(queue=[task], workers=[worker], parallel_workers=1)
    app.worker_events.put({"event": "control_send_failed", "_worker_id": 1, "_token": "one",
                           "task_id": "h1", "ticket": 0, "message": "old failure"})
    ts.TranscriptionService(app)._poll_once()
    assert worker["pause_requests"] == {-1: False, 0: True}
    assert task.paused
