"""Durability of accepted waiting jobs across a launch sweep."""
import sqlite3
import time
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
    if stamp == "unknown":  # a row of an older release
        with queue.history._txn() as conn:
            conn.execute("UPDATE transcriptions SET source_stamp=NULL WHERE id=?", (row,))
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


@pytest.mark.parametrize("quit_now", [False, True])
@pytest.mark.parametrize("batch", [False, True])
def test_quit_during_load_preserves_add_order(queue, tmp_path, monkeypatch, quit_now, batch):
    from tests.app.test_quit_during_job import _exit_fake, _patch_teardown
    _patch_teardown(monkeypatch)
    first, second, third = jobs(tmp_path)
    app = _exit_fake(queue.history, [], [])
    app.nb, app.t2, app.pb, app.refresh, app.log = Mock(), None, {}, Mock(), Mock()
    app._same_job_active = ui.App._same_job_active.__get__(app)
    asked = Mock(return_value=quit_now)
    monkeypatch.setattr(ui.messagebox, "askyesno", asked)
    loads = []

    def load():
        loads.append(1)
        if len(loads) == 1:
            ui.App._enqueue_checked_file(app, third)
            ui.App.on_exit(app)
        return not app._closing

    app._ensure_transcribe_ready = load
    if batch:
        ui.App._enqueue_checked_batch(app, [first, second])
    else:
        ui.App._enqueue_checked_file(app, first)
    asked.assert_called_once()
    assert loads == [1]
    expected = [first, second, third] if batch else [first, third]
    assert app.queue == ([] if quit_now else expected)
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    queue.history.close()
    with HistoryDB(tmp_path / "history.db") as reopened:
        queue.history = reopened
        assert [t.file_path for t in recover(queue)] == [t.file_path for t in expected]


def test_quit_while_watch_loads_keeps_only_stable_files(queue, tmp_path, monkeypatch):
    from tests.app.test_file_input import _watch_app
    from tests.app.test_quit_during_job import _exit_fake, _patch_teardown
    _patch_teardown(monkeypatch)
    ready = []
    app, timer = _watch_app(ready)
    vars(app).update(vars(_exit_fake(queue.history, [], [])))
    first, changed, last = jobs(tmp_path)
    for task in (first, changed):
        ui.App._enqueue_watched_file(app, task.file_path)
        timer.run_all()
    with open(changed.file_path, "ab") as stream:
        stream.write(b"more")
    asked = Mock(return_value=True)
    monkeypatch.setattr(ui.messagebox, "askyesno", asked)
    app._ensure_transcribe_ready = lambda: ui.App.on_exit(app)
    time.sleep(0.05)  # the Windows clock steps by 16 ms: the last file must arrive later than the first
    ui.App._enqueue_checked_file(app, last)
    asked.assert_called_once()
    assert not app.queue
    with HistoryDB(tmp_path / "history.db") as db:
        queue.history = db
        restored = recover(queue)
        assert [t.file_path for t in restored] == [first.file_path, last.file_path]
        with open(first.file_path, "ab") as stream:
            stream.write(b"replacement")
        assert not ui.source_unchanged(restored[0])


def test_rerun_batch(queue, tmp_path, monkeypatch):
    import threading
    import time

    queue.app_config = {}
    queue.transcription_service = SimpleNamespace(ensure_worker_ready=lambda ui: True)
    tasks = list(jobs(tmp_path))
    for task in tasks:
        task.status = "finished"
    calls = []
    original = queue.history.record_waiting_batch

    def save(rows):
        calls.append((threading.current_thread(), len(queue.queue)))
        return original(rows)

    monkeypatch.setattr(queue.history, "record_waiting_batch", save)
    callbacks = []
    queue.after = lambda ms, fn: callbacks.append(fn)
    ui.App._start_reruns(queue, tasks + tasks)
    ui.App._start_reruns(queue, tasks)
    deadline = time.monotonic() + 5
    while callbacks:
        assert time.monotonic() < deadline
        time.sleep(.01)
        callbacks.pop(0)()
    assert len(calls) == 1 and calls[0][0] is not threading.current_thread()
    assert calls[0][1] == 0
    assert [t.file_path for t in queue.queue] == [t.file_path for t in tasks]
    assert all(t.waiting_history_id for t in queue.queue)


def test_clear_during_rerun(queue, tmp_path, monkeypatch):
    import threading

    queue.app_config = {}
    queue.transcription_service = SimpleNamespace(ensure_worker_ready=lambda ui: True)
    first, second, third = jobs(tmp_path)
    first.status, second.status, third.status = "error", "finished", "finished"
    first.waiting_history_id = 7
    queue.queue.extend([first, second, third])
    release = threading.Event()
    callbacks = []
    queue.after = lambda ms, fn: callbacks.append(fn)
    monkeypatch.setattr(queue.history, "record_waiting_batch", lambda rows: [8] if release.wait(5) else [])
    dismissed = Mock()
    monkeypatch.setattr(ui.App, "_dismiss_waiting_resume", dismissed)
    try:
        ui.App._start_reruns(queue, [first, second])
        ui.App.remove_task(queue, first)
        ui.App.clear_completed(queue)
        dismissed.assert_not_called()
        assert queue.queue == [first, second]
    finally:
        release.set()


def test_scan_during_rerun(queue, tmp_path):
    from app.services.folder_scan import source_key

    task = next(jobs(tmp_path))
    task.folder_source_key = source_key(task.file_path)
    queue._saving_reruns = {1: TranscriptionTask(task.file_path)}
    queue._closing = False
    queue.pb = {}
    ui.App._commit_checked_batch(queue, [task], ui._model_selection(queue))
    assert not queue.queue


def test_smaller_model_during_rerun(queue, tmp_path, monkeypatch):
    from app.services import transcription_service

    queue.app_config = {}
    queue._closing = False
    task = next(jobs(tmp_path))
    task.status = "error"
    queue.queue = [task]
    queue._saving_reruns = {id(task): TranscriptionTask(task.file_path)}
    monkeypatch.setattr(transcription_service, "plan_smaller_model_retry", lambda *args: SimpleNamespace(smaller_model="small"))
    monkeypatch.setattr(ui, "show_error", Mock())
    monkeypatch.setattr(ui.messagebox, "askyesno", Mock(return_value=False))
    ui.App._retry_with_smaller_model(queue, task)
    ui.messagebox.askyesno.assert_not_called()

@pytest.mark.parametrize("status", ["finished", "cancelled"])
def test_rerun_captures_current_recording(queue, tmp_path, monkeypatch, status):
    import threading
    import time
    from pathlib import Path
    from core.task import source_unchanged

    old, other, alias = jobs(tmp_path)
    alias.file_path = str(tmp_path / "alias.wav")
    Path(alias.file_path).hardlink_to(old.file_path)
    alias.status = status
    queue.refresh_download_queue = Mock()
    old.download_id = 10
    queue.download_queue = [SimpleNamespace(history_id=10, saved_path=old.file_path,
                                            status="finished", transcript_error="failed")]
    old.status = other.status = status
    queue.queue.extend([old, other, alias])
    queue.app_config = {}
    queue.transcription_service = SimpleNamespace(ensure_worker_ready=lambda ui: True)
    callbacks = []
    queue.after = lambda ms, fn: callbacks.append(fn)
    path = Path(old.file_path)
    path.write_bytes(b"chosen before re-run")
    expected = repair_identity(path)
    queue._closing = False
    queue.post_to_main = callbacks.append
    queue._run_input_check = ui.App._run_input_check.__get__(queue)
    reads = []
    stat = ui.os.stat

    def observe(name, *args, **kwargs):
        if str(name) in (old.file_path, other.file_path):
            reads.append(threading.current_thread())
        return stat(name, *args, **kwargs)

    monkeypatch.setattr(ui.os, "stat", observe)
    ui.App._bulk_rerun(queue, [old, other, alias])
    deadline = time.monotonic() + 5
    while not any(t.status == "waiting" for t in queue.queue):
        assert time.monotonic() < deadline
        time.sleep(.005)
        if callbacks:
            callbacks.pop(0)()
    assert threading.current_thread() not in reads
    fresh, control = queue.queue[-2:]
    assert fresh.source_download is queue.download_queue[0]
    assert fresh.source_identity == expected
    assert source_unchanged(fresh, refresh=True)
    path.write_bytes(b"replacement")
    assert not source_unchanged(fresh, refresh=True)
    assert source_unchanged(control, refresh=True)


def test_bad_filename_keeps_neighbours(queue, tmp_path):
    first, last, _ = jobs(tmp_path)
    bad = TranscriptionTask("bad\udcff.wav")
    ui._remember_waiting(queue, [first, bad, last])
    assert first.history_id and not bad.history_id and last.history_id > first.history_id
    assert queue.log.called
    assert [t.file_path for t in recover(queue)] == [first.file_path, last.file_path]

@pytest.mark.parametrize("reason", ["model", "source"])
def test_refused_waiting_job_records_the_queue_error(queue, tmp_path, reason):
    from tests.core.test_worker_lifecycle_c251b import _app, _svc

    job = next(jobs(tmp_path))
    app = _app(history=queue.history)
    ui._queue_approved(app, job)
    if reason == "model":
        job.queue_selection = "previous"
    else:
        with open(job.file_path, "ab") as recording:
            recording.write(b"changed")
    service = _svc(app)
    service.start_worker()
    app.workers[0]["ready"] = True
    service.dispatch_waiting()
    row, = queue.history.list_transcriptions()
    assert job.status == row["status"] == "error"
    assert job.error_reason and row["error"] == job.error_reason
    assert not recover(queue)
