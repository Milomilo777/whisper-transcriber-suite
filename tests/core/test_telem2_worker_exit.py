"""Worker shutdown intent and out-of-band exit evidence."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services import transcription_service as ts
from core import _proc, _threads, failure_clue, worker
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app
from tests.timing import HANG_TIMEOUT


class Process:
    pid = 4242

    def __init__(self, code=None):
        self.code = code
        self.stdin = io.StringIO()

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired("worker", timeout)
        return self.code


def running(monkeypatch, process):
    app = _app()
    service = ts.TranscriptionService(app)
    monkeypatch.setattr(service, "_are_outputs_complete", lambda task: False)
    monkeypatch.setattr(service, "_post_usage_stats", lambda *a, **k: None)
    task = TranscriptionTask("talk.wav")
    task.status = "running"
    slot = {"id": 1, "token": "original", "process": process, "task": task,
            "ready": True, "temporary": False}
    app.workers.append(slot)
    return app, service, task, slot


def test_exit_one_can_race_a_successful_tree_signal(monkeypatch):
    process = Process()
    app, service, task, slot = running(monkeypatch, process)
    monkeypatch.setattr(service, "_send_shutdown_async", lambda *args: None)

    def independent_exit(child, *, force):
        # The command can report success for the tree while the original
        # worker has independently exited with Windows' ambiguous code 1.
        child.code = 1
        return True

    monkeypatch.setattr(ts, "kill_process_tree", independent_exit)
    service.stop_all()
    app.worker_events.put({"event": "worker_exit", "return_code": 1,
                           "_pid": process.pid, "_token": slot["token"]})
    service.poll()
    assert task.status == "error"
    assert task.failure_clue["exit_code"] == "1"


def test_retire_helper_keeps_its_original_process_and_task(monkeypatch):
    old = Process()
    _, service, task, slot = running(monkeypatch, old)
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    sent = []
    original_stop = service._stop_workers

    def delayed_stop(targets):
        entered.set()
        try:
            assert release.wait(HANG_TIMEOUT)
            original_stop(targets)
        finally:
            finished.set()

    def receive(target, message, before):
        sent.append((target["process"], json.loads(before[0])["task_id"]))
        target["process"].code = 0

    monkeypatch.setattr(service, "_stop_workers", delayed_stop)
    monkeypatch.setattr(service, "_send_shutdown_async", receive)
    service.retire_worker(slot)
    try:
        assert entered.wait(HANG_TIMEOUT)
        replacement = Process()
        next_task = TranscriptionTask("another.wav")
        slot.update(process=replacement, task=next_task, ready=True)
    finally:
        release.set()
        assert finished.wait(HANG_TIMEOUT)
    assert sent == [(old, ts.task_correlation_id(task))]
    assert slot["task"] is next_task and slot["ready"]
    assert replacement.poll() is None


def test_retire_invalidates_a_pending_restart(monkeypatch):
    process = Process(0)
    app, service, task, slot = running(monkeypatch, process)
    callbacks = []
    spawned = []
    app.after = lambda ms, fn: callbacks.append(fn) if ms == 300 else None
    monkeypatch.setattr(service, "start_worker", lambda *args, **kwargs: spawned.append(args))
    service.restart_worker(slot)
    app.worker_events.put({"event": "worker_exit", "return_code": 0,
                           "_pid": process.pid, "_token": slot["token"]})
    service.poll()
    assert callbacks
    service.retire_worker(slot)
    callbacks[0]()
    assert slot not in app.workers
    assert spawned == []


def test_busy_retired_worker_stays_owned_after_done_until_stop_finishes(monkeypatch, tmp_path):
    process = Process()
    app, service, task, slot = running(monkeypatch, process)
    slot["temporary"] = True
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def stop(targets):
        entered.set()
        try:
            assert release.wait(HANG_TIMEOUT)
        finally:
            finished.set()

    monkeypatch.setattr(service, "_stop_workers", stop)
    service.retire_worker(slot)
    try:
        assert entered.wait(HANG_TIMEOUT)
        transcript = tmp_path / "completed.srt"
        transcript.write_text("completed speech", encoding="utf-8")
        app.worker_events.put({"event": "done", "outputs": [str(transcript)],
                               "_pid": process.pid, "_token": slot["token"]})
        service.poll()
        assert task.status == "finished" and slot not in app.workers
        assert [target["process"] for target in service._retiring] == [process]
    finally:
        release.set()
        assert finished.wait(HANG_TIMEOUT)


def test_live_stop_rejects_legacy_empty_done(monkeypatch):
    process = Process()
    app, service, task, slot = running(monkeypatch, process)
    shown = []
    app.show_last_result = shown.append

    def shutdown(*args):
        app.worker_events.put({"event": "done", "outputs": [],
                               "_pid": process.pid, "_token": slot["token"]})
        process.code = 0

    monkeypatch.setattr(service, "_send_shutdown_async", shutdown)
    service.stop_all()
    service.poll()
    assert task.status == "cancelled"
    assert "app stopped" in task.recovery_note
    assert not shown


def test_breadcrumb_file_never_contains_unregistered_values(tmp_path, monkeypatch):
    from core import worker_exit

    path = tmp_path / "exit.json"
    monkeypatch.setenv(worker_exit.EXIT_FILE_ENV, str(path))
    worker_exit.record("transcribe", code="C:/private/نام.wav", family="private",
                       run_id="private")
    raw = path.read_bytes()
    assert b"private" not in raw
    assert worker_exit.read(path) == {"last_stage": "transcribe"}


@pytest.mark.parametrize("mode", [
    "shutdown", "terminate", "kill", "crash", "crash_during_grace", "failed_signal",
    "crash_during_signal", "cooperative_done", "user_cancel",
])
def test_worker_exit_respects_stop_evidence(monkeypatch, mode):
    process = Process(1 if mode == "crash" else None)
    app, service, task, slot = running(monkeypatch, process)
    cancelled = mode in {"shutdown", "terminate", "kill", "cooperative_done", "user_cancel"}
    steps = []

    def shutdown(*args):
        steps.append("shutdown")
        if mode in {"shutdown", "crash_during_grace", "cooperative_done"}:
            process.code = 1 if mode == "crash_during_grace" else 0
        if mode == "cooperative_done":
            app.worker_events.put({"event": "done", "cancelled": True, "outputs": [],
                                   "_pid": process.pid, "_token": slot["token"]})

    def tree_kill(child, *, force):
        assert child is process
        steps.append("kill" if force else "terminate")
        if force or mode in {"terminate", "failed_signal", "crash_during_signal"}:
            process.code = _proc.WORKER_STOP_EXIT_CODE if mode in {"terminate", "kill"} else 1
            return mode != "failed_signal"
        return False

    monkeypatch.setattr(service, "_send_shutdown_async", shutdown)
    monkeypatch.setattr(ts, "kill_process_tree", tree_kill)
    if mode == "user_cancel":
        task.status = "cancelled"
        task.cancelled = True
        process.code = 1
    elif mode != "crash":
        service.stop_all()
    exit_event = {"event": "worker_exit", "return_code": process.code,
                  "_pid": process.pid, "_token": slot["token"]}
    if mode == "crash_during_signal":
        exit_event.update(observed_code="ct2_bad_alloc", exception_family="RuntimeError")
    app.worker_events.put(exit_event)
    service.poll()
    assert task.status == ("cancelled" if cancelled else "error")
    if not cancelled:
        assert task.failure_clue["exit_code"] == "1"
    if mode == "crash_during_signal":
        assert task.error_reason.startswith(worker.OUT_OF_MEMORY_NOTE)


@pytest.mark.parametrize("breadcrumb_failure", [False, True])
def test_watchdog_exit_reads_breadcrumb_before_stdout_closes(monkeypatch, breadcrumb_failure):
    from core import worker_exit

    process = Process(1)
    app = _app()
    service = ts.TranscriptionService(app)
    paths = []

    def spawn(_cmd, **kwargs):
        name = kwargs["env"][worker_exit.EXIT_FILE_ENV]
        paths.append(Path(name))
        monkeypatch.setenv(worker_exit.EXIT_FILE_ENV, name)
        worker_exit.record("language")
        return process

    monkeypatch.setattr(ts.subprocess, "Popen", spawn)
    monkeypatch.setattr(_threads, "safe_thread", lambda *a, **k: None)
    service.start_worker()
    if breadcrumb_failure:
        def no_memory(_path):
            raise MemoryError()

        monkeypatch.setattr(worker_exit, "read", no_memory)
    service._expire_dead_workers(1)
    service._expire_dead_workers(1 + service.DEAD_WORKER_GRACE_S)
    exited = app.worker_events.get_nowait()
    assert exited.get("observed_code") == (None if breadcrumb_failure else "worker_exit_without_report")
    assert exited.get("last_stage") == (None if breadcrumb_failure else "language")
    assert not paths[0].parent.exists()


@pytest.mark.parametrize("operation", ["restart_worker", "retire_worker", "engine", "model"])
@pytest.mark.parametrize("terminal", ["cancelled", "error", "finished"])
def test_explicit_teardown_preserves_terminal_evidence(monkeypatch, tmp_path, operation, terminal):
    process = Process()
    app, service, task, slot = running(monkeypatch, process)
    monkeypatch.setattr(service, "_send_shutdown_async", lambda *a: setattr(process, "code", 0))
    monkeypatch.setattr(service, "_stop_in_background", lambda target, _process, **kw:
                        service._stop_workers([target["stop_target"]]))
    monkeypatch.setattr(service, "_run_finish_hooks", lambda *a: None)
    shown = []
    app.show_last_result = shown.append
    routing = {"_pid": process.pid, "_token": slot["token"]}
    if terminal == "error":
        app.worker_events.put({"event": "error", "message": "Engine failed mid-file", **routing})
    if terminal == "finished":
        transcript = tmp_path / "talk.srt"
        transcript.write_text("A completed transcript", encoding="utf8")
        app.worker_events.put({"event": "done", "outputs": [str(transcript)], **routing})
    if operation in {"engine", "model"}:
        from app import app as app_module
        from core.backends import availability
        from core import model_manager

        app.transcription_service = service
        app._confirm_backend_switch = lambda **kwargs: True
        monkeypatch.setattr(app_module, "save_config", lambda config: None)
        if operation == "engine":
            app.app_config["transcribe_backend"] = "faster_whisper"
            app.transcribe_engine_var = SimpleNamespace(
                get=lambda: availability.VALUE_TO_LABEL["whisper_cpp"],
            )
            app._refresh_engine_status = lambda: None
            app._sync_model_picker_for_engine = lambda: None
            app._refresh_language_model_hint = lambda: None
            app._pick_tinyasr_language = lambda: None
            app._refresh_network_log_window = lambda: None
            app_module.App._on_engine_selected(app)
        else:
            app.app_config["whisper_model"] = "large-v3"
            app.transcribe_model_var = SimpleNamespace(get=lambda: "Tiny")
            app._transcribe_model_label_to_slug = {"Tiny": "tiny"}
            monkeypatch.setattr(model_manager, "catalog_resolve_entry", lambda *_: {"name": "tiny"})
            app._refresh_model_status = lambda: None
            app._sync_translate_option = lambda: None
            app._refresh_language_model_hint = lambda: None
            app._refresh_accuracy_row = lambda: None
            app_module.App._on_model_selected(app)
    else:
        getattr(service, operation)(slot)
    app.worker_events.put({"event": "worker_exit", "return_code": process.code, **routing})
    service.poll()
    assert task.status == terminal
    assert shown == ([task] if terminal == "finished" else [])
    if terminal == "error":
        assert task.error_reason == "Transcription failed: Engine failed mid-file"
    if terminal == "cancelled":
        assert "app stopped" in task.recovery_note
    assert (slot in app.workers) == (operation == "restart_worker")


def test_watchdog_keeps_its_explicit_failure(monkeypatch):
    process = Process()
    _, service, task, slot = running(monkeypatch, process)
    monkeypatch.setattr(service, "_send_shutdown_async", lambda *a: setattr(process, "code", 1))
    service._restart_wedged_worker(slot, 60)
    assert task.status == "error"
    assert task.failure_clue["failure_site"] == "parent.watchdog"


@pytest.mark.parametrize(("kind", "code", "stage"), [
    ("silent", "worker_exit_without_report", "diarize"),
    ("closed", "worker_system_exit", "transcribe"),
    ("bootstrap", "worker_import_failed", None),
    ("native", "worker_native_abort", "write"),
    ("invalid", "worker_exit_unclassified", None),
    ("legacy", "worker_exit_unclassified", None),
])
def test_fake_worker_exit_uses_closed_evidence(monkeypatch, kind, code, stage):
    app = _app()
    service = ts.TranscriptionService(app)
    paths = []

    def spawn(_cmd, **kwargs):
        from core.worker_exit import EXIT_FILE_ENV, record, record_bootstrap_error

        path = Path(kwargs["env"][EXIT_FILE_ENV])
        paths.append(path)
        monkeypatch.setenv(EXIT_FILE_ENV, str(path))
        lines = []
        if kind in {"silent", "closed", "native"}:
            record(stage)
        if kind == "closed":
            monkeypatch.setattr(worker, "_try_emit_failure", lambda *a: False)
            monkeypatch.setattr(worker, "_emit_stderr_failure", lambda *a: None)
            worker._report_error(SystemExit(1), SimpleNamespace(_telemetry_stage=stage))
        if kind == "bootstrap":
            record_bootstrap_error(ModuleNotFoundError("private/نام.wav"))
        if kind == "native":
            lines = ["Fatal Python error: Aborted\n", "\n",
                     "Current thread 0x00000abc (most recent call first):\n",
                     '  File "C:\\private\\نام.wav", line 1 in native\n']
        if kind == "invalid":
            path.write_text(json.dumps({"observed_code": "private/نام.wav"}), encoding="utf8")
        return SimpleNamespace(pid=4242, stdout=iter(lines), wait=lambda: 1)

    monkeypatch.setattr(ts.subprocess, "Popen", spawn)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kwargs: target())
    monkeypatch.setattr(service, "_engine_snapshot", lambda: {})
    service.start_worker()
    events = list(app.worker_events.queue)
    exited = next(event for event in events if event["event"] == "worker_exit")
    assert "private" not in str(exited)
    clue = failure_clue.parent_clue("parent.worker_exit", exit_code=1, event=exited)
    assert clue["observed_code"] == code
    assert clue.get("last_stage") == stage
    assert not paths[0].parent.exists()


def test_breadcrumb_cannot_follow_an_old_job_into_a_reused_worker(tmp_path, monkeypatch):
    from core import worker_exit

    path = tmp_path / "exit.json"
    monkeypatch.setenv(worker_exit.EXIT_FILE_ENV, str(path))
    worker_exit.record("diarize", run_id="1" * 16)
    breadcrumb = worker_exit.read(path)
    assert worker_exit.combine(breadcrumb, {}, "2" * 16) == {}
    assert worker_exit.combine(breadcrumb, {}, "1" * 16)["last_stage"] == "diarize"


@pytest.mark.parametrize("module", ["transcriber", "failure_clue"])
def test_source_worker_captures_real_bootstrap_error(tmp_path, module):
    from core import worker_exit
    import os

    path = tmp_path / "exit.json"
    script = """
import builtins
import runpy
import sys
original = builtins.__import__
def missing(name, *args, **kwargs):
    if name == sys.argv[1] and len(args) > 3 and args[3] == 1:
        raise ImportError('test path نام.wav')
    return original(name, *args, **kwargs)
builtins.__import__ = missing
runpy.run_module('core.worker', run_name='__main__')
"""
    result = subprocess.run(
        [sys.executable, "-c", script, module], capture_output=True, timeout=HANG_TIMEOUT,
        env={**os.environ, worker_exit.EXIT_FILE_ENV: str(path)}, **_proc.new_session_kwargs(),
    )
    assert result.returncode == 1
    assert worker_exit.read(path) == {"observed_code": "worker_import_failed"}
    assert b".wav" not in path.read_bytes()


@pytest.mark.parametrize(("status", "code"), [
    (0x40010004, "worker_os_terminated"),
    (0xC0000017, "worker_os_memory_exhausted"),
    (0xC000012D, "worker_os_memory_exhausted"),
])
def test_windows_uses_specific_os_status(monkeypatch, status, code):
    monkeypatch.setattr(failure_clue.sys, "platform", "win32")
    assert failure_clue.exit_observed_code(status) == code


@pytest.mark.skipif(sys.platform != "win32", reason="Windows exit code")
@pytest.mark.parametrize("method", ["terminate", "kill", "tree", "app_stop"])
def test_windows_termination_of_owned_child_returns_one(method):
    process = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.read(1)"], stdin=subprocess.PIPE,
        **_proc.new_session_kwargs(),
    )
    try:
        if method == "app_stop":
            assert _proc.stop_transcription_tree(process, force=True)
        elif method == "tree":
            _proc.kill_process_tree(process, force=True)
        else:
            getattr(process, method)()
        expected = _proc.WORKER_STOP_EXIT_CODE if method == "app_stop" else 1
        assert process.wait(timeout=HANG_TIMEOUT) == expected
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=HANG_TIMEOUT)
        if process.stdin is not None:
            process.stdin.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows exit code")
def test_app_stop_signals_the_worker_and_its_real_descendant():
    import psutil

    # Keep both readers blocked until termination. A sleeping descendant
    # could exit normally during the wait and hide a missed tree signal.
    script = """
import subprocess
import sys
child = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read(1)'], stdin=sys.stdin,
                         creationflags=subprocess.CREATE_NO_WINDOW)
print(child.pid, flush=True)
sys.stdin.read(1)
"""
    worker_process = subprocess.Popen(
        [sys.executable, "-c", script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        **_proc.new_session_kwargs(),
    )
    child = None
    stream = worker_process.stdout
    try:
        assert stream is not None
        child = psutil.Process(int(stream.readline()))
        assert _proc.stop_transcription_tree(worker_process, force=True)
        assert worker_process.wait(timeout=HANG_TIMEOUT) == _proc.WORKER_STOP_EXIT_CODE
        child.wait(timeout=HANG_TIMEOUT)
    finally:
        if stream is not None:
            stream.close()
        if worker_process.poll() is None:
            worker_process.kill()
            worker_process.wait(timeout=HANG_TIMEOUT)
        if child is not None and child.is_running():
            child.kill()
            child.wait(timeout=HANG_TIMEOUT)
        if worker_process.stdin is not None:
            worker_process.stdin.close()
