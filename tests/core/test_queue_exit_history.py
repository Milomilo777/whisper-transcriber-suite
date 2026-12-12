"""A closing window must preserve completed work and leave live jobs alone."""
import time
from unittest.mock import Mock

from app.app import App
from app.services.transcription_service import TranscriptionService, task_correlation_id
from core.history import HistoryDB
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app


def test_cancel_then_quit_keeps_the_workers_complete_result(tmp_path, monkeypatch):
    source = tmp_path / "talk.wav"
    source.touch()
    task = TranscriptionTask(str(source))
    task.status, task.start_time = "running", time.time()
    task.output_formats = ["txt"]
    path = tmp_path / "history.db"
    with HistoryDB(path) as db:
        task.history_id = db.insert_transcription(task.file_path)
        app = _app(history=db, queue=[task])
        app.workers.append({"id": 1, "task": task, "process": None})
        service = app.transcription_service = TranscriptionService(app)
        monkeypatch.setattr(service, "_send_command_async", Mock())
        output = source.with_suffix(".txt")
        output.write_text("already saved", encoding="utf-8")
        # The worker finished, but the next poll has not run yet.
        app.worker_events.put({"event": "done", "_worker_id": 1, "task_id": task_correlation_id(task),
                               "outputs": [str(output)], "word_count": 2, "cancelled": False})
        App.cancel(app, task)
        app._closing = True
        app.worker_events.put({"event": "worker_exit", "_worker_id": 1, "return_code": 0})
        service.settle_done_on_exit()

    with HistoryDB(path) as reopened:
        reopened.mark_interrupted_on_launch()
        row, = reopened.list_transcriptions()
        assert (row["status"], row["output_paths"]) == ("finished", [str(output)])


def test_explicit_cancel_then_quit_keeps_partial_exports_cancelled(tmp_path):
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    task.status, task.cancelled = "cancelled", True
    task.output_formats = ["txt", "srt"]
    partial = tmp_path / "talk.txt"
    partial.write_text("saved text", encoding="utf-8")
    with HistoryDB(tmp_path / "history.db") as db:
        task.history_id = db.insert_transcription(task.file_path)
        app = _app(history=db, workers=[{"id": 1, "task": task}])
        app.worker_events.put({"event": "done", "_worker_id": 1, "task_id": task_correlation_id(task),
                               "outputs": [str(partial)], "cancelled": True})
        app.worker_events.put({"event": "worker_exit", "_worker_id": 1})
        assert TranscriptionService(app).settle_done_on_exit() == 0
        db.mark_interrupted_on_launch()
        row, = db.list_transcriptions()
        assert (row["status"], row["output_paths"]) == ("cancelled", [str(partial)])


def test_explicit_cancel_without_done_closes_only_open_rows(tmp_path):
    with HistoryDB(tmp_path / "history.db") as db:
        task = TranscriptionTask(str(tmp_path / "talk.wav"))
        task.history_id = db.insert_transcription(task.file_path)
        task.status, task.cancelled = "cancelled", True
        app = _app(history=db, workers=[{"id": 1, "task": task}])
        assert TranscriptionService(app).settle_done_on_exit(wait_s=0) == 0
        assert db.mark_interrupted_on_launch() == 0
        assert db.list_transcriptions()[0]["status"] == "cancelled"
        db.mark_transcription_cancelled_after_exit(task.history_id, ["unrelated.txt"])
        assert db.list_transcriptions()[0]["output_paths"] == []
