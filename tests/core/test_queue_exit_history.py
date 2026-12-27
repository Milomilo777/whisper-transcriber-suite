"""A closing window must preserve completed work and leave live jobs alone."""
import time
from contextlib import ExitStack
from unittest.mock import Mock

import pytest

from app.app import App
from app.services.transcription_service import TranscriptionService, task_correlation_id
from core.history import HistoryDB
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app


@pytest.mark.parametrize("complete", [False, True])
def test_cancel_then_exit_keeps_matching_late_error_outputs(tmp_path, complete):
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    task.status, task.cancelled = "cancelled", True
    task.output_formats = ["txt"] if complete else ["txt", "srt"]
    saved = tmp_path / "talk.txt"
    saved.write_text("saved", encoding="utf-8")
    with HistoryDB(tmp_path / "history.db") as db:
        task.history_id = db.insert_transcription(task.file_path)
        app = _app(history=db, workers=[dict(id=1, task=task, token="current")])
        reply = dict(event="error", _worker_id=1, _token="current",
                     task_id=task_correlation_id(task), outputs=[str(saved)])
        app.worker_events.put(dict(reply, _token="old", outputs=["foreign"]))
        app.worker_events.put(dict(reply, task_id="old", outputs=["foreign"]))
        app.worker_events.put(dict(event="worker_exit", _worker_id=1, _token="old"))
        app.worker_events.put(reply)
        app.worker_events.put(dict(event="worker_exit", _worker_id=1, _token="current"))
        assert TranscriptionService(app).settle_done_on_exit() == int(complete)
        row, = db.list_transcriptions()
        assert row["status"] == ("finished" if complete else "cancelled")
        assert row["output_paths"] == [str(saved)]


@pytest.mark.parametrize("kind", ["done", "error"])
@pytest.mark.parametrize("cancelled", [False, True])
def test_exit_keeps_partial_speech_without_promoting_it(tmp_path, kind, cancelled):
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    task.output_formats = ["srt"]
    task.status = "cancelled" if cancelled else "running"
    task.cancelled = cancelled
    output = tmp_path / "talk.partial.srt"
    output.write_text("first minute", encoding="utf-8")
    with HistoryDB(tmp_path / "history.db") as db:
        task.history_id = db.insert_transcription(task.file_path)
        db.mark_transcriptions_closed_by_user([task.history_id])
        app = _app(history=db, workers=[{"id": 1, "task": task}])
        app.worker_events.put({"event": kind, "_worker_id": 1, "task_id": task_correlation_id(task),
                               "outputs": [str(output)], "cancelled": True, "recovery_only": True})
        app.worker_events.put({"event": "worker_exit", "_worker_id": 1})
        assert TranscriptionService(app).settle_done_on_exit() == 0
        row, = db.list_transcriptions()
        assert row["status"] == ("cancelled" if cancelled else "interrupted")
        assert row["output_paths"] == [str(output)]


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


@pytest.mark.parametrize("download", [False, True])
def test_running_row_waits_for_a_lifetime_slot(tmp_path, monkeypatch, download):
    import sqlite3

    path = tmp_path / "history.db"
    with HistoryDB(path) as writer:
        def start():
            return writer.insert_download("https://example.test") if download else writer.insert_transcription("a.wav")

        with monkeypatch.context() as patch:
            patch.setattr(writer, "_lock_slot", lambda path: None)
            with pytest.raises(sqlite3.OperationalError, match="register"):
                start()
            assert not writer.list_downloads() and not writer.list_transcriptions()
        assert start()
        with HistoryDB(path) as other:
            assert other.mark_interrupted_on_launch() is None


@pytest.mark.parametrize("gui_first", [False, True])
def test_writer_without_a_startup_sweep_protects_its_running_job(tmp_path, gui_first):
    path = tmp_path / "history.db"
    with HistoryDB(path) as cli:
        with HistoryDB(path) as gui:
            if gui_first:
                assert gui.mark_interrupted_on_launch() == 0
            cli.insert_transcription("cli.wav")
            if not gui_first:
                assert gui.mark_interrupted_on_launch() is None
        with HistoryDB(path) as reopened:
            assert reopened.mark_interrupted_on_launch() is None
            assert reopened.list_transcriptions()[0]["status"] == "running"
    with HistoryDB(path) as reopened:
        assert reopened.mark_interrupted_on_launch() == 1


def test_reopening_first_window_does_not_interrupt_second_windows_live_job(tmp_path):
    path = tmp_path / "history.db"
    source = tmp_path / "meeting.wav"
    source.touch()
    with ExitStack() as remaining:
        with HistoryDB(path) as first:
            assert first.mark_interrupted_on_launch() == 0
            second = remaining.enter_context(HistoryDB(path))
            assert second.mark_interrupted_on_launch() is None
            second.insert_transcription(str(source))
        # Only the window that held the initial lock has quit.
        with HistoryDB(path) as reopened:
            reopened.mark_interrupted_on_launch()
            row, = second.list_transcriptions()
            assert row["status"] == "running"


def test_later_window_protects_downloads_until_the_next_solo_launch(tmp_path):
    path = tmp_path / "history.db"
    with HistoryDB(path) as last:
        with HistoryDB(path) as first, HistoryDB(path) as middle:
            assert first.mark_interrupted_on_launch() == 0
            assert middle.mark_interrupted_on_launch() is None
            assert last.mark_interrupted_on_launch() is None
            last.insert_download("https://example.org/talk")
        with HistoryDB(path) as reopened:
            assert reopened.mark_interrupted_on_launch() is None
            assert last.list_downloads()[0]["status"] == "running"
    with HistoryDB(path) as solo:
        assert solo.mark_interrupted_on_launch() == 1
        assert solo.list_downloads()[0]["status"] == "interrupted"


@pytest.mark.parametrize("where", ["listing", "open"])
def test_incomplete_slot_scan_cannot_interrupt_a_live_writer(tmp_path, monkeypatch, where):
    path = tmp_path / "history.db"
    with HistoryDB(path) as first, HistoryDB(path) as second:
        assert first.mark_interrupted_on_launch() == 0
        first.insert_transcription(str(tmp_path / "talk.wav"))
        denied = Mock(side_effect=PermissionError("busy"))
        with monkeypatch.context() as patch:
            if where == "listing":
                patch.setattr(type(path), "iterdir", denied)
            else:
                patch.setattr(second, "_lock_slot", denied)
            assert second.mark_interrupted_on_launch() is None
            assert not second.claim_instance_lock()
        assert first.list_transcriptions()[0]["status"] == "running"
        assert not second.claim_instance_lock()


def test_persistent_lock_denial_tries_only_one_new_slot(tmp_path, monkeypatch):
    with HistoryDB(tmp_path / "history.db") as db:
        denied = Mock(side_effect=[None, None, AssertionError("unbounded lock attempts")])
        monkeypatch.setattr(db, "_lock_slot", denied)
        assert db.mark_interrupted_on_launch() is None
        assert denied.call_count == 2


@pytest.mark.parametrize("when", ["prompt", "decline", "loading"])
def test_resume_rechecks_other_windows_before_acting(tmp_path, monkeypatch, when):
    source = tmp_path / "talk.wav"
    source.touch()
    path = tmp_path / "history.db"
    with HistoryDB(path) as first, HistoryDB(path) as second:
        first.insert_transcription(str(source))
        assert first.mark_interrupted_on_launch() == 1
        def reload(ready, **kw):
            assert second.mark_interrupted_on_launch() is None
            ready()

        def ask(*args, **kw):
            if when == "decline":
                assert second.mark_interrupted_on_launch() is None
            return when == "loading"

        if when == "prompt":
            assert second.mark_interrupted_on_launch() is None
        prompt = Mock(side_effect=ask)
        monkeypatch.setattr("app.app.messagebox.askyesno", prompt)
        app = _app(history=first, _history_owner=True, _when_worker_ready=reload)
        App._maybe_offer_crash_resume(app)
        assert prompt.call_count == int(when != "prompt")
        assert not app.queue and first.list_interrupted_transcriptions()


@pytest.mark.parametrize("complete", [True, False])
@pytest.mark.parametrize("case", ["plain", "model", "sample", "claimed", "locked", "quit", "failure", "exit_claimed"])
def test_worker_outcome_after_history_fallback(tmp_path, complete, case):
    from app.services import transcription_service as service
    from tests.core.test_worker_lifecycle_c251b import _svc

    source = tmp_path / "گفت‌وگو.wav"
    source.touch()
    t = TranscriptionTask(str(source))
    with HistoryDB(tmp_path / "jobs.db") as db:
        row, = db.record_waiting_batch([(str(source), "", "transcribe", {})],
                                       waiting_model="tiny" if case == "model" else "",
                                       sample=case == "sample")
        t.waiting_history_id = t.history_id = row
        app = _app(history=db, queue=[t], show_last_result=Mock(), note_job_success=Mock(),
                   note_finished_language=Mock(), app_config={"output_formats": ["txt"]})
        svc = app.transcription_service = _svc(app)
        svc.start_worker()
        worker, = app.workers
        worker["ready"] = True
        svc._dispatch_command_async = svc._send_command_async = Mock()
        svc._history_insert_failures[id(t)] = service._MAX_HISTORY_INSERT_ATTEMPTS - 1
        db._conn.execute("PRAGMA query_only=ON")
        svc.dispatch_waiting()
        db._conn.execute("PRAGMA query_only=OFF")
        assert t.history_id == 0 and t.status == "running"
        callbacks = []
        app.after = lambda ms, cb: callbacks.append(cb) if ms == 1000 else None
        app._dismiss_waiting_resume = lambda task: App._dismiss_waiting_resume(app, task)
        if case in ("claimed", "exit_claimed"):
            db.insert_transcription(str(source), waiting_id=row)
            if case == "claimed":
                db.finish_transcription(row, "finished", ["other.txt"])
        if case == "locked":
            db._conn.execute("PRAGMA query_only=ON")
        if case != "failure":
            App.cancel(app, t)
        if case == "quit":
            db._conn.execute("PRAGMA query_only=ON")
        out = source.with_suffix(".txt")
        out.write_text("سلام", encoding="utf-8")
        kind = "error" if case == "failure" else "done"
        app.worker_events.put(dict(event=kind, _worker_id=1, _token=worker["token"],
                                   task_id=task_correlation_id(t), outputs=[str(out)] if complete else []))
        expected = "finished" if complete else "error" if case == "failure" else "cancelled"
        if case in ("model", "sample", "exit_claimed"):
            app.worker_events.put(dict(event="worker_exit", _worker_id=1, _token=worker["token"]))
            assert svc.settle_done_on_exit() == int(complete and case != "exit_claimed")
            assert not db.model_waits()
        else:
            svc.poll()
            assert t.status == expected
        db._conn.execute("PRAGMA query_only=OFF")
        if case == "quit":
            app._closing = True
            svc.settle_done_on_exit(wait_s=0)
        else:
            for callback in list(callbacks):
                callback()

    with HistoryDB(tmp_path / "jobs.db") as db:
        saved, = db.list_transcriptions()
        if case == "exit_claimed":
            assert saved["status"] == "running" and not saved["output_paths"]
            return
        if case == "claimed":
            assert saved["status"] == "finished" and saved["output_paths"] == ["other.txt"]
            return
        assert saved["status"] == expected
        assert saved["output_paths"] == ([str(out)] if complete else [])
