"""Queue painting and dispatch under a blocked History transaction."""
from queue import Queue
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from app.app import App
from app.services.download_service import DownloadService
from core.history import HistoryDB
from tests.app.test_download_restart import request


def window(db, monkeypatch):
    monkeypatch.setattr("app.app.script_fonts.tree_row_tags", lambda *a, **kw: ())
    app = SimpleNamespace(
        history=db, download_tree=MagicMock(), download_queue=[], download_current=None,
        download_events=Queue(), log=Mock(), _selected_downloads=list,
        _download_row_progress=lambda t: t.progress, _row_progress_text=lambda *a: "",
        fmt_time=lambda t: "", _auto_select_running_download=Mock(), _refresh_window_title=Mock(),
        _ensure_animation=Mock(), _update_download_action_bar=Mock(),
    )
    app.refresh_download_queue = lambda: App.refresh_download_queue(app)
    app.download_service = DownloadService(app)
    return app


def pump(service, ready):
    end = time.monotonic() + 5
    while not ready() and time.monotonic() < end:
        service.poll_behind_window()
        service.process_queue()
        time.sleep(.005)
    assert ready()


@pytest.mark.parametrize("change", ["none", "pause", "cancel", "remove", "language", "retry"])
def test_queue_write_barrier(tmp_path, monkeypatch, change):
    with HistoryDB(tmp_path / "تاریخ‌چه 中文.db") as db:
        app = window(db, monkeypatch)
        service = app.download_service
        task = request(tmp_path)
        app.download_queue.append(task)
        started = threading.Event()
        dispatched = []
        service._run_task = lambda row, gen: dispatched.append((row.history_id, db.list_downloads()))
        release = threading.Event()
        writes = []
        attempts = []
        save = db.queue_downloads

        def slow(changes):
            writes.append(threading.current_thread())
            attempts.append(time.monotonic())
            started.set()
            if not release.wait(2) or (change == "retry" and len(writes) == 1):
                raise OSError("busy")
            return save(changes)

        monkeypatch.setattr(db, "queue_downloads", slow)
        try:
            app.refresh_download_queue()
            assert started.wait(1) and threading.current_thread() not in writes
            app.refresh_download_queue()
            service.process_queue()
            assert task.status == "waiting" and not task.history_id and not dispatched
            if change == "pause":
                task.status, task.paused = "paused", True
            elif change == "cancel":
                task.status, task.cancelled = "cancelled", True
            elif change == "remove":
                App.remove_download(app, task)
            elif change == "language":
                assert service.offer_saved(request(tmp_path, "fa"))
            app.refresh_download_queue()
            assert len(writes) == 1
        finally:
            release.set()
        if change in ("pause", "cancel", "remove"):
            service.save_before_exit()
            assert not dispatched and len(db.list_downloads()) == 1
            assert db.list_downloads()[0]["status"] == ("paused" if change == "pause" else "cancelled")
        else:
            pump(service, lambda: bool(dispatched))
            (row, (record,)), = dispatched
            assert record["id"] == row == task.history_id > 0
            assert len(writes) == (1 if change == "none" else 2)
            if change == "retry":
                assert attempts[1] - attempts[0] >= 1
            if change == "language":
                assert '"transcribe_language": "fa"' in record["queue_options"]
        assert threading.current_thread() not in writes


def test_unwritable_history_does_not_hold_up_downloads(tmp_path, monkeypatch):
    with HistoryDB(tmp_path / "full.db") as db:
        app = window(db, monkeypatch)
        service = app.download_service
        first, second = request(tmp_path), request(tmp_path / "ไทย")
        app.download_queue.extend((first, second))
        save = db.queue_downloads
        monkeypatch.setattr(db, "queue_downloads", Mock(side_effect=OSError("disk is full")))
        service._run_task = Mock()
        app.refresh_download_queue()
        pump(service, lambda: app.download_current is first)
        assert second.status == "waiting" and app.log.call_count == 1
        service._start_history(first)
        monkeypatch.setattr(db, "queue_downloads", save)
        pump(service, lambda: bool(second.saved_queue_state))
        rows = db.list_downloads()
        assert len(rows) == 2 and {r["id"] for r in rows} == {first.history_id, second.history_id}
        assert not service._failed_saves and app.download_current is first


@pytest.mark.parametrize("case", ["private link", "no history", "bad options"])
def test_a_row_that_is_never_saved_does_not_block_the_queue(tmp_path, monkeypatch, case):
    with HistoryDB(tmp_path / "kept.db") as db:
        app = window(db, monkeypatch)
        service = app.download_service
        first, second = request(tmp_path), request(tmp_path / "ไทย")
        if case == "private link":
            first.url = "https://user:pass@example.org/clip"
        elif case == "no history":
            app.history = None
        else:
            options = "app.services.download_service._queue_options"
            monkeypatch.setattr(options, Mock(side_effect=ValueError("not storable")))
        first.queue_options_dirty = True  # as after adding the same link again with other options
        app.download_queue.extend((first, second))
        service._run_task = Mock()
        app.refresh_download_queue()
        pump(service, lambda: app.download_current is first)
        first.status, app.download_current = "finished", None
        pump(service, lambda: app.download_current is second)


def test_deleted_pause_does_not_block_saved_neighbour(tmp_path, monkeypatch):
    with HistoryDB(tmp_path / "paused.db") as db:
        app = window(db, monkeypatch)
        service = app.download_service
        stale, next_job = request(tmp_path), request(tmp_path / "ไทย")
        app.download_queue.extend((stale, next_job))
        service.save_queue()
        with db._txn() as conn:
            conn.execute("DELETE FROM downloads WHERE id=?", (stale.history_id,))
        stale.status, stale.paused = "paused", True
        calls = Mock(wraps=db.queue_downloads)
        monkeypatch.setattr(db, "queue_downloads", calls)
        service._run_task = Mock()
        app.refresh_download_queue()
        for _ in range(10):
            service.process_queue()
            time.sleep(.02)
        service.flush_pending_queue()
        assert calls.call_count == 1
        assert app.download_current is next_job and not stale.saved_queue_state
        assert len(db.list_downloads()) == 1


def test_cleared_resume_needs_a_new_decision(tmp_path, monkeypatch):
    with HistoryDB(tmp_path / "waiting.db") as db:
        app = window(db, monkeypatch)
        service = app.download_service
        task = request(tmp_path)
        app.download_queue.append(task)
        task.status, task.paused = "paused", True
        service.save_queue()
        with db._txn() as conn:
            conn.execute("DELETE FROM downloads")
        service._run_task = Mock()
        App.resume_download(app, task)
        pump(service, lambda: task.status == "paused")
        assert not db.list_downloads() and not app.download_current
        assert app.download_tree.item.called
        App.resume_download(app, task)
        pump(service, lambda: app.download_current is task)
        assert db.list_downloads()[0]["id"] == task.history_id

def test_exit_under_external_writer(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing

    path = tmp_path / "تاریخ‌چه.db"
    with HistoryDB(path) as db, closing(sqlite3.connect(path)) as other:
        app = window(db, monkeypatch)
        svc = app.download_service
        task = request(tmp_path, "fa")
        app.download_queue.append(task)
        other.execute("BEGIN IMMEDIATE")
        start = time.monotonic()
        app.refresh_download_queue()
        svc.flush_pending_queue()
        svc.save_before_exit()
        assert time.monotonic() - start < 2
        assert task.queue_options_dirty and not task.saved_queue_state
        other.rollback()
        svc.save_queue()
        assert task.saved_queue_state == "waiting"
