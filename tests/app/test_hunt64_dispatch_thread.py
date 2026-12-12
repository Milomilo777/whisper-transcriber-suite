"""A refused sender thread must not leave the CPU queue pinned."""
import time
from unittest.mock import Mock

from app.app import App
from app.services import transcription_service as ts
from core.history import HistoryDB
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


def test_sender_start_failure_does_not_leave_a_phantom_running_job(tmp_path, monkeypatch):
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    worker = {
        "id": 1, "token": "one", "ready": True, "task": None, "process": _Alive(),
        "temporary": False, "last_event_at": time.monotonic(),
    }
    db = HistoryDB(tmp_path / "history.db")
    try:
        app = _app(queue=[task], workers=[worker], history=db, parallel_workers=1,
                   download_service=Mock(), _loop_errors={}, _log_loop_error=Mock(), loop=Mock())
        app.transcription_service = service = ts.TranscriptionService(app)
        monkeypatch.setattr(service, "_post_usage_stats", Mock())
        monkeypatch.setattr(service, "retire_worker", Mock())
        monkeypatch.setattr(ts.desktop_alert, "job_ended", Mock())
        start = Mock(side_effect=RuntimeError("can't start new thread"))
        with monkeypatch.context() as patch:
            patch.setattr(ts.threading.Thread, "start", start)
            App.loop(app)
        start.assert_called_once()
        app.worker_events.put({"event": "heartbeat", "_worker_id": 1, "_token": "one"})
        service._poll_once()

        assert task.status in {"error", "waiting"}
        assert worker.get("task") is None
        assert all(row["status"] != "running" for row in db.list_transcriptions())
    finally:
        db.close()


def test_failed_sender_preserves_the_selected_resume(monkeypatch):
    task = TranscriptionTask("talk.wav")
    task.resume = True
    task.resume_from_checkpoint = "selected"
    worker = {"id": 1, "ready": True, "task": None, "process": _Alive()}
    service = ts.TranscriptionService(_app(queue=[task], workers=[worker], parallel_workers=1))
    monkeypatch.setattr(service, "_dispatch_command_async", Mock(side_effect=RuntimeError("no thread")))
    recover = Mock()
    monkeypatch.setattr(service, "_adopt_owned_checkpoint", recover)
    monkeypatch.setattr(service, "finish_task", Mock())
    service.dispatch_waiting()
    recover.assert_called_once_with(task)
