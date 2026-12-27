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


@pytest.mark.parametrize("live", [False, True])
def test_distinct_choices(queue, tmp_path, live):
    path = next(jobs(tmp_path)).file_path
    requests = [(0, None, "transcribe"), (1, None, "transcribe"), (1, 3, "transcribe"), (1, None, "translate")]
    for track, start, kind in requests:
        task = TranscriptionTask(path)
        task.audio_track, task.clip_start, task.whisper_task = track, start, kind
        queue.history.record_waiting_batch([(path, "", kind, task_run_options(task, dispatched=True))])
    queue.history.mark_interrupted_on_launch()
    if live:
        active = TranscriptionTask(path)
        active.audio_track = 0
        queue.queue.append(active)
    ui.App._maybe_offer_crash_resume(queue)
    assert [(t.audio_track, t.clip_start, t.whisper_task) for t in queue.queue] == requests


@pytest.mark.parametrize("stamp", ["known", "nested", "unknown"])
def test_replaced_take(queue, tmp_path, stamp):
    from app.services.folder_scan import scan

    task = next(jobs(tmp_path))
    if stamp == "nested":
        task.source_digest = "a" * 64
    options = task_run_options(task, dispatched=True) if stamp != "unknown" else {}
    row = queue.history.insert_transcription(task.file_path, run_options=options)
    out = tmp_path / "saved.txt"
    out.write_text("speech")
    queue.history.finish_transcription(row, "finished", [str(out)])
    assert task.file_path in scan([str(tmp_path)], history=queue.history).done
    with open(task.file_path, "ab") as audio:
        audio.write(b"new")
    assert (task.file_path in scan([str(tmp_path)], history=queue.history).done) == (stamp == "unknown")


def test_remove_rejected(queue, tmp_path):
    from app.services.transcription_service import _end_unstarted

    task, other, _ = jobs(tmp_path)
    ui._queue_approved(queue, task)
    ui._queue_approved(queue, other)
    task.status = "error"
    task.resume_interrupted_ids = (other.history_id,)
    _end_unstarted(queue, task)
    ui.App.remove_task(queue, task)
    assert task.resume_interrupted_ids == (other.history_id,)
    assert [t.file_path for t in recover(queue)] == [other.file_path]


@pytest.mark.parametrize("direction", [-1, 0, 1])
def test_move_restart(queue, tmp_path, direction):
    for task in jobs(tmp_path):
        ui._queue_approved(queue, task)
    ui.App.move_waiting(queue, direction, queue.queue[0 if direction == 1 else -1])
    expected = [t.file_path for t in queue.queue]
    assert [t.file_path for t in recover(queue)] == expected

def test_remove_replacement(queue, tmp_path):
    old = next(jobs(tmp_path))
    old.status = "error"
    retry = TranscriptionTask(old.file_path)
    retry.replaced_task = old
    queue._release_waiting_download = Mock()
    ui._queue_approved(queue, retry)
    ui.App.remove_task(queue, retry)
    assert queue.queue == [old]
    assert queue.history.list_transcriptions()[0]["status"] == "cancelled"


def test_model_wait_order(queue, tmp_path):
    tasks = list(jobs(tmp_path))
    ids = queue.history.record_waiting_batch([(t.file_path, "", "transcribe", {}) for t in tasks],
                                             waiting_model="tiny")
    for task, row in zip(tasks, ids):
        task.waiting_history_id = task.history_id = row
    queue.queue.extend(tasks)
    ui.App.move_waiting(queue, 0, tasks[-1])
    assert [r["id"] for r in queue.history.model_waits()] == [ids[2], ids[0], ids[1]]

@pytest.mark.parametrize("clear", [False, True])
def test_remove_load_error(queue, tmp_path, clear):
    task = next(jobs(tmp_path))
    task.waiting_history_id, = queue.history.record_waiting_batch(
        [(task.file_path, "", "transcribe", {})], waiting_model="tiny")
    task.status = "error"
    task.resume_interrupted_ids = (99,)
    queue.queue.append(task)
    if clear:
        ui.App.clear_completed(queue)
    else:
        ui.App.remove_task(queue, task)
    assert not queue.history.model_waits()
    assert task.resume_interrupted_ids == (99,)
