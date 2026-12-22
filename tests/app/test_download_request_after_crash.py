"""A download whose transcription was interrupted is answered by the resumed or repeated run."""
from __future__ import annotations

from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("tkinter")

from app import app as ui
from app.app import App
from app.domain.tasks import TranscriptionTask, VideoDownloadTask
from app.services import download_service as ds
from app.services import transcription_service as ts
from core import _checkpoint
from core.history import HistoryDB
from core.task import apply_run_options, task_run_options


@pytest.fixture
def launch(tmp_path, monkeypatch):
    """Start the app's real services on the same history file; the worker is a stand-in."""
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **k: True)
    monkeypatch.setattr(_checkpoint, "has_checkpoint", lambda _source: True)
    monkeypatch.setattr(_checkpoint, "checkpoint_offer_token", lambda _source: "")
    monkeypatch.setattr(ui, "_interrupted_checkpoint", lambda *_a: "")
    monkeypatch.setattr(ts.desktop_alert, "job_ended", Mock())
    opened = []

    def start():
        for history in opened:
            history.close()
        history = HistoryDB(tmp_path / "history.db")
        opened.append(history)
        history.mark_interrupted()
        worker = dict(id=1, process=SimpleNamespace(pid=111, poll=lambda: None), ready=True, temporary=False, task=None)
        app = SimpleNamespace(
            queue=[], download_queue=[], workers=[worker], worker_events=Queue(), parallel_workers=1,
            app_config={"output_formats": ["srt"]}, log=Mock(), refresh=Mock(), refresh_download_queue=Mock(),
            update_overall_progress=Mock(), show_last_result=Mock(), offer_first_file_result=Mock(),
            note_job_success=Mock(), _warn_english_only=Mock(), history=history,
            _when_worker_ready=lambda run, **_k: run(),
        )
        app._release_waiting_download = App._release_waiting_download.__get__(app)
        app.download_service = ds.DownloadService(app)
        app.transcription_service = service = ts.TranscriptionService(app)
        for name in ("_ensure_poll_scheduled", "_post_usage_stats", "_run_finish_hooks", "_dispatch_command_async"):
            monkeypatch.setattr(service, name, Mock())
        App._restore_download_requests(app)              # type: ignore[arg-type]
        App._maybe_offer_crash_resume(app)               # type: ignore[arg-type]
        return app

    yield start
    for history in opened:
        history.close()


@pytest.fixture
def interrupted(launch, tmp_path):
    """The media file; the app stopped while the file it had just downloaded was transcribed."""
    app = launch()
    media = tmp_path / "گفت‌وگو.mp4"
    media.write_bytes(b"saved media")
    row = VideoDownloadTask("https://example.invalid/v", str(tmp_path), "mp4",
                            {"mode": "Audio and video", "output": "mp4"}, "Talk")
    row.auto_transcribe = True
    row.status = "running"
    app.download_queue.append(row)
    app.enqueue_transcription_from_download = App.enqueue_transcription_from_download.__get__(app)
    app.chime_on_complete_var = None
    app.download_current = row
    app.download_service._start_history(row)
    app.download_service._finish(row, "finished", str(media))
    app.transcription_service.dispatch_waiting()
    assert app.workers[0]["task"] is app.queue[0] and row.status == "transcribing"
    return media


def _end(app, task, output=None, **event):
    app.transcription_service.dispatch_waiting()
    assert app.workers[0]["task"] is task
    if output is not None:
        output.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
    app.worker_events.put({"event": "done", "_pid": 111, "_worker_id": 1,
                           "outputs": [str(output)] if output else [], **event})
    app.transcription_service.poll()


def test_the_resumed_transcription_answers_the_download(launch, interrupted):
    app = launch()
    row, = app.download_queue
    task, = app.queue
    assert row.status == "transcribing" and row.transcription_task is task and not row.transcript_error
    output = interrupted.with_suffix(".srt")
    _end(app, task, output)
    assert row.status == "finished" and row.transcript_paths == [str(output)]
    assert launch().download_queue == []                 # nothing is offered again


def test_a_resumed_transcription_that_fails_keeps_the_request(launch, interrupted):
    app = launch()
    row, = app.download_queue
    _end(app, app.queue[0], event="error", message="decoder stopped")
    assert (row.status, row.transcript_error) == ("finished", "error")
    assert len(launch().download_queue) == 1


def test_a_second_interruption_is_still_linked(launch, interrupted):
    app = launch()
    app.transcription_service.dispatch_waiting()
    app = launch()
    row, = app.download_queue
    assert app.queue[0].source_download is row
    _end(app, app.queue[0], interrupted.with_suffix(".srt"))
    assert launch().download_queue == []


def test_a_row_removed_from_the_list_is_answered_too(launch, interrupted):
    app = launch()
    task, = app.queue
    app.download_queue.clear()
    task.source_download = None
    _end(app, task, interrupted.with_suffix(".srt"))
    assert launch().download_queue == []


@pytest.mark.parametrize("change", ["other file", "other row", "running row"])
def test_only_the_waiting_row_of_this_file_is_linked(tmp_path, change):
    path = tmp_path / "Talk.mp4"
    path.write_bytes(b"x")
    row = VideoDownloadTask("u", str(tmp_path), "mp4", {})
    row.history_id, row.status, row.transcript_error, row.saved_path = 7, "finished", "paused", str(path)
    task = TranscriptionTask(str(path))
    task.download_id = 7
    if change == "other file":
        task.file_path = str(tmp_path / "Other.mp4")
    elif change == "other row":
        task.download_id = 8
    else:
        row.status = "running"
    app = SimpleNamespace(queue=[], download_queue=[row], app_config={}, refresh_download_queue=Mock())
    ui._queue_approved(app, task)                        # type: ignore[arg-type]
    assert app.queue == [task] and task.source_download is None and row.transcription_task is None
    assert row.transcript_error == "paused"


@pytest.mark.parametrize("value, kept", [(5, 5), (0, 0), (-1, 0), (True, 0), ("5", 0), (None, 0)])
def test_the_download_id_survives_the_history_row_only_when_valid(value, kept):
    task = TranscriptionTask("a.mp4")
    task.download_id = 5
    options = task_run_options(task, dispatched=True)
    assert options["checkpoint_dispatch"]["download_id"] == 5
    options["checkpoint_dispatch"]["download_id"] = value
    restored = TranscriptionTask("a.mp4")
    apply_run_options(restored, options)
    assert restored.download_id == kept


def test_a_finished_manual_run_still_covers_the_interrupted_one(tmp_path):
    """Facts about the download are not run options: they must not make equal runs differ."""
    task = TranscriptionTask(str(tmp_path / "a.mp4"))
    manual = task_run_options(task, dispatched=True)
    task.download_id, task.missing_parts = 5, 2
    with HistoryDB(tmp_path / "history.db") as db:
        db.insert_transcription(task.file_path, run_options=task_run_options(task, dispatched=True))
        db.mark_interrupted()
        done = db.insert_transcription(task.file_path, run_options=manual)
        db.finish_transcription(done, status="finished", output_paths=[], duration_seconds=1.0, language="en")
        row, = db.list_interrupted_transcriptions()
        assert row["has_matching_finished_run"]
