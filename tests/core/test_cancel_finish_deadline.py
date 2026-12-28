"""A Cancel the worker accepted but never carries out must not hold the queue."""
import threading
import time
from queue import Queue
from types import SimpleNamespace

import pytest

from app.services.transcription_service import TranscriptionService
from core.task import TranscriptionTask

LOCAL, CLOUD = "faster_whisper", "cloud_stt"


class Clock:
    def __init__(self, monkeypatch):
        self.now = 1000.0
        monkeypatch.setattr(time, "monotonic", lambda: self.now)


@pytest.fixture
def case(monkeypatch):
    clock = Clock(monkeypatch)
    task = TranscriptionTask("stuck.wav")
    task.status, task.task_id = "running", "job-1"
    process = SimpleNamespace(pid=1234, stdin=None, poll=lambda: None)
    worker = {"id": 1, "task": task, "process": process, "stdin_lock": threading.Lock(), "ready": True,
              "last_event_at": clock.now, "token": "t1", "spawn_backend": LOCAL}
    log = []
    app = SimpleNamespace(workers=[worker], worker_events=Queue(), log=log.append, after=lambda *a: None,
                          update_overall_progress=lambda: None, app_config={}, queue=[task], refresh=lambda: None,
                          model_loading=False)
    service = TranscriptionService(app)
    # These are the hard deadlines for a worker still consuming CPU.
    # An idle worker has a separate, shorter deadline (test_worker_stall).
    monkeypatch.setattr(service, "_work_sample", lambda process: (clock.now, 0))
    retired = []
    monkeypatch.setattr(service, "retire_worker", lambda w: (retired.append(w), app.workers.remove(w)))

    def run(seconds, *, progress=False, heartbeat=True):
        """Time passes with a poll at least every four seconds, as in the app."""
        end = clock.now + seconds
        while True:
            clock.now = min(end, clock.now + 4.0)
            if heartbeat:
                app.worker_events.put({"event": "heartbeat", "_token": "t1"})
            if progress and clock.now == end:
                app.worker_events.put({"event": "progress", "percent": 5, "_token": "t1"})
            service._poll_once()
            if clock.now == end:
                return

    def cancel():
        task.cancelled, task.status = True, "cancelled"

    return SimpleNamespace(clock=clock, task=task, worker=worker, app=app, service=service, retired=retired,
                           run=run, cancel=cancel, log=log)


def test_a_worker_that_ignores_cancel_is_ended_although_it_still_beats(case):
    case.run(4, progress=True)
    case.run(8, progress=True)
    case.cancel()
    case.run(290)
    assert not case.retired, "saving the progress needs time"
    case.run(30)
    assert case.retired == [case.worker]
    assert case.task.status == "cancelled" and case.task.recovery_note in case.log


def test_a_slow_but_living_decoder_gets_a_limit_from_its_own_pace(case):
    case.run(4, progress=True)
    case.run(400, progress=True)  # an old processor: 400 s for one step
    case.cancel()
    case.run(1500)
    assert not case.retired
    case.run(200)
    assert case.retired


@pytest.mark.parametrize("engine, measured", [(LOCAL, False), (CLOUD, True)])
def test_unknown_pace_and_paid_requests_get_the_long_limit(case, engine, measured):
    case.worker["spawn_backend"] = engine
    case.task.task_settings = None
    if measured:
        case.run(4, progress=True)
        case.run(4, progress=True)
    case.cancel()
    case.run(880)
    assert not case.retired
    case.run(40)
    assert case.retired


def test_the_limit_never_grows_past_an_hour(case):
    case.run(4, progress=True)
    case.run(7200, progress=True)
    case.cancel()
    case.run(3640)
    assert case.retired


def test_pause_and_sleep_are_not_the_pace_of_the_decoder(case):
    case.run(4, progress=True)
    case.task.status = "paused"
    case.run(3000)
    case.task.status = "running"
    case.run(4, progress=True)
    case.clock.now += 5000  # the computer slept
    case.run(4, progress=True)
    case.cancel()
    case.clock.now += 5000  # and slept again after Cancel
    case.run(200)
    assert not case.retired
    case.run(120)
    assert case.retired


def test_a_finished_cancel_or_the_next_file_keeps_the_worker(case):
    case.run(4, progress=True)
    case.cancel()
    case.run(200)
    case.worker["task"] = TranscriptionTask("next.wav")
    case.worker["task"].status = "running"
    case.run(2000)
    assert not case.retired
    case.worker["task"].cancelled, case.worker["task"].status = True, "cancelled"
    case.run(200)
    assert not case.retired, "the new Cancel has its own limit"


def test_a_worker_that_is_already_being_stopped_is_left_to_that(case):
    case.worker["shutdown_process"] = case.worker["process"]
    case.cancel()
    case.run(2000)
    assert not case.retired
