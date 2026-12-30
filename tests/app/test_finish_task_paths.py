"""Parent-side outcomes for finished work (no Tk window): a second worker's
startup failure, a Cancel that arrives after the files were written, a locked
history database at finish time, and a worker ``error`` event after the files
exist. Each test states its scenario in the docstring.
"""
from __future__ import annotations

import hashlib
import queue
import sqlite3
import time
from types import SimpleNamespace

import pytest

import app.services.transcription_service as ts
from app.services.transcription_service import TranscriptionService
from core.history import HistoryDB
from core.task import TranscriptionTask


class _Calls:
    def __init__(self) -> None:
        self.shown: list = []
        self.logs: list[str] = []
        self.modals: list = []
        self.questions = 0

    def ask(self) -> bool:
        self.questions += 1
        return True


def _app(tmp_path, calls: _Calls):
    hist = HistoryDB(tmp_path / "history.db")
    app = SimpleNamespace(
        worker_events=queue.Queue(), workers=[], queue=[],
        app_config={"transcribe_backend": "faster_whisper", "output_formats": ["srt", "json"]},
        after=lambda *a, **k: None, log=calls.logs.append,
        update_overall_progress=lambda: None, refresh=lambda: None,
        refresh_download_queue=lambda: None, model_status=lambda m: None,
        show_last_result=calls.shown.append, note_job_success=lambda: None,
        model_setup_running=False,
        ensure_model_with_modal=lambda **k: calls.modals.append(k),
        _ask_model_download=calls.ask,
        history=hist, post_to_main=lambda fn: fn(), status_var=None,
    )
    return app, hist


def _worker(wid: int, token: str, task=None, ready: bool = True):
    return {"id": wid, "process": None, "ready": ready, "task": task, "temporary": False,
            "token": token, "last_event_at": 0.0, "stdin_lock": None}


def _task(path: str, hist: HistoryDB) -> TranscriptionTask:
    t = TranscriptionTask(path)
    t.history_id = hist.insert_transcription(path)
    t.status = "running"
    t.start_time = time.time()
    t.task_id = f"h{t.history_id}"
    return t


def _startup_error(wid: int, token: str) -> dict:
    return {"event": "startup_error", "message": "CUDA out of memory",
            "_token": token, "_worker_id": wid, "_pid": 6}


def test_startup_error_of_second_worker_keeps_healthy_running_job(tmp_path):
    """Worker 2 cannot load a second model copy. Worker 1's running job must
    neither be failed nor hard-stopped, and no download modal may open."""
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)
    stopped: list = []
    svc.stop_all = lambda *a, **k: stopped.append(k)  # type: ignore[method-assign]
    t = _task(str(tmp_path / "long.mp4"), hist)
    w1 = _worker(1, "tok1", t)
    w2 = _worker(2, "tok2", ready=False)
    app.workers.extend([w1, w2])
    app.worker_events.put(_startup_error(2, "tok2"))
    svc.poll()
    assert t.status == "running"
    assert hist.list_transcriptions()[0]["status"] == "running"
    assert app.workers == [w1] and w1["task"] is t
    assert stopped == [] and calls.modals == []


def test_startup_error_of_only_worker_still_fails_task_and_opens_download(tmp_path):
    """No healthy peer: the old teardown stays (task ends as error, workers
    cleared); the person is asked, and a yes opens the required-download modal."""
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    after: list = []
    app.after = lambda ms, fn=None, *a: after.append(fn)
    svc = TranscriptionService(app)
    svc.stop_all = lambda *a, **k: None  # type: ignore[method-assign]
    t = _task(str(tmp_path / "x.mp4"), hist)
    w1 = _worker(1, "tok1", t, ready=False)
    app.workers.append(w1)
    app.worker_events.put(_startup_error(1, "tok1"))
    svc.poll()
    assert t.status == "error"
    assert hist.list_transcriptions()[0]["status"] == "error"
    assert app.workers == []
    for fn in after:
        if callable(fn):
            fn()
    assert calls.questions == 1
    assert calls.modals == [{"mandatory": True}]


def test_load_memory_with_an_assigned_job(tmp_path):
    app, hist = _app(tmp_path, _Calls())
    task = _task(str(tmp_path / "录音.mp4"), hist)
    slot = _worker(1, "tok1", task, ready=False)
    slot.update(model_name="large-v3", spawn_backend="faster_whisper")
    app.workers.append(slot)
    app.worker_events.put(dict(_startup_error(1, "tok1"), observed_code="cuda_out_of_memory"))
    TranscriptionService(app).poll()
    assert task.error_reason == ts.OUT_OF_MEMORY_NOTE and ts.plan_smaller_model_retry(task, {})
    assert hist.list_transcriptions()[0]["status"] == "error"


def test_failed_second_worker_is_not_respawned_in_a_tight_loop(tmp_path):
    """After a second worker failed to start, dispatch must not spawn another
    one next to the live worker until the hold expires."""
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)
    spawned: list = []
    svc.start_worker = lambda *a, **k: spawned.append(k)  # type: ignore[method-assign]
    svc.worker_limit = lambda: 2  # type: ignore[method-assign]
    live = SimpleNamespace(poll=lambda: None, pid=1)
    w1 = _worker(1, "tok1", _task(str(tmp_path / "a.mp4"), hist))
    w1["process"] = live
    app.workers.append(w1)
    waiting = TranscriptionTask(str(tmp_path / "b.mp4"))
    waiting.status = "waiting"
    app.queue.append(waiting)
    svc._spawn_hold_until = time.monotonic() + 30
    svc.dispatch_waiting()
    assert spawned == []
    svc._spawn_hold_until = 0.0
    svc.dispatch_waiting()
    assert len(spawned) == 1


def _cancelled_task_with_done(tmp_path, outputs, no_speech=False):
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)
    t = _task(str(tmp_path / "a.mp4"), hist)
    t.cancelled = True
    t.status = "cancelled"  # app.cancel() did this at click time
    app.workers.append(_worker(1, "tok1", t))
    app.worker_events.put({"event": "done", "task_id": t.task_id, "outputs": outputs,
                           "no_speech": no_speech, "word_count": 1, "audio_duration": 1.0,
                           "_token": "tok1", "_worker_id": 1, "_pid": 5})
    svc.poll()
    return t, hist, calls


def test_cancel_after_outputs_written_ends_finished_with_result_card(tmp_path):
    """Cancel clicked while the worker was writing: the done event carries the
    files, so the run is finished (row, status and result card), not cancelled."""
    out = tmp_path / "a.srt"
    out.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n\n", encoding="utf-8")
    js = tmp_path / "a.json"
    js.write_text("{}", encoding="utf-8")
    t, hist, calls = _cancelled_task_with_done(tmp_path, [str(out), str(js)])
    row = hist.list_transcriptions()[0]
    assert row["status"] == "finished" and row["output_paths"] == [str(out), str(js)]
    assert t.status == "finished" and calls.shown == [t]


def test_cancel_with_only_some_formats_written_stays_cancelled(tmp_path):
    """A partial file set (a cancel during the export steps) is not a result."""
    out = tmp_path / "a.srt"
    out.write_text("partial", encoding="utf-8")
    t, hist, calls = _cancelled_task_with_done(tmp_path, [str(out)])
    assert hist.list_transcriptions()[0]["status"] == "cancelled"
    assert t.status == "cancelled" and calls.shown == []


def test_cancel_without_outputs_stays_cancelled(tmp_path):
    """A normal cancel (checkpoint only, empty outputs) is unchanged."""
    t, hist, calls = _cancelled_task_with_done(tmp_path, [])
    assert hist.list_transcriptions()[0]["status"] == "cancelled"
    assert t.status == "cancelled" and calls.shown == []


def test_cancel_after_no_speech_result_ends_finished(tmp_path):
    """A complete no-speech result (empty outputs, no_speech set) is finished too."""
    t, hist, calls = _cancelled_task_with_done(tmp_path, [], no_speech=True)
    assert hist.list_transcriptions()[0]["status"] == "finished"
    assert t.status == "finished"


def _locked_once(hist, failures: int):
    real = hist.finish_transcription
    state = {"n": 0}

    def flaky(*a, **k):
        state["n"] += 1
        if state["n"] <= failures:
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **k)

    hist.finish_transcription = flaky  # type: ignore[method-assign]
    return state


def _done_event(t, out):
    return {"event": "done", "task_id": t.task_id, "outputs": [str(out)],
            "word_count": 1, "audio_duration": 1.0,
            "_token": "tok1", "_worker_id": 1, "_pid": 5}


def test_locked_history_write_is_retried_and_row_is_finished(tmp_path, monkeypatch):
    """A transient lock at finish time must not leave the row 'running'."""
    monkeypatch.setattr(ts, "_HISTORY_LOCK_RETRY_DELAYS", (0.0, 0.0, 0.0))
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)
    out = tmp_path / "b.srt"
    out.write_text("x", encoding="utf-8")
    t = _task(str(tmp_path / "b.mp4"), hist)
    app.workers.append(_worker(1, "tok1", t))
    state = _locked_once(hist, failures=2)
    app.worker_events.put(_done_event(t, out))
    svc.poll()
    assert state["n"] == 3
    assert t.status == "finished" and calls.shown == [t]
    assert hist.list_transcriptions()[0]["status"] == "finished"


def test_persistent_lock_still_reports_finished_and_logs_loudly(tmp_path, monkeypatch, caplog):
    """When the lock outlasts the retries the files are still reported as
    done and the failure is logged at error level."""
    monkeypatch.setattr(ts, "_HISTORY_LOCK_RETRY_DELAYS", (0.0, 0.0, 0.0))
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)
    out = tmp_path / "b.srt"
    out.write_text("x", encoding="utf-8")
    t = _task(str(tmp_path / "b.mp4"), hist)
    app.workers.append(_worker(1, "tok1", t))
    state = _locked_once(hist, failures=99)
    app.worker_events.put(_done_event(t, out))
    with caplog.at_level("ERROR"):
        svc.poll()
    assert state["n"] == 4  # first try + 3 retries
    assert t.status == "finished" and calls.shown == [t]
    assert any("History record update failed" in r.getMessage() for r in caplog.records)


def _error_event(t, outputs, message="post step failed"):
    ev = {"event": "error", "task_id": t.task_id, "message": message,
          "_token": "tok1", "_worker_id": 1, "_pid": 5}
    if outputs is not None:
        ev["outputs"] = outputs
    return ev


def test_error_event_after_complete_outputs_is_salvaged_as_finished(tmp_path):
    """A late worker failure after the files were written keeps the transcript."""
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)
    out = tmp_path / "e.srt"
    out.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n\n", encoding="utf-8")
    t = _task(str(tmp_path / "e.mp4"), hist)
    app.workers.append(_worker(1, "tok1", t))
    app.worker_events.put(_error_event(t, [str(out)]))
    svc.poll()
    row = hist.list_transcriptions()[0]
    assert row["status"] == "finished" and row["output_paths"] == [str(out)]
    assert t.status == "finished" and calls.shown == [t]
    assert "post step failed" in t.recovery_note


def test_error_event_with_missing_output_file_stays_an_error(tmp_path):
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)
    t = _task(str(tmp_path / "e.mp4"), hist)
    app.workers.append(_worker(1, "tok1", t))
    app.worker_events.put(_error_event(t, [str(tmp_path / "gone.srt")]))
    svc.poll()
    assert t.status == "error" and calls.shown == []
    assert hist.list_transcriptions()[0]["status"] == "error"


def test_error_event_without_outputs_is_unchanged(tmp_path):
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)
    (tmp_path / "e.srt").write_text("x", encoding="utf-8")  # an old file must not count
    t = _task(str(tmp_path / "e.mp4"), hist)
    app.workers.append(_worker(1, "tok1", t))
    app.worker_events.put(_error_event(t, None))
    svc.poll()
    assert t.status == "error" and calls.shown == []


def test_startup_error_handler_survives_a_failing_retire(tmp_path, monkeypatch):
    """If retiring the failed worker raises (UI refresh), the handler must not
    raise: the failed worker is dropped and the healthy job keeps running."""
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)

    def boom(worker):
        raise AttributeError("status_var")

    monkeypatch.setattr(svc, "retire_worker", boom)
    t = _task(str(tmp_path / "long.mp4"), hist)
    w1 = _worker(1, "tok1", t)
    w2 = _worker(2, "tok2", ready=False)
    app.workers.extend([w1, w2])
    app.worker_events.put(_startup_error(2, "tok2"))
    svc.poll()
    assert app.workers == [w1] and t.status == "running"


def test_failed_worker_process_is_stopped_even_if_the_refresh_raises(tmp_path, monkeypatch):
    """The real retire_worker clears the process reference before its UI
    refresh; when that refresh raises the process must still be stopped."""
    calls = _Calls()
    app, hist = _app(tmp_path, calls)  # status_var=None: the refresh raises
    svc = TranscriptionService(app)
    stopped: list = []
    monkeypatch.setattr(svc, "_stop_in_background", lambda w, p: stopped.append(p))
    alive = SimpleNamespace(poll=lambda: None, pid=11)
    bad_proc = SimpleNamespace(poll=lambda: None, pid=12)
    t = _task(str(tmp_path / "long.mp4"), hist)
    w1 = _worker(1, "tok1", t)
    w1["process"] = alive
    w2 = _worker(2, "tok2", ready=False)
    w2["process"] = bad_proc
    app.workers.extend([w1, w2])
    app.worker_events.put(_startup_error(2, "tok2"))
    svc.poll()
    assert app.workers == [w1] and t.status == "running"
    assert stopped == [bad_proc]


def test_done_with_unavailable_output_keeps_paths_without_success(tmp_path, monkeypatch):
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    svc = TranscriptionService(app)
    monkeypatch.setattr(svc, "_post_usage_stats", lambda *a, **kw: None)
    task = _task(str(tmp_path / "中文.mp3"), hist)
    task.output_formats = ["srt"]
    app.workers.append(_worker(1, "tok1", task))
    out = tmp_path / "中文.srt"
    out.write_text("می‌شود", encoding="utf-8")
    event = _done_event(task, out)
    out.rename(out.with_suffix(".kept"))
    app.worker_events.put(event)
    svc.poll()
    row = hist.list_transcriptions()[0]
    assert task.status == row["status"] == "error"
    assert not calls.shown and row["output_paths"] == [str(out)]
    assert "reconnect" in row["error"].lower()


def test_watchdog_checks_publication_off_event_thread():
    import threading
    from tests.core.test_worker_lifecycle_c251b import _app
    from tests.core.test_hard_worker_death_resume import _Dead

    app = _app()
    svc = TranscriptionService(app)
    caller = threading.get_ident()
    checks = []
    def collect():
        checks.append(threading.get_ident())
        return {}

    app.workers.append(dict(task=SimpleNamespace(run_id="0123456789abcdef"), process=_Dead(),
                            id=1, dead_since=0, collect_exit_clue=collect))
    svc._expire_dead_workers(svc.DEAD_WORKER_GRACE_S + 1)
    assert app.worker_events.get(timeout=5)["event"] == "worker_exit"
    assert len(checks) == 1 and checks[0] != caller


@pytest.mark.parametrize("recover", [
    "write", "exit", "restart", "temp-full", "shutdown", "lost-done", "stale", "template", "earlier",
    "changed", "missing", "foreign", "no-proof", "damaged", "tampered", "queued", "partial",
])
def test_finished_during_full_history(tmp_path, monkeypatch, recover):
    from app import app as ui
    from core import output_receipt, transcriber, worker as engine, worker_exit
    from core.task import task_run_options

    app, hist = _app(tmp_path, _Calls())
    app.note_finished_language = lambda task: None
    app._launch_download_ids = []
    media = tmp_path / "می‌خوانم.wav"
    media.write_bytes(b"audio")
    task = TranscriptionTask(str(media))
    if recover == "earlier":
        old = TranscriptionTask(task.file_path)
        hist.insert_transcription(task.file_path, run_options=task_run_options(old, dispatched=True))
    task.history_id = hist.insert_transcription(task.file_path, run_options=task_run_options(task, dispatched=True))
    task.status = "running"
    task.task_id = "h1"
    task.start_time = time.time()
    out = media.with_suffix(".srt")
    if recover == "template":
        out = tmp_path / "字幕" / out.name
        out.parent.mkdir()
    out.write_text("録音", encoding="utf-8")
    marker = tmp_path / "exit.json"
    monkeypatch.setenv(worker_exit.EXIT_FILE_ENV, str(marker))
    if recover != "no-proof":
        output_receipt.record("other" if recover == "foreign" else task.run_id, task.file_path,
                              [str(out)], {str(out): hashlib.sha256(out.read_bytes()).digest()})
    worker = _worker(1, "tok1", task)
    app.workers.append(worker)
    event = _done_event(task, out)
    if recover in ("temp-full", "damaged", "shutdown", "template"):
        marker.with_name("publication.json").unlink()
    if recover != "no-proof":
        written = transcriber._WrittenOutputs()
        written.append(str(out))
        written.digests[str(out)] = hashlib.sha256(out.read_bytes()).digest()
        if recover == "partial":
            written.failure = OSError(28, "incomplete")
        task.output_paths = written
        monkeypatch.setattr(engine, "emit", lambda kind, **fields: event.update(fields))
        engine._emit_done(task, task.file_path, task.task_id)
        if recover == "foreign":
            event["output_receipt"][0] = "other"
    if recover in ("lost-done", "stale"):
        digests = {}
        paths = output_receipt.verified(marker, task.run_id, task.file_path, digests=digests)
        owner = "previous" if recover == "stale" else task.run_id
        event = dict(event="worker_exit", _worker_id=1, _publication=(owner, paths), output_digests=digests)
        task.output_paths = []
    app.worker_events.put(event)
    hist._conn.execute("PRAGMA query_only=ON")
    if recover in ("shutdown", "lost-done", "stale"):
        app.worker_events.put(dict(event="worker_exit", _worker_id=1))
        TranscriptionService(app).settle_done_on_exit()
        if recover == "stale":
            assert not hist._pending_finishes
    else:
        TranscriptionService(app).poll()
        assert task.status == "finished"
    assert hist.list_transcriptions()[0]["status"] == "running"
    if recover in ("write", "exit"):
        hist._conn.execute("PRAGMA query_only=OFF")
        if recover == "write":
            # A commit can cross a second before the deferred finish retries.
            hist.insert_transcription("other.wav", started_at=int(time.time()) - 1)
            finished = next(row for row in hist.list_transcriptions() if row["id"] == task.history_id)
            assert finished["status"] == "finished" and finished["output_paths"] == [str(out)]
    hist.close()
    marker.with_name("publication.json").unlink(missing_ok=True)
    if recover == "tampered":
        receipt, = tmp_path.glob(".wts-*.done")
        receipt.write_bytes(b"!" * 32 + receipt.read_bytes()[32:])
    if recover == "damaged":
        receipt, = tmp_path.glob(".wts-*.done")
        receipt.write_bytes(receipt.read_bytes()[:-1])
    if recover == "changed":
        out.write_text("別の", encoding="utf-8")
    if recover == "missing":
        out.unlink()
    with HistoryDB(hist.path) as db:
        if recover == "exit":
            assert db.list_transcriptions()[0]["status"] == "finished"
        db.mark_interrupted_on_launch()
        if recover == "queued":
            row, = db.list_interrupted_transcriptions()
            assert not output_receipt.retained({**row, "run_options": {**row["run_options"], "queued_only": True}})
            return
        offered = []
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: offered.append(1) or True)
        app.history = db
        app._when_worker_ready = lambda on_ready, **kw: on_ready()
        ui.App._maybe_offer_crash_resume(app)
        row = next(r for r in db.list_transcriptions() if r["id"] == task.history_id)
        if recover in ("write", "exit", "restart", "temp-full", "shutdown", "lost-done", "template", "earlier"):
            assert not offered and row["status"] == "finished" and row["output_paths"] == [str(out)]
            assert not list(tmp_path.glob(".wts-*")), "no file of ours stays beside the recording"
        else:
            assert offered and row["status"] == "interrupted"
            assert not list(tmp_path.glob(".wts-*")) or recover == "foreign", "an answered offer keeps no receipt"


def test_pending_finish_retries_each_row_once_per_write(tmp_path, monkeypatch):
    with HistoryDB(tmp_path / "queue.db") as db:
        first, second = (db.insert_transcription(name) for name in ("talk.wav", "録音.wav"))
        for row in (first, second):
            db.defer_finish(row, output_paths=[], duration_seconds=1, word_count=0)
        calls = []
        real = db.mark_transcription_finished_after_exit

        def finish(row, **fields):
            calls.append(row)
            if row == first and len(calls) <= 3:
                raise sqlite3.OperationalError("database or disk is full")
            return real(row, **fields)

        monkeypatch.setattr(db, "mark_transcription_finished_after_exit", finish)
        db.insert_transcription("next.wav")
        assert calls == [first, second]
        monkeypatch.setattr(db, "mark_transcription_finished_after_exit", real)
        db.insert_transcription("another.wav")
        assert sum(row["status"] == "finished" for row in db.list_transcriptions()) == 2


@pytest.mark.parametrize("ending", ["room", "full", "exit"])
def test_a_job_that_ran_without_a_row_ends_the_row_it_waited_with(tmp_path, ending):
    from core.task import task_run_options

    app, hist = _app(tmp_path, _Calls())
    app.note_finished_language = lambda task: None
    app._dismiss_waiting_resume = lambda task: pytest.fail("a finished file is no cancelled one")
    media = tmp_path / "録音.wav"
    media.write_bytes(b"audio")
    out = media.with_suffix(".srt")
    out.write_text("text", encoding="utf-8")
    task = TranscriptionTask(str(media))
    [task.waiting_history_id] = hist.record_waiting_batch([(str(media), "", "transcribe", task_run_options(task))])
    row_id, task.history_id, task.status, task.start_time = task.waiting_history_id, 0, "running", time.time()
    app.workers.append(_worker(1, "tok", task))
    done = {"event": "done", "_worker_id": 1, "_token": "tok", "outputs": [str(out)]}
    if ending == "full":
        hist._conn.execute("PRAGMA query_only=ON")
    app.worker_events.put(done)
    if ending == "exit":
        TranscriptionService(app).settle_done_on_exit()
    else:
        TranscriptionService(app).poll()
    hist._conn.execute("PRAGMA query_only=OFF")
    hist.close()
    with HistoryDB(hist.path) as db:
        db.mark_interrupted_on_launch()
        row, = db.list_transcriptions()
        assert (row["id"], row["status"], row["output_paths"]) == (row_id, "finished", [str(out)])
        assert not db.list_interrupted_transcriptions()


def test_language_check_moved_recording(tmp_path):
    app, hist = _app(tmp_path, _Calls())
    task = _task(str(tmp_path / "录音.wav"), hist)
    app.workers.append(_worker(1, "tok1", task, ready=True))
    app.worker_events.put(dict(event="error", _token="tok1", _worker_id=1,
                               failure_site="worker.language", observed_code="file_not_found",
                               message="Check that the recording and model drive are available, then retry. "
                                       f"[WinError 2] File not found: {task.file_path!r}"))
    TranscriptionService(app).poll()
    assert task.error_reason.startswith("File not found:")


def test_language_check_lost_model(tmp_path):
    path = tmp_path / "录音.wav"
    path.touch()
    assert not ts._missing_recording(TranscriptionTask(str(path)), {
        "failure_site": "worker.language", "observed_code": "file_not_found",
    })

@pytest.mark.parametrize("complete", [True, False])
def test_pause_during_export_keeps_a_completed_transcript(tmp_path, complete):
    calls = _Calls()
    app, hist = _app(tmp_path, calls)
    with hist:
        t = _task(str(tmp_path / "می‌روم.mp4"), hist)
        t.status, t.paused = "paused", True
        t.output_formats = ["srt"] if complete else ["srt", "txt"]
        out = tmp_path / "می‌روم.srt"
        out.write_text("1\n00:00:00,000 --> 00:00:01,000\n你好\n\n", encoding="utf-8")
        app.workers.append(_worker(1, "tok1", t))
        app.worker_events.put(_error_event(t, [str(out)]))
        TranscriptionService(app).poll()
        row, = hist.list_transcriptions()
        assert t.status == row["status"] == ("finished" if complete else "error")
        assert row["output_paths"] == [str(out)]
        assert calls.shown == ([t] if complete else [])
