"""A task the user cancelled ends as "cancelled", never "error".

A worker ``error`` event or the hung-worker watchdog that lands AFTER the user's
Cancel used to flip the task to "error" (queue row, history row and the usage
stats row). Genuine errors without a cancel stay "error"; a Cancel that arrives
after every output was written stays "finished".

Windowless: no Tk root is created.
"""
from __future__ import annotations

import time
from queue import Empty
from unittest.mock import MagicMock

import pytest

from app.services.transcription_service import TranscriptionService
from core import stats as core_stats


class _Events:
    def __init__(self):
        self.items: list = []

    def get_nowait(self):
        if self.items:
            return self.items.pop(0)
        raise Empty

    def put(self, event):
        self.items.append(event)


class _App:
    def __init__(self):
        self.workers: list = []
        self.queue: list = []
        self.app_config = {
            "output_formats": ["srt", "json"],
            "telemetry_opt_in": True,
            "stats_url": "https://example/stats",
        }
        self.worker_events = _Events()
        self.model_ready = False
        self.model_loading = False
        self._closing = False
        self._exit_waiting = False
        self.history = MagicMock()
        self.history.finish_transcription.return_value = True
        self.parallel_workers = 1
        self.logged: list[str] = []

    def log(self, msg, *a, **k):
        self.logged.append(str(msg))

    def update_overall_progress(self, *a):
        pass

    def after(self, ms, func):
        pass

    def show_last_result(self, task):
        pass

    def note_job_success(self):
        pass


class _Task:
    def __init__(self, **kwargs):
        self.file_path = "/tmp/test.mp3"
        self.status = "running"
        self.progress = 0
        self.cancelled = False
        self.end_time = None
        self.word_count = 0
        self.audio_duration = 0.0
        self.start_time = time.time()
        self.history_id = 1
        self.error_reason = ""
        self.recovery_note = ""
        self.source_download = None
        self.__dict__.update(kwargs)


class _LiveProc:
    pid = 1234

    def poll(self):
        return None

    def kill(self):
        pass

    def terminate(self):
        pass

    def wait(self, timeout=None):
        pass


def _rig(monkeypatch, task):
    rows: list = []
    monkeypatch.setattr(
        core_stats, "post_stats_async", lambda config, payload, **kw: rows.append(payload) or True
    )
    app = _App()
    svc = TranscriptionService(app)  # type: ignore[arg-type]
    worker = {
        "id": 1, "token": "test-token", "task": task, "ready": True,
        "process": _LiveProc(), "last_event_at": time.monotonic(),
    }
    app.workers.append(worker)
    return app, svc, worker, rows


def _user_cancels(task):
    # Mirrors App.cancel(): flag + status, then the worker is told to stop.
    task.cancelled = True
    task.status = "cancelled"


def test_worker_error_after_cancel_stays_cancelled(monkeypatch):
    task = _Task()
    app, svc, worker, rows = _rig(monkeypatch, task)
    _user_cancels(task)
    app.worker_events.put({
        "event": "error", "message": "ffmpeg exited with code 1",
        "_worker_id": 1, "_token": "test-token",
    })

    svc._poll_once()

    assert task.status == "cancelled"
    assert not task.error_reason
    assert [r["status"] for r in rows] == ["cancelled"]
    assert app.history.finish_transcription.call_args.kwargs["status"] == "cancelled"
    assert worker["task"] is None
    assert any("ffmpeg exited" in m for m in app.logged), "the error text still reaches the log"


def test_watchdog_after_cancel_stays_cancelled(monkeypatch):
    task = _Task()
    app, svc, worker, rows = _rig(monkeypatch, task)
    _user_cancels(task)
    worker["last_event_at"] = time.monotonic() - 3000
    svc.restart_worker = MagicMock()

    svc._poll_once()

    assert task.status == "cancelled"
    assert not task.error_reason
    assert [r["status"] for r in rows] == ["cancelled"]
    assert app.history.finish_transcription.call_args.kwargs["status"] == "cancelled"
    svc.restart_worker.assert_called_once_with(worker)  # the wedged worker is still replaced


def test_genuine_error_without_cancel_is_still_error(monkeypatch):
    task = _Task()
    app, svc, worker, rows = _rig(monkeypatch, task)
    app.worker_events.put({
        "event": "error", "message": "model exploded",
        "_worker_id": 1, "_token": "test-token",
    })

    svc._poll_once()

    assert task.status == "error"
    assert task.error_reason
    assert [r["status"] for r in rows] == ["error"]


def test_genuine_hang_without_cancel_is_still_error(monkeypatch):
    task = _Task()
    app, svc, worker, rows = _rig(monkeypatch, task)
    worker["last_event_at"] = time.monotonic() - 3000
    svc.restart_worker = MagicMock()

    svc._poll_once()

    assert task.status == "error"
    assert [r["status"] for r in rows] == ["error"]


def test_cancel_after_all_outputs_written_stays_finished(monkeypatch, tmp_path):
    task = _Task(file_path=str(tmp_path / "test.mp3"), output_formats=["srt", "json"])
    app, svc, worker, rows = _rig(monkeypatch, task)
    srt, js = tmp_path / "test.srt", tmp_path / "test.json"
    srt.write_text("x", encoding="utf-8")
    js.write_text("{}", encoding="utf-8")
    task.output_paths = [str(srt), str(js)]
    _user_cancels(task)
    app.worker_events.put({
        "event": "done", "outputs": [str(srt), str(js)],
        "_worker_id": 1, "_token": "test-token",
    })

    svc._poll_once()

    assert task.status == "finished"
    assert [r["status"] for r in rows] == ["finished"]


def test_cancel_then_error_then_exit_posts_one_row(monkeypatch):
    task = _Task()
    app, svc, worker, rows = _rig(monkeypatch, task)
    _user_cancels(task)
    app.worker_events.put({
        "event": "error", "message": "boom", "_worker_id": 1, "_token": "test-token",
    })
    app.worker_events.put({
        "event": "worker_exit", "return_code": 1, "_pid": 1234,
        "_worker_id": 1, "_token": "test-token",
    })

    svc._poll_once()

    assert task.status == "cancelled"
    assert len(rows) == 1 and rows[0]["status"] == "cancelled"


@pytest.mark.parametrize("status, run, expected", [
    ("paused", "current", "finished"), ("paused", "old", "error"),
    ("cancelled", "current", "finished"), ("cancelled", "old", "cancelled"),
    ("cancelling", "current", "finished"), ("cancelling", "old", "cancelled"),
    ("running", "current", "finished"), ("cancelled", "partial", "cancelled"),
])
def test_exit_after_export_during_control(monkeypatch, tmp_path, status, run, expected):
    task = _Task(file_path=str(tmp_path / "test.mp3"), output_formats=["txt"],
                 status=status, cancelled=status.startswith("cancel"), run_id="current")
    app, svc, worker, rows = _rig(monkeypatch, task)
    if run == "partial":
        task.output_formats.append("srt")
        run = task.run_id
    output = tmp_path / "test.txt"
    output.write_text("می‌روم 中文", encoding="utf-8")
    app.worker_events.put({
        "event": "worker_exit", "return_code": 77, "_pid": 1234,
        "_worker_id": 1, "_token": "test-token", "_publication": (run, [str(output)]),
    })
    svc._poll_once()
    assert task.status == expected
    assert app.history.finish_transcription.call_args.kwargs["status"] == expected
    assert worker["task"] is None


def test_cancel_waits_for_ack(monkeypatch):
    from app.app import App
    from app.widgets.tabs import queue_status_cell

    task = _Task(progress=29)
    app, svc, worker, _ = _rig(monkeypatch, task)
    app.transcription_service = svc
    app.refresh = MagicMock()
    app.status_var = MagicMock()
    app.status_bar = MagicMock(message="Cancelling…")
    monkeypatch.setattr(svc, "_send_command_async", MagicMock())
    App.cancel(app, task)
    app.status_var.get.return_value = "Cancelling…"
    assert queue_status_cell(task) == "Cancelling…"
    assert task.end_time is None
    app.worker_events.put({"event": "worker_exit", "_token": "test-token", "_worker_id": 1,
                           "_pid": 1234, "return_code": 0})
    svc._poll_once()
    assert task.status == "cancelled" and task.end_time and worker["task"] is None
    assert app.status_var.set.call_args.args[0] != "Cancelling…"
    # The line under the tabs is another widget; it kept "Cancelling…" until the next job.
    app.status_bar.say.assert_called_once_with("test.mp3: cancelled at 29%")


def test_the_end_of_a_cancel_leaves_a_newer_message(monkeypatch):
    task = _Task(status="cancelling", cancelled=True)
    app, svc, _worker, _ = _rig(monkeypatch, task)
    app.status_bar = MagicMock(message="Saved 2 files")
    app.worker_events.put({"event": "worker_exit", "_token": "test-token", "_worker_id": 1,
                           "_pid": 1234, "return_code": 0})
    svc._poll_once()
    assert task.status == "cancelled"
    app.status_bar.say.assert_not_called()


def test_cancel_ends_only_an_unshared_loader(monkeypatch):
    task = _Task(status="waiting")
    app, svc, worker, _ = _rig(monkeypatch, task)
    app.queue = [task]
    worker.update(task=None, ready=False, work={"task": task, "process": worker["process"]})
    proc = worker["process"]
    proc.kill = MagicMock()
    waiter = {"worker_id": 1}
    svc._load_waiters.append(waiter)
    task.cancelled = True
    svc.send_control(task, "cancel")
    proc.kill.assert_not_called()
    svc._load_waiters.remove(waiter)
    task.status = "cancelled"
    svc.send_control(task, "cancel")
    proc.kill.assert_called_once()
    assert worker["stop_target"]["process"] is proc
    assert task.status == "cancelling"
    app.worker_events.put({"event": "startup_error", "_worker_id": 1, "_token": "test-token",
                           "_pid": proc.pid, "message": "model failed"})
    svc._poll_once()
    assert task.status == "cancelling" and worker["task"] is task


def test_model_ready_does_not_replace_active_progress(monkeypatch):
    app, svc, worker, _ = _rig(monkeypatch, _Task())
    app.status_var = MagicMock()
    svc.update_model_state()
    app.status_var.set.assert_not_called()


def test_outputs_win_cancel_race_on_status_line(monkeypatch, tmp_path):
    task = _Task(status="cancelling", cancelled=True, output_formats=["json"])
    app, svc, worker, _ = _rig(monkeypatch, task)
    app.status_var = MagicMock()
    app.status_var.get.return_value = "Cancelling…"
    result = tmp_path / "talk.json"
    result.write_text("[]", encoding="utf-8")
    app.worker_events.put({"event": "done", "outputs": [str(result)],
                           "_worker_id": 1, "_token": "test-token"})
    svc._poll_once()
    assert task.status == "finished"
    assert "cancel" not in app.status_var.set.call_args.args[0].lower()


def test_cancel_before_loader_first_poll(monkeypatch):
    task = _Task(status="cancelled", cancelled=True)
    app, svc, worker, _ = _rig(monkeypatch, task)
    app.queue = [task]
    worker.update(task=None, ready=False, temporary=True)
    worker["process"].kill = MagicMock()
    app.queue.append(_Task(status="waiting"))
    assert not svc.send_control(task, "cancel")
    worker["process"].kill.assert_not_called()
    app.queue.pop()
    assert svc.send_control(task, "cancel")
    worker["process"].kill.assert_called_once()
