"""Waiting jobs end with an error when no worker can start for them.

The dispatcher started a new worker on every tick for as long as a job waited. A model or
engine that stopped loading (memory, a drive, a setting changed mid-queue) meant an endless
round of loading, error boxes and download questions, and the queue never ended.
"""
import pytest

from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app, _svc


def _queue(agree=True):
    timers: list = []
    asked: list = []
    app = _app(output_formats=None, model_setup_running=False, download_queue=[])
    app.after = lambda ms, fn: timers.append(fn)
    app._ask_model_download = lambda: asked.append(1) or agree
    app.ensure_model_with_modal = lambda mandatory=False: True
    app._settle_model_requests = lambda ok: None
    app.model_status = lambda message: None
    task = TranscriptionTask(__file__)
    app.queue.append(task)
    return app, _svc(app), task, timers, asked


def _fail_start(app, service, timers, how, code=3221225477):
    service.dispatch_waiting()
    if not app.workers or app.workers[-1].get("ready"):
        return
    worker = app.workers[-1]
    event = ({"event": "startup_error", "message": "out of memory"} if how == "startup_error"
             else {"event": "worker_exit", "return_code": code, "_pid": 999})
    worker["spawn_backend"] = app.app_config.get("transcribe_backend")
    worker["process"].pid = 999
    app.worker_events.put({**event, "_token": worker["token"], "_worker_id": worker["id"]})
    service.poll()
    due, timers[:] = list(timers), []
    for timer in due:
        timer()


@pytest.mark.parametrize("how", ["startup_error", "crash while loading"])
def test_a_second_failed_start_ends_the_waiting_jobs(how):
    app, service, task, timers, asked = _queue()

    _fail_start(app, service, timers, how)
    assert task.status == "waiting"  # one retry: the setup may have repaired the model
    for _ in range(5):
        _fail_start(app, service, timers, how)

    assert task.status == "error" and task.error_reason
    assert app.next_worker_id == 3  # two workers in all
    assert len(asked) <= 1


def test_waiting_after_allocation_failures_gets_memory_retry():
    from app.services.transcription_service import plan_smaller_model_retry
    from core._errors import OUT_OF_MEMORY_NOTE

    app, service, task, timers, asked = _queue()
    for _ in range(2):
        service.dispatch_waiting()
        worker = app.workers[-1]
        worker.update(model_name="large-v3", spawn_backend="faster_whisper")
        app.worker_events.put({"event": "startup_error", "_token": worker["token"],
                               "observed_code": "ct2_bad_alloc"})
        service.poll()
    service.dispatch_waiting()
    assert not app.workers and not getattr(app, "_model_setup_scheduled", False)
    assert task.error_reason == OUT_OF_MEMORY_NOTE and plan_smaller_model_retry(task, {})


def test_a_worker_that_loaded_again_starts_the_count_anew():
    app, service, task, timers, _asked = _queue()
    _fail_start(app, service, timers, "startup_error")

    service.dispatch_waiting()
    worker = app.workers[-1]
    service._dispatch_command_async = lambda *a: None
    app.worker_events.put({"event": "ready", "_token": worker["token"], "_worker_id": worker["id"]})
    service.poll()
    app.workers.clear()  # later it is gone, and the next start fails once
    second = TranscriptionTask(__file__)
    app.queue[:] = [second]
    _fail_start(app, service, timers, "startup_error")

    assert second.status == "waiting"


def test_a_second_worker_that_crashes_while_loading_is_not_respawned_at_once():
    app, service, task, timers, _asked = _queue()
    app.parallel_workers = 2
    service.worker_limit = lambda: 2
    service.start_worker()
    first = app.workers[0]
    first.update(ready=True, loaded=True, task=TranscriptionTask(__file__ + ".other"))
    for _ in range(3):
        _fail_start(app, service, timers, "crash while loading")

    assert task.status == "waiting"  # the working one takes it next
    assert app.next_worker_id == 3


@pytest.mark.parametrize("how", ["startup_error", "crash while loading"])
def test_two_parallel_workers_that_die_together_leave_the_second_try(how):
    app, service, task, timers, _asked = _queue()
    other = TranscriptionTask(__file__ + ".other")
    app.queue.append(other)
    app.parallel_workers = 2
    service.worker_limit = lambda: 2

    def round_() -> None:
        service.dispatch_waiting()
        started = list(app.workers)
        for number, worker in enumerate(started):
            worker["process"].pid = 900 + number
            event = ({"event": "startup_error", "message": "out of memory"} if how == "startup_error"
                     else {"event": "worker_exit", "return_code": 1, "_pid": 900 + number})
            app.worker_events.put({**event, "_token": worker["token"], "_worker_id": worker["id"]})
        assert len(started) == 2
        service.poll()
        due, timers[:] = list(timers), []
        for timer in due:
            timer()

    round_()
    assert (task.status, other.status) == ("waiting", "waiting")
    round_()
    assert (task.status, other.status) == ("error", "error")


@pytest.mark.parametrize("code, incompatible", [(-4, True), (-11, False)])
def test_cpp_waiting_exit(code, incompatible):
    app, service, task, timers, _ = _queue()
    from core._errors import OUT_OF_MEMORY_NOTE
    task.error_reason = OUT_OF_MEMORY_NOTE  # stale reason from a previous attempt
    app.app_config["transcribe_backend"] = "whisper_cpp"
    for _ in range(2):
        _fail_start(app, service, timers, "crash while loading", code)
    assert task.status == "error"
    assert task.error_reason != OUT_OF_MEMORY_NOTE
    assert ("Faster-Whisper" in task.error_reason) == incompatible
