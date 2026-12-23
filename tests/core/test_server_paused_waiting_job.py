"""A paused waiting job keeps its place but does not stop the jobs behind it."""
from __future__ import annotations

import time
from threading import Event

from core.server.jobs import JobManager
from tests.timing import HANG_TIMEOUT


def _wait(predicate):
    deadline = time.monotonic() + HANG_TIMEOUT
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_later_jobs_run_past_a_paused_one_which_keeps_its_place(tmp_path):
    order: list[str] = []
    gates = {name: Event() for name in ("first", "paused", "second", "third")}
    started = {name: Event() for name in gates}

    def transcribe(task, *_):
        name = names[task._job.job_id]
        order.append(name)
        started[name].set()
        gates[name].wait(HANG_TIMEOUT)

    names: dict[str, str] = {}
    manager = JobManager(transcribe, jobs_root=str(tmp_path / "jobs"), record_history=False)
    ids = {}
    for name in gates:  # queued before the worker starts, so the order is fixed
        ids[name] = manager.submit_upload(f"{name}.wav", b"x", ["txt"])
        names[ids[name]] = name
    assert manager.pause(ids["paused"])
    manager.start()
    try:
        assert started["first"].wait(HANG_TIMEOUT)
        gates["first"].set()
        assert started["second"].wait(HANG_TIMEOUT)
        assert manager.get(ids["paused"]).status == "queued"
        assert manager.resume(ids["paused"])
        gates["second"].set()
        assert started["paused"].wait(HANG_TIMEOUT)  # before "third"
        gates["paused"].set()
        assert started["third"].wait(HANG_TIMEOUT)
    finally:
        for gate in gates.values():
            gate.set()
        manager.stop()
    assert order == ["first", "second", "paused", "third"]


def test_only_a_paused_job_waits_without_running_and_starts_on_resume(tmp_path):
    ran = Event()
    manager = JobManager(lambda *_: ran.set(), jobs_root=str(tmp_path / "jobs"), record_history=False)
    job_id = manager.submit_upload("a.wav", b"x", ["txt"])
    assert manager.pause(job_id)
    manager.start()
    try:
        assert not ran.wait(0.3)
        assert manager.queue_counts()["queued"] == 1
        assert manager.resume(job_id)
        assert ran.wait(HANG_TIMEOUT)
        _wait(lambda: manager.get(job_id).status not in ("queued", "running"))
    finally:
        manager.stop()


def test_a_paused_waiting_job_does_not_block_stopping(tmp_path):
    manager = JobManager(lambda *_: None, jobs_root=str(tmp_path / "jobs"), record_history=False)
    assert manager.pause(manager.submit_upload("a.wav", b"x", ["txt"]))
    manager.start()
    manager.stop()
    assert not manager._worker.is_alive()
