"""A worker the system kills for lack of memory is a memory failure; a plain kill -9 is not."""
from __future__ import annotations

import json
import signal
import subprocess
import sys
import threading

import pytest

from app.domain.log_line import LogLine
from app.services import transcription_service as ts
from core import worker_exit
from core._errors import OUT_OF_MEMORY_NOTE
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app
from tests.timing import HANG_TIMEOUT


class System:
    """The files and figures a Linux system shows about memory."""

    def __init__(self, root):
        self.proc, self.cgroups = root / "proc", root / "cgroup"
        self.own = self.cgroups / "app.slice" / "suite.scope"
        (self.proc / "self").mkdir(parents=True)
        self.own.mkdir(parents=True)
        (self.proc / "self" / "cgroup").write_text("1:name=systemd:/other\n0::/app.slice/suite.scope\n", "utf-8")
        self.kills(group=0, everywhere=3)
        self.free = 4000

    def kills(self, *, group=None, everywhere=None):
        if group is not None:
            (self.own / "memory.events").write_text(f"low 0\noom 0\noom_kill {group}\noom_group_kill 0\n", "utf-8")
        if everywhere is not None:
            (self.proc / "vmstat").write_text(f"pgfault 12\noom_kill {everywhere}\n", "utf-8")


@pytest.fixture
def system(tmp_path, monkeypatch):
    from core import hardware

    made = System(tmp_path)
    monkeypatch.setattr(worker_exit, "_PROC", made.proc)
    monkeypatch.setattr(worker_exit, "_CGROUPS", made.cgroups)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(hardware, "available_ram_mb", lambda: made.free)
    monkeypatch.setattr(hardware, "system_ram_gb", lambda: 8.0)
    return made


def _watch(samples=2):
    watch = worker_exit.MemoryWatch()
    for _ in range(samples):
        watch.sample()
    return watch


def test_a_kill_by_the_system_is_told_from_a_kill_by_hand(system):
    watch = _watch()
    system.kills(everywhere=4)  # some other program, outside this app's group
    assert not watch.explains(-9)
    system.kills(group=1)
    assert watch.explains(-9)
    assert not watch.explains(-6) and not watch.explains(1) and not watch.explains(None)


def test_without_an_own_counter_the_one_of_the_whole_system_counts(system):
    (system.own / "memory.events").unlink()
    watch = _watch()
    assert not watch.explains(-9)
    system.kills(everywhere=4)
    assert watch.explains(-9)


def test_memory_that_was_nearly_gone_counts_although_it_is_free_again(system):
    watch = _watch()
    system.free = 200
    watch.sample()
    system.free = 5000
    assert watch.explains(-9)


def test_only_the_last_minute_counts(system):
    system.free = 200
    watch = _watch()
    system.free = 5000
    system.kills(group=1)  # a helper program, long before
    for _ in range(12):
        watch.sample()
    assert not watch.explains(-9)


@pytest.mark.parametrize("level, short", [(1, False), (2, True), (4, True), (0, False)])
def test_on_a_mac_the_pressure_the_system_reports_counts(system, monkeypatch, level, short):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(worker_exit, "_mac_pressure", lambda: level)
    assert _watch().explains(-9) is short


def test_unreadable_figures_claim_nothing(system, monkeypatch):
    from core import hardware

    monkeypatch.setattr(worker_exit, "_PROC", system.proc / "missing")
    monkeypatch.setattr(hardware, "available_ram_mb", lambda: None)
    assert not _watch().explains(-9)


class Killed:
    """A worker that beats once and ends when the test says so."""

    pid = 4242

    def __init__(self):
        self.code, self.beaten, self.end = None, threading.Event(), threading.Event()
        self.stdin = None
        self.stdout = self._lines()

    def _lines(self):
        yield json.dumps({"event": "heartbeat", "ts": 1}) + "\n"
        self.beaten.set()
        assert self.end.wait(HANG_TIMEOUT)

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        return self.code


def _run(monkeypatch, meanwhile, *, loading=False, stopped=False):
    """Start a worker the real way, let it be killed, and handle its exit."""
    process = Killed()
    logged: list[LogLine] = []
    app = _app(app_config={}, log=logged.append)
    service = ts.TranscriptionService(app)  # type: ignore[arg-type]
    monkeypatch.setattr(service, "_are_outputs_complete", lambda task: False)
    monkeypatch.setattr(service, "_post_usage_stats", lambda *a, **k: None)
    monkeypatch.setattr(service, "_run_finish_hooks", lambda *a, **k: None)
    monkeypatch.setattr(service, "_ensure_poll_scheduled", lambda: None)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: process)
    service.start_worker()
    slot = app.workers[-1]
    slot["model_name"], slot["spawn_backend"] = "faster-whisper-large-v3", "faster_whisper"
    task, after = TranscriptionTask("talk.wav"), TranscriptionTask("next.wav")
    after.status = "waiting"
    app.queue = [after]
    if loading:
        task.status = "waiting"
        service._failed_starts = 1  # the first try ended the same way
        app.queue = [task]
    else:
        task.status, slot["ready"], slot["task"] = "running", True, task
    if stopped:
        slot["shutdown_process"], slot["stop_target"] = process, {"tree_signal": "sent"}
    assert process.beaten.wait(HANG_TIMEOUT)
    meanwhile()
    process.code = -9
    process.end.set()
    event = {}
    kept = []
    while event.get("event") != "worker_exit":
        event = app.worker_events.get(timeout=HANG_TIMEOUT)
        kept.append(event)
    for event in kept:
        app.worker_events.put(event)
    service.poll()
    assert slot not in app.workers
    return task, after, logged


def test_the_job_says_memory_and_a_smaller_model_is_offered(system, monkeypatch):
    task, after, logged = _run(monkeypatch, lambda: system.kills(group=1))
    assert (task.status, task.error_reason) == ("error", OUT_OF_MEMORY_NOTE)
    assert task.failure_clue["observed_code"] == "worker_os_memory_exhausted"
    assert task.failure_clue["exit_code"] == "-9"
    assert ts.is_memory_failure(task)
    plan = ts.plan_smaller_model_retry(task, {})
    assert plan is not None and plan.smaller_model == "large-v3-turbo"
    assert any("Not enough memory" in line.person for line in logged if isinstance(line, LogLine))
    assert after.status == "waiting"


def test_a_kill_without_a_sign_does_not_claim_memory(system, monkeypatch):
    task, _after, _logged = _run(monkeypatch, lambda: None)
    # POSIX names the signal, Windows has only the exit code.
    said = "(SIGKILL, 9)" if hasattr(signal, "SIGKILL") else "exit code -9"
    assert task.status == "error" and said in task.error_reason
    assert task.failure_clue["observed_code"] == "killed_by_signal"
    assert not ts.is_memory_failure(task)


def test_a_stop_by_the_app_stays_a_stop_while_memory_is_short(system, monkeypatch):
    system.free = 100
    task, _after, _logged = _run(monkeypatch, lambda: None, stopped=True)
    assert task.status == "cancelled"
    assert not ts.is_memory_failure(task)


def test_a_model_that_does_not_fit_says_memory_too(system, monkeypatch):
    task, _after, _logged = _run(monkeypatch, lambda: system.kills(group=1), loading=True)
    assert (task.status, task.error_reason) == ("error", OUT_OF_MEMORY_NOTE)
    assert ts.plan_smaller_model_retry(task, {}) is not None
