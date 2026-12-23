"""A saved video is only half of a combined download and transcription."""
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

pytest.importorskip("tkinter")

from app.app import App
from app.domain.tasks import TranscriptionTask, VideoDownloadTask
from app.services import transcription_service as ts
from core.history import HistoryDB
from core.media_audio import repair_identity


@pytest.fixture
def linked(tmp_path, monkeypatch):
    path = tmp_path / "گفت‌وگو.mp4"
    path.write_bytes(b"saved media")
    dl = VideoDownloadTask("https://example.invalid/video", str(tmp_path), "mp4", {})
    dl.saved_path = str(path)
    dl.auto_transcribe = True
    dl.status = "transcribing"
    task = TranscriptionTask(str(path))
    task.source_identity = repair_identity(path)
    task.source_download = dl
    dl.transcription_task = task
    process = SimpleNamespace(pid=111, poll=lambda: None)
    worker = dict(id=1, process=process, ready=True, temporary=False, task=None)
    with HistoryDB(tmp_path / "history.db") as history:
        dl.history_id = history.insert_download(dl.url)
        history.finish_download(dl.history_id, "finished", [str(path)], transcript_pending=True)
        app = SimpleNamespace(
            queue=[task], download_queue=[dl], workers=[worker], worker_events=Queue(),
            app_config={"output_formats": ["srt"]}, log=Mock(), refresh=Mock(),
            refresh_download_queue=Mock(), update_overall_progress=Mock(),
            show_last_result=Mock(), offer_first_file_result=Mock(), note_job_success=Mock(),
            history=history,
        )
        app._release_waiting_download = App._release_waiting_download.__get__(app)
        service = app.transcription_service = ts.TranscriptionService(app)
        monkeypatch.setattr(service, "_ensure_poll_scheduled", Mock())
        monkeypatch.setattr(service, "_post_usage_stats", Mock())
        monkeypatch.setattr(service, "_run_finish_hooks", Mock())
        monkeypatch.setattr(service, "start_worker", Mock(side_effect=AssertionError("unexpected spawn")))
        monkeypatch.setattr(ts.desktop_alert, "job_ended", Mock())
        yield app, service, worker, task, dl, path


def _assert_missing(app, task, dl):
    assert dl.status == "finished" and dl.transcript_error
    assert not dl.transcript_paths
    assert dl.end_time and dl.transcription_task is None and task.source_download is None
    assert app.refresh_download_queue.called
    assert [row["id"] for row in app.history.pending_downloads()] == [dl.history_id]


@pytest.mark.parametrize("cause", ["changed", "duplicate", "model"])
def test_handoff_release(linked, cause):
    app, service, worker, task, dl, path = linked
    # Hold the readiness callback while a competing job or a file change occurs.
    app.queue.clear()
    dl.transcription_task = None
    task.source_download = None
    app._when_worker_ready = Mock()
    app._model_bytes_present = lambda: True
    App.enqueue_transcription_from_download(app, str(path), "fa", source_download=dl)
    wait = app._when_worker_ready.call_args
    if cause == "model":
        wait.kwargs["on_timeout"]()
    else:
        if cause == "changed":
            path.unlink()
        else:
            app.queue.append(task)
        wait.args[0]()
    assert dl.transcript_error == cause
    assert app.queue == ([task] if cause == "duplicate" else [])
    _assert_missing(app, task, dl)


@pytest.mark.parametrize("cause", ["selection", "changed", "cancel", "remove"])
def test_waiting_release(linked, cause, monkeypatch):
    app, service, worker, task, dl, path = linked
    if cause == "cancel":
        monkeypatch.setattr(service, "send_control", Mock(return_value=False))
        App.cancel(app, task)
    elif cause == "remove":
        App.remove_task(app, task)
        assert task not in app.queue
    else:
        if cause == "selection":
            task.queue_selection = "previous engine"
        else:
            path.unlink()
        service.dispatch_waiting()
        assert task.status == "error"
    assert worker["task"] is None
    _assert_missing(app, task, dl)


def test_a_full_history_disk_does_not_release_the_download(linked, monkeypatch):
    app, service, worker, task, dl, path = linked
    monkeypatch.setattr(app.history, "insert_transcription", Mock(side_effect=OSError("disk full")))
    monkeypatch.setattr(service, "_dispatch_command_async", Mock())
    service._history_insert_failures[id(task)] = ts._MAX_HISTORY_INSERT_ATTEMPTS - 1
    service.dispatch_waiting()
    assert task.status == "running" and worker["task"] is task
    assert dl.status == "transcribing" and not dl.transcript_error


@pytest.mark.parametrize("cause", [
    "error", "worker_exit", "watchdog", "cancel", "empty", "missing", "sidecar", "success",
])
def test_worker_release(linked, cause):
    app, service, worker, task, dl, path = linked
    worker["task"] = task
    task.status = "running"
    task.history_id = app.history.insert_transcription(str(path))
    event = dict(event="done", _pid=111, _worker_id=1, outputs=[])
    output = path.with_suffix(".srt")
    if cause == "error":
        event.update(event="error", message="decoder stopped")
    elif cause == "worker_exit":
        event.update(event="worker_exit", return_code=-9)
    elif cause == "watchdog":
        worker["watchdog_process"] = worker["process"]
        event.update(recovery_only=True)
    elif cause == "cancel":
        task.cancelled = True
        task.status = "cancelled"
        event.update(cancelled=True)
    elif cause == "sidecar":
        output = path.with_suffix(".chapters.json")
        output.write_text("[]")
        event.update(outputs=[str(output)])
    elif cause in ("missing", "success"):
        if cause == "success":
            output.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
        event.update(outputs=[str(output)])
    app.worker_events.put(event)
    service.poll()
    assert worker["task"] is None
    if cause == "success":
        assert dl.status == "finished" and not dl.transcript_error
        assert App._download_transcript_file(dl) == str(output)
        assert app.history.pending_downloads() == []
    else:
        _assert_missing(app, task, dl)
