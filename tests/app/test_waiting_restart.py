"""Durability of accepted waiting jobs across a launch sweep."""
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import app as ui
from core.history import HistoryDB
from core.media_audio import repair_identity
from core.task import TranscriptionTask, task_run_options


@pytest.fixture
def queue(tmp_path, monkeypatch):
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    with HistoryDB(tmp_path / "history.db") as db:
        yield SimpleNamespace(history=db, queue=[], _history_owner=True, log=Mock(), refresh=Mock(),
                              show_task_in_queue=Mock(), nb=Mock(), t2=None, _when_worker_ready=lambda cb, **kw: cb(),
                              _run_input_check=lambda work, done: done(work()), _launch_download_ids=set())


def jobs(tmp_path):
    for name in ("گفت‌وگو", "中文", "test"):
        path = tmp_path / (name + ".wav")
        path.write_bytes(b"audio")
        task = TranscriptionTask(str(path))
        task.source_identity = repair_identity(path)
        yield task


def recover(app):
    app.history.mark_interrupted_on_launch()
    app.queue.clear()
    ui.App._maybe_offer_crash_resume(app)
    return app.queue


def test_single_saved_before_append(queue, tmp_path, monkeypatch):
    task, other, _ = jobs(tmp_path)
    original = queue.history.record_waiting_batch

    def save(rows):
        assert not queue.queue
        return original(rows)

    monkeypatch.setattr(queue.history, "record_waiting_batch", save)
    ui._queue_approved(queue, task)
    assert task.waiting_history_id == task.history_id > 0
    assert [t.file_path for t in recover(queue)] == [task.file_path]
    assert len(queue.history.list_transcriptions()) == 1
    monkeypatch.setattr(queue.history, "record_waiting_batch", Mock(side_effect=sqlite3.Error()))
    ui._queue_approved(queue, other)
    assert "not remembered" in queue.log.call_args.args[0].person
