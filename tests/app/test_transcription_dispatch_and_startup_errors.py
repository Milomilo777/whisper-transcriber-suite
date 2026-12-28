"""Dispatch of a waiting task and a worker's start-up failure, in ``TranscriptionService``.

* The history row is written before the task is marked running; if that
  write fails the task stays waiting (a locked database is common on Windows).
  A write that keeps failing never costs the transcript: the task runs without a row.
* A retried task gets a fresh correlation id from its fresh history row.
* A start-up error of the default engine opens the mandatory model download
  only when no model set-up is already running; a stale ``done`` event for an
  older attempt must not finish the current one.

Hermetic: a plain namespace stands in for the App, no worker is started.
"""
from __future__ import annotations

import queue
import threading
from types import SimpleNamespace

import pytest

import app.services.transcription_service as service_module
from app.services.transcription_service import TranscriptionService


def _app(**extra):
    base = dict(
        workers=[],
        queue=[],
        parallel_workers=1,
        worker_events=queue.Queue(),
        status_var=SimpleNamespace(set=lambda _text: None),
        update_overall_progress=lambda: None,
        log=lambda _msg: None,
        after=lambda *_a: None,
        app_config={"model": {"name": "test"}, "transcribe_backend": "faster_whisper"},
    )
    base.update(extra)
    return SimpleNamespace(**base)


def _idle_worker():
    return {"id": 1, "process": SimpleNamespace(pid=111, poll=lambda: None),
            "ready": True, "task": None}


@pytest.fixture
def sent(monkeypatch):
    """Capture the command handed to the worker instead of writing to a pipe."""
    commands: list[dict] = []
    monkeypatch.setattr(
        TranscriptionService, "_dispatch_command_async",
        lambda self, worker, task, command: commands.append(command),
    )
    return commands


def test_a_failed_history_write_leaves_the_task_waiting(sent):
    class _LockedHistory:
        def insert_transcription(self, **_kw):
            raise RuntimeError("database is locked")

    app = _app(history=_LockedHistory())
    task = SimpleNamespace(status="waiting", file_path="clip.mp4")
    app.queue.append(task)
    worker = _idle_worker()
    app.workers.append(worker)

    TranscriptionService(app).dispatch_waiting()

    assert task.status == "waiting"
    assert worker["task"] is None
    assert sent == []


def test_a_dispatched_task_is_running_and_recorded(sent):
    class _History:
        def insert_transcription(self, **_kw):
            return 456

    app = _app(history=_History())
    task = SimpleNamespace(status="waiting", file_path="clip.mp4")
    app.queue.append(task)
    worker = _idle_worker()
    app.workers.append(worker)

    TranscriptionService(app).dispatch_waiting()

    assert worker["task"] is task
    assert task.status == "running"
    assert task.history_id == 456
    assert len(sent) == 1


def test_a_retried_task_gets_a_fresh_correlation_id(sent):
    class _History:
        def insert_transcription(self, **_kw):
            return 456

    app = _app(history=_History())
    task = SimpleNamespace(
        status="waiting", file_path="clip.mp4", task_id="h123", history_id=123
    )
    app.queue.append(task)
    app.workers.append(_idle_worker())

    TranscriptionService(app).dispatch_waiting()

    assert task.task_id == "h456"
    assert sent[0]["task_id"] == "h456"


def _start_up_error_poll(model_setup_running: bool, agree: bool = True, seen: list | None = None):
    app = _app(model_setup_running=model_setup_running)
    app.after = lambda ms, func: func() if ms == 0 else None
    downloads: list[dict] = []
    app.ensure_model_with_modal = lambda **kw: downloads.append(kw)

    def ask() -> bool:
        if seen is not None:
            seen.append(("asked", app._model_setup_scheduled))
        return agree

    app._ask_model_download = ask
    app._settle_model_requests = lambda ok: seen.append(("settled", ok)) if seen is not None else None
    app.workers.append(
        {"id": 1, "process": SimpleNamespace(pid=111, poll=lambda: None,
                                             wait=lambda **_kw: 0)}
    )
    app.worker_events.put(
        {"event": "startup_error", "message": "model missing",
         "_worker_id": 1, "_pid": 111}
    )
    TranscriptionService(app).poll()
    return downloads


def test_a_start_up_error_opens_the_mandatory_download():
    assert _start_up_error_poll(model_setup_running=False) == [{"mandatory": True}]


def test_a_start_up_error_asks_before_it_downloads_a_model():
    """A refused question starts no download, and the waiting requests end."""
    seen: list = []
    assert _start_up_error_poll(model_setup_running=False, agree=False, seen=seen) == []
    assert seen == [("asked", True), ("settled", False)]


def test_a_start_up_error_does_not_stack_a_second_download():
    assert _start_up_error_poll(model_setup_running=True) == []


def test_ensure_ready_does_not_adopt_a_worker_that_is_stopping(monkeypatch):
    retiring = dict(_idle_worker(), ready=False)
    retiring["shutdown_process"] = retiring["process"]
    app = _app(workers=[retiring])
    svc = TranscriptionService(app)

    def start_replacement(**kwargs):
        app.workers.append(dict(_idle_worker(), id=2))

    monkeypatch.setattr(svc, "start_worker", start_replacement)
    monkeypatch.setattr(service_module, "HEADLESS_READY_TIMEOUT_S", 0.25)
    assert svc.ensure_worker_ready(app, headless=True)
    assert [worker["id"] for worker in svc.ready_workers()] == [2]


def test_startup_error_releases_a_sibling_loading_dialog(monkeypatch):
    failed = dict(_idle_worker(), ready=False, token="failed")
    sibling = dict(_idle_worker(), id=2, ready=False)
    app = _app(workers=[failed, sibling], model_setup_running=True,
               post_to_main=lambda fn: fn())
    svc = TranscriptionService(app)
    waiter = threading.Event()
    closed = []
    dialog = SimpleNamespace(mark_success_and_close=lambda: closed.append(True),
                             cancel=lambda: closed.append(False))
    svc._add_load_waiter(2, waiter, dialog)
    monkeypatch.setattr(svc, "_stop_in_background", lambda *args, **kwargs: None)
    app.worker_events.put({"event": "startup_error", "_token": "failed"})

    svc._poll_once()

    assert sibling not in app.workers
    assert waiter.is_set() and closed == [False]


@pytest.mark.parametrize("new_output_written", [False, True])
def test_rapid_rerun_only_salvages_its_own_output(monkeypatch, tmp_path, new_output_written):
    import io
    import os
    import time
    from app.app import App
    from core.task import TranscriptionTask

    original = TranscriptionTask(str(tmp_path / "clip.wav"))
    original.status = "finished"
    output = tmp_path / "clip.srt"
    output.write_text("previous result", encoding="utf-8")
    previous_json = tmp_path / "clip.json"
    previous_json.write_text('[{"start":0,"end":15,"text":"old count here"}]', encoding="utf-8")
    started = time.time()
    os.utime(output, (started - 0.5, started - 0.5))
    original.output_paths = [str(output), str(previous_json)]
    worker = _idle_worker()
    worker["process"].stdin = io.StringIO()
    app = _app(queue=[original], workers=[worker], refresh=lambda: None,
               _active_dup_in_queue=lambda _: False)
    app.app_config["output_formats"] = ["srt"]
    svc = app.transcription_service = TranscriptionService(app)
    # Only the dispatch runs inline: the output check below starts and joins a real thread.
    with monkeypatch.context() as inline:
        inline.setattr(service_module.threading, "Thread", lambda **kw:
                       SimpleNamespace(is_alive=lambda: False, start=lambda: kw["target"](*kw.get("args", ()))))
        App._rerun_task(app, original)
        svc.dispatch_waiting()

    rerun = app.queue[-1]
    assert rerun is not original and rerun.status == "running"
    if new_output_written:
        new_output = tmp_path / "clip (1).srt"
        new_output.write_text("1\n00:00:00,000 --> 00:00:02,000\nnew\n", encoding="utf-8")
        stamp = rerun.start_time - 0.75  # rounded or skewed filesystem timestamp
        os.utime(new_output, (stamp, stamp))
        assert svc._are_outputs_complete(rerun)
        assert rerun.output_paths == [str(new_output)]
        assert svc._derive_transcript_stats(rerun) == (1, 2.0)
    else:
        assert not svc._are_outputs_complete(rerun)
    assert output.read_text(encoding="utf-8") == "previous result"


@pytest.mark.parametrize("already_done", [False, True])
def test_failed_dispatch_retires_worker_before_the_next_job(monkeypatch, already_done):
    from core.task import TranscriptionTask

    failed = TranscriptionTask("first.wav")
    failed.status, failed.task_id = "running", "h1"
    waiting = TranscriptionTask("second.wav")
    waiting.status = "waiting"
    worker = dict(_idle_worker(), task=failed, token="broken")
    app = _app(queue=[failed, waiting], workers=[worker])
    svc = TranscriptionService(app)
    sent = []
    def finish(w, keep_status=False):
        if not keep_status:
            w["task"].status = "finished"
        w["task"] = None

    monkeypatch.setattr(svc, "finish_task", finish)
    monkeypatch.setattr(svc, "_stop_in_background", lambda *args, **kwargs: None)
    monkeypatch.setattr(svc, "start_worker", lambda **kwargs: None)
    monkeypatch.setattr(svc, "_dispatch_command_async", lambda *args: sent.append(args))
    dispatch = TranscriptionService._dispatch_command_async
    writer = []
    monkeypatch.setattr(service_module.threading, "Thread", lambda **kw:
                        SimpleNamespace(start=lambda: writer.append(kw["target"])))
    dispatch(svc, worker, failed, {"action": "transcribe", "task_id": "h1"})
    if already_done:
        app.worker_events.put({"event": "done", "_token": "broken", "task_id": "h1"})
    writer[0]()

    svc._poll_once()
    svc.dispatch_waiting()

    assert failed.status == ("finished" if already_done else "error")
    assert waiting.status == "waiting"
    assert not sent and not svc.ready_workers()


@pytest.mark.parametrize(("config", "worker", "expected"), [
    ({"model": {"name": "small"}}, None, "small"),
    ({"whisper_model": "small"}, None, "small"),
    ({"model": {"name": "small"}}, {"spawn_backend": "nvidia_asr", "model_name": "small"}, "nvidia_asr"),
    ({"model": {"name": "new"}}, {"spawn_backend": "faster_whisper", "model_name": "old"}, "old"),
])
def test_finish_hook_names_model_when_worker_sent_no_speed(monkeypatch, config, worker, expected):
    from core import finish_hooks
    from core.task import TranscriptionTask

    app = _app(app_config={**config, "obsidian_vault_dir": "unused"})
    sent = []
    monkeypatch.setattr(finish_hooks, "deliver_async", lambda cfg, job: sent.append(job))

    TranscriptionService(app)._run_finish_hooks(TranscriptionTask("clip.wav"), 1.0, worker)

    assert [job.model for job in sent] == [expected]


def test_a_done_event_of_an_older_attempt_does_not_finish_the_task():
    app = _app()
    task = SimpleNamespace(status="running", task_id="h456")
    app.workers.append(
        {"id": 1, "process": SimpleNamespace(pid=111, poll=lambda: None),
         "task": task, "ready": True, "token": "tok-A"}
    )
    app.worker_events.put(
        {"event": "done", "task_id": "h123", "_worker_id": 1, "_pid": 111,
         "_token": "tok-A"}
    )

    TranscriptionService(app).poll()

    assert task.status == "running"


# --- A worker left on the old model after a declined model / engine change ----

class _StaleHistory:
    def __init__(self):
        self.models: list[str] = []

    def insert_transcription(self, **kw):
        self.models.append(kw["model"])
        return 7


def _stale_setup(monkeypatch):
    """A service with one idle, ready worker that was spawned before a model change."""
    app = _app(history=_StaleHistory())
    app.app_config["model"] = {"name": "medium"}
    task = SimpleNamespace(status="waiting", file_path="clip.mp4")
    app.queue.append(task)
    worker = dict(_idle_worker(), model_name="small", spawn_backend="faster_whisper")
    app.workers.append(worker)
    svc = TranscriptionService(app)
    started: list[bool] = []
    monkeypatch.setattr(
        TranscriptionService, "start_worker",
        lambda self, worker=None, temporary=False: started.append(temporary),
    )
    monkeypatch.setattr(TranscriptionService, "_stop_in_background", lambda *a: None)
    return app, svc, task, worker, started


def test_a_stale_idle_worker_is_replaced_before_the_next_dispatch(sent, monkeypatch):
    app, svc, task, worker, started = _stale_setup(monkeypatch)

    assert svc.restart_when_idle() == 1
    svc.dispatch_waiting()

    assert worker not in app.workers, "the old-model worker must be retired"
    assert worker["task"] is None and sent == [], "no job may go to the old worker"
    assert task.status == "waiting"
    assert started == [True], "a fresh worker (new model) is spawned for the job"


def test_a_stale_busy_worker_keeps_its_job_until_it_is_idle(sent, monkeypatch):
    app, svc, _task, worker, started = _stale_setup(monkeypatch)
    running = SimpleNamespace(status="running", file_path="old.mp4")
    worker["task"] = running

    svc.restart_when_idle()
    svc.dispatch_waiting()
    assert worker in app.workers and worker["task"] is running, "a running job is never cut"

    worker["task"] = None  # the job finished
    svc.dispatch_waiting()
    assert worker not in app.workers
    assert sent == []


def test_a_worker_that_is_not_stale_is_reused(sent, monkeypatch):
    app, svc, task, worker, started = _stale_setup(monkeypatch)

    svc.dispatch_waiting()

    assert worker in app.workers and worker["task"] is task
    assert len(sent) == 1 and started == []


def test_the_history_row_names_the_model_the_worker_loaded(sent, monkeypatch):
    app, svc, _task, _worker, _started = _stale_setup(monkeypatch)

    svc.dispatch_waiting()  # the worker is not stale: it runs, labelled with ITS model

    assert app.history.models == ["small"]


def test_the_engine_snapshot_reads_the_saved_model():
    app = _app()
    app.app_config["model"] = {"name": "medium"}
    svc = TranscriptionService(app)

    assert svc._engine_snapshot() == {
        "spawn_backend": "faster_whisper",
        "model_name": "medium",
        "spawn_nvidia_model_id": "",
    }


def test_sustained_history_failure_runs_the_task_without_a_row(sent):
    """A locked DB for a moment must retry (test above); a full disk must
    neither leave the task 'waiting' for eternity nor refuse the transcript."""
    class _DeadHistory:
        def insert_transcription(self, **_kw):
            raise RuntimeError("disk I/O error")

    from app.services.transcription_service import (
        _MAX_HISTORY_INSERT_ATTEMPTS,
    )

    logs: list[str] = []
    app = _app(history=_DeadHistory(), log=logs.append, parallel_workers=2)
    # The failed attempt that this one retries left its row and its ids.
    task = SimpleNamespace(status="waiting", file_path="clip.mp4", history_id=41, task_id="h41",
                           waiting_history_id=42)
    app.queue.append(task)
    worker = _idle_worker()
    app.workers.append(worker)

    svc = TranscriptionService(app)
    for _ in range(_MAX_HISTORY_INSERT_ATTEMPTS - 1):
        svc.dispatch_waiting()
    assert task.status == "waiting"
    svc.dispatch_waiting()

    assert task.status == "running" and worker["task"] is task
    assert task.history_id == 0 and task.waiting_history_id == 42
    assert [c["task_id"] for c in sent] == [task.task_id] and task.task_id.startswith("u")
    # One note about the failure and one about its result, not a line per tick.
    assert len(logs) == 2 and "without a History entry" in logs[1], logs

    # The next file need not wait half a minute for the same database.
    app.workers.append(_idle_worker())
    app.queue.append(SimpleNamespace(status="waiting", file_path="next.mp4"))
    svc.dispatch_waiting()
    assert app.queue[-1].status == "running"


def test_a_name_that_history_can_never_store_does_not_wait(sent, tmp_path):
    from core.history import HistoryDB

    logs: list[str] = []
    odd = "clip \ud83d part.mp4"
    with HistoryDB(tmp_path / "history.db") as history:
        app = _app(history=history, log=logs.append, parallel_workers=2)
        app.queue += [SimpleNamespace(status="waiting", file_path=name) for name in (odd, "plain.mp4")]
        app.workers += [_idle_worker(), _idle_worker()]
        TranscriptionService(app).dispatch_waiting()
        assert [t.status for t in app.queue] == ["running", "running"]
        assert app.queue[0].history_id == 0 and app.queue[1].history_id > 0
    assert len(logs) == 1 and "without a History entry" in logs[0]


@pytest.mark.parametrize("row, written, missing", [
    (0, None, True), (7, True, False), (7, False, True), (0, "no database", True)])
def test_a_result_that_history_lacks_says_so_on_the_card(sent, row, written, missing):
    """After lasting write failures the job runs without a row; only the log said so."""
    seen: list[bool] = []
    history = SimpleNamespace(finish_transcription=lambda *_a, **_k: written)
    app = _app(history=None if written == "no database" else history, show_last_result=lambda t: seen.append(t.not_in_history),
               _dismiss_waiting_resume=lambda _t: None)
    svc = TranscriptionService(app)
    svc._run_finish_hooks = svc._post_usage_stats = lambda *a, **k: None  # type: ignore[method-assign]
    task = SimpleNamespace(status="running", file_path="clip.mp4", history_id=row, output_paths=["clip.srt"],
                           cancelled=False, start_time=1.0)
    svc.finish_task({"id": 1, "task": task})
    assert seen == [missing]


def test_a_finished_run_without_a_row_withdraws_its_old_offer(sent):
    dismissed: list[object] = []
    app = _app(history=None, _dismiss_waiting_resume=dismissed.append, show_last_result=lambda _t: None)
    svc = TranscriptionService(app)
    svc._run_finish_hooks = svc._post_usage_stats = lambda *a, **k: None  # type: ignore[method-assign]
    for waiting_id, status in ((42, "finished"), (0, "finished"), (42, "error")):
        task = SimpleNamespace(status="running" if status == "finished" else status, file_path="clip.mp4",
                               cancelled=False, waiting_history_id=waiting_id, history_id=0, start_time=None,
                               output_paths=[])
        worker = _idle_worker()
        worker["task"] = task
        app.workers[:] = [worker]
        svc.finish_task(worker, keep_status=status == "error")
        assert dismissed == ([task] if (waiting_id, status) == (42, "finished") else [])
        dismissed.clear()


def test_history_failure_count_resets_after_a_success(sent):
    class _FlakyHistory:
        fail = True

        def insert_transcription(self, **_kw):
            if self.fail:
                raise RuntimeError("database is locked")
            return 789

    app = _app(history=None)
    hist = _FlakyHistory()
    task = SimpleNamespace(status="waiting", file_path="clip.mp4")
    app.queue.append(task)
    app.workers.append(_idle_worker())

    svc = TranscriptionService(app)
    app.history = hist
    svc.dispatch_waiting()          # 1 failure
    assert task.status == "waiting"
    hist.fail = False
    svc.dispatch_waiting()          # dispatch succeeds
    assert task.status == "running"
    assert task.history_id == 789
    # A NEW waiting task failing once still gets the full retry window:
    # the count is per task, not a global fuse.
    hist.fail = True
    task2 = SimpleNamespace(status="waiting", file_path="clip2.mp4")
    app.queue.append(task2)
    app.workers.append(_idle_worker())
    svc.dispatch_waiting()
    assert task2.status == "waiting"


def test_redispatch_cannot_credit_the_last_attempts_outputs(sent):
    task = SimpleNamespace(status="waiting", file_path="clip.mp4", output_paths=["clip.srt"], no_speech=True)
    app = _app(queue=[task], workers=[_idle_worker()])
    TranscriptionService(app).dispatch_waiting()
    assert sent and not task.output_paths and not task.no_speech

@pytest.mark.parametrize("claimed", [True, False])
def test_waiting_row_cannot_be_dispatched_twice(tmp_path, sent, claimed):
    from core.history import HistoryDB
    from core.task import TranscriptionTask

    path = tmp_path / "第二次.wav"
    path.touch()
    task = TranscriptionTask(str(path))
    with HistoryDB(tmp_path / "jobs.db") as db:
        row, = db.record_waiting_batch([(str(path), "", "transcribe", {})])
        task.waiting_history_id = task.history_id = row
        if claimed:
            db.insert_transcription(str(path), waiting_id=row)
        app = _app(history=db, queue=[task], workers=[_idle_worker()], refresh=lambda: None)
        svc = TranscriptionService(app)
        for _ in range(service_module._MAX_HISTORY_INSERT_ATTEMPTS + 1):
            svc.dispatch_waiting()
        assert len(sent) == int(not claimed)
        assert task.status == ("error" if claimed else "running")
        assert task.history_id == (0 if claimed else row)
        assert db.list_transcriptions()[0]["status"] == "running"
