"""An idle heartbeat cannot confirm delivery of Resume."""
from unittest.mock import Mock

from app.app import App
from app.services import transcription_service as ts
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


def test_failed_resume_does_not_leave_the_row_running(monkeypatch):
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
    proc.stdin.write.assert_called_once()
    app.worker_events.put({"event": "heartbeat", "_worker_id": 1, "_token": "one"})
    service._poll_once()

    assert task.status in {"paused", "error"}
    assert task.paused
