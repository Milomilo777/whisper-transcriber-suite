"""Worker failures remain observable even when ordinary error reporting breaks."""
from __future__ import annotations

import io
import json
import sys
import threading
from types import SimpleNamespace

import pytest

from core import worker, failure_clue
from tests.core.test_worker_error_outputs import _run
from tests.timing import HANG_TIMEOUT


@pytest.mark.parametrize("exc", [SystemExit(1), KeyboardInterrupt()])
def test_task_baseexception_reports_class_and_phase(monkeypatch, capsys, exc):
    def fail(task, *args, **kwargs):
        task._failure_site = "worker.segments"
        task.output_paths = ["kept.srt"]
        raise exc

    errors = [e for e in _run(monkeypatch, capsys, fail) if e["event"] == "error"]
    assert len(errors) == 1
    assert errors[0]["failure_site"] == "worker.segments"
    assert errors[0]["diag"]["cls"] == type(exc).__name__
    assert errors[0]["outputs"] == ["kept.srt"]


def test_unprintable_exception_still_reports_original_family(monkeypatch, capsys):
    class Unprintable(RuntimeError):
        def __str__(self):
            raise MemoryError()

    def fail(task, *args, **kwargs):
        task._failure_site = "worker.prepare"
        raise Unprintable()

    errors = [e for e in _run(monkeypatch, capsys, fail) if e["event"] == "error"]
    assert len(errors) == 1
    assert errors[0]["exception_family"] == "RuntimeError"
    assert errors[0]["failure_site"] == "worker.prepare"


def test_refused_resume_stays_out_of_stderr_diagnostics(monkeypatch, capsys):
    from core.task import RESUME_REFUSED

    monkeypatch.setattr(worker, "_try_emit_failure", lambda *args: False)
    worker._report_error(worker._ResumeRefused(RESUME_REFUSED), file_path="input.wav", site="worker.prepare")
    fallback = json.loads(capsys.readouterr().err)
    assert fallback["event"] == "error" and fallback["file_path"] == "input.wav"
    assert "diag" not in fallback


def test_unexpected_prepare_failure_still_has_a_diagnostic(monkeypatch, capsys):
    from core.task import RESUME_REFUSED

    def fail(task, *args, **kwargs):
        task._failure_site = "worker.prepare"
        raise RuntimeError("unexpected: " + RESUME_REFUSED)

    errors = [e for e in _run(monkeypatch, capsys, fail) if e["event"] == "error"]
    assert errors[0]["diag"]["cls"] == "RuntimeError"


def test_top_level_failure_is_reported(monkeypatch, capsys):
    def fail():
        raise MemoryError("UserUniqueName.wav")

    monkeypatch.setattr(worker, "_main", fail)
    assert worker.main() == 1
    errors = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert errors[-1]["event"] == "error"
    assert errors[-1]["exception_family"] == "MemoryError"
    assert "useruniquename" not in str(errors[-1]["diag"])


def test_stdin_thread_failure_is_reported_and_returns_nonzero(monkeypatch, capsys):
    class BrokenInput:
        def read(self, count):
            raise UnicodeError("private input")

    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)
    monkeypatch.setattr(sys, "stdin", BrokenInput())
    assert worker.main() == 1
    errors = [json.loads(line) for line in capsys.readouterr().out.splitlines()
              if json.loads(line)["event"] == "error"]
    assert errors and errors[0]["exception_family"] == "UnicodeError"


def test_broken_stdout_reports_closed_fields_on_stderr(monkeypatch, capsys):
    def fail(task, *args, **kwargs):
        task._failure_site = "worker.features"
        raise MemoryError("private-secret.wav")

    real_emit = worker.emit

    def emit(event, **payload):
        if event == "error":
            raise OSError("stdout write failed")
        return real_emit(event, **payload)

    monkeypatch.setattr(worker, "emit", emit)
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)
    monkeypatch.setattr(worker, "transcribe", fail)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"action":"transcribe","file_path":"private.wav"}\n'))
    worker.main()
    stderr = capsys.readouterr().err
    records = [json.loads(line) for line in stderr.splitlines() if line.startswith('{"event":')]
    assert records and records[0]["exception_family"] == "MemoryError"
    assert records[0]["failure_site"] == "worker.features"
    assert records[0]["file_path"] == "private.wav"
    assert "private" not in str({k: v for k, v in records[0].items() if k != "file_path"})


def test_background_thread_baseexception_uses_worker_protocol(monkeypatch, capsys):
    def fail():
        raise SystemExit(1)

    def main():
        thread = threading.Thread(target=fail)
        thread.start()
        thread.join()
        return 0

    monkeypatch.setattr(worker, "_main", main)
    worker.main()
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert any(e["event"] == "error" and e["diag"]["cls"] == "SystemExit" for e in events)


@pytest.mark.parametrize("lines,family,code", [
    (["Traceback (most recent call last):",
      '  File "C:/private/input.py", line 10, in process',
      "MemoryError: private input.wav"], "MemoryError", "none"),
    (["Traceback (most recent call last):",
      '  File "C:/private/faster_whisper/transcribe.py", line 15, in generate_segments',
      "RuntimeError: CUDA failed with error out of memory"], "RuntimeError", "cuda_out_of_memory"),
    (["terminate called after throwing an instance of 'std::bad_alloc'",
      "  what():  std::bad_alloc"], "RuntimeError", "ct2_bad_alloc"),
    (["Traceback (most recent call last):",
      '  File "C:/private/faster_whisper/transcribe.py", line 15, in generate_segments',
      "RuntimeError: C:/private/CUDA failed with error out of memory.wav"], "RuntimeError", "none"),
    (["C:/private/MemoryError.wav", "private code 1"], "other", "none"),
])
def test_stderr_classifier_keeps_only_registered_values(lines, family, code):
    result = failure_clue.stderr_clue(lines)
    assert result["exception_family"] == family
    assert result["observed_code"] == code
    assert "private" not in str(result)


def test_parent_attaches_stderr_clue_to_exit_row(monkeypatch):
    from app.services import transcription_service as ts
    from core import _threads
    from tests.core.test_worker_lifecycle_c251b import _app

    app = _app()
    service = ts.TranscriptionService(app)
    process = SimpleNamespace(pid=4242, stdout=iter([
        "Traceback (most recent call last):\n",
        '  File "C:/private/input.py", line 10, in process\n',
        "MemoryError: private.wav\n",
    ]), wait=lambda: 1)
    monkeypatch.setattr(ts.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kwargs: target())
    monkeypatch.setattr(service, "_engine_snapshot", lambda: {})
    service.start_worker()
    events = []
    while not app.worker_events.empty():
        events.append(app.worker_events.get_nowait())
    exited = next(e for e in events if e["event"] == "worker_exit")
    task = SimpleNamespace()
    ts._remember_failure_clue(task, app.workers[0], event=exited,
                              site="parent.worker_exit", exit_code=1)
    assert task.failure_clue["exception_family"] == "MemoryError"
    assert task.failure_clue["failure_site"] == "parent.worker_exit"
    assert task.failure_clue["exit_code"] == "1"
    assert "private" not in str(task.failure_clue)


@pytest.mark.parametrize("name", ["ImportError", "ModuleNotFoundError"])
def test_terminal_bootstrap_import_failure_gets_closed_reason(name):
    clue = failure_clue.stderr_clue([
        "Traceback (most recent call last):",
        '  File "C:/private/worker.py", line 10, in <module>',
        f"{name}: private module name",
    ])
    row = failure_clue.parent_clue("parent.worker_exit", exit_code=1, event=clue)
    assert row["observed_code"] == "worker_import_failed"
    assert "private" not in str(row)


def test_failed_startup_event_keeps_model_cause_on_stderr(monkeypatch, capsys):
    real_emit = worker.emit

    def broken_startup(event, **payload):
        if event == "startup_error":
            raise OSError("synthetic stdout failure")
        real_emit(event, **payload)

    monkeypatch.setattr(worker, "emit", broken_startup)
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: False)
    monkeypatch.setattr(worker, "get_model_error", lambda: "private model path")
    monkeypatch.setattr(worker, "get_model_failure_clue", lambda: {
        "exception_family": "RuntimeError", "observed_code": "model_load_failed",
    })
    assert worker.main() == 1
    records = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    assert len(records) == 1
    assert records[0]["event"] == "startup_error"
    assert records[0]["failure_site"] == "worker.model"
    assert records[0]["observed_code"] == "model_load_failed"
    assert "private" not in str(records)


def test_fatal_event_is_framed_after_unterminated_native_stdout(monkeypatch):
    merged_pipe = io.StringIO()
    monkeypatch.setattr(sys, "stdout", merged_pipe)
    monkeypatch.setattr(worker, "_stdout_is_process_fd1", lambda: True)
    merged_pipe.write("unterminated native output")
    worker._report_error(SystemExit(1), file_path="input.wav", task_id="task-1")
    records = [json.loads(line) for line in merged_pipe.getvalue().splitlines() if line.startswith("{")]
    assert [record["event"] for record in records] == ["error"]
    assert records[0]["task_id"] == "task-1"


def test_broken_command_queue_reports_instead_of_hanging(monkeypatch, capsys):
    reader = None

    class BrokenQueue:
        def put(self, command):
            nonlocal reader
            reader = threading.current_thread()
            raise MemoryError()

        def get(self, **kwargs):
            raise worker.queue.Empty()

    monkeypatch.setattr(worker, "queue", SimpleNamespace(Queue=BrokenQueue, Empty=worker.queue.Empty))
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"action":"shutdown"}\n'))
    assert worker.main() == 1
    # main can report the first failed put while the reader is still in
    # its finally block. Its second failure (the EOF sentinel) must not
    # reach the next in-process worker session.
    assert reader is not None
    reader.join(HANG_TIMEOUT)
    assert not reader.is_alive()
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert any(e.get("exception_family") == "MemoryError" for e in events)


def test_diagnostic_allocation_failure_keeps_minimal_error(monkeypatch, capsys):
    from core import diagnostic

    def unavailable(*a, **k):
        raise MemoryError()

    monkeypatch.setattr(diagnostic, "build", unavailable)

    def fail(task, *a, **k):
        task._failure_site = "worker.output"
        raise RuntimeError("failed")

    errors = [e for e in _run(monkeypatch, capsys, fail) if e["event"] == "error"]
    assert len(errors) == 1
    assert errors[0]["diag"] == {"cls": "RuntimeError"}
    assert errors[0]["failure_site"] == "worker.output"
    assert errors[0]["exception_family"] == "RuntimeError"


def test_stderr_fallback_keeps_written_outputs_for_parent_salvage(monkeypatch, capsys):
    def broken_emit(*args, **kwargs):
        raise OSError("stdout write failed")

    monkeypatch.setattr(worker, "emit", broken_emit)
    task = SimpleNamespace(output_paths=["result.srt"], _failure_site="worker.output")
    worker._report_error(RuntimeError("late failure"), task, task_id="task-1")
    event = json.loads(capsys.readouterr().err)
    assert event["outputs"] == ["result.srt"] and event["task_id"] == "task-1"
    assert "result.srt" not in str(event["diag"])


def test_cancel_done_delivery_error_keeps_outputs(monkeypatch, capsys):
    def broken_done(*a, **k):
        raise OSError("delivery failed")

    monkeypatch.setattr(worker, "_emit_done", broken_done)

    def fail(task, *args, **kwargs):
        task.cancelled = True
        task.output_paths = ["result.srt"]
        raise RuntimeError("stopped after writing")

    errors = [e for e in _run(monkeypatch, capsys, fail) if e["event"] == "error"]
    assert errors[0]["outputs"] == ["result.srt"]


@pytest.mark.parametrize("code,platform,loading,expected", [
    *((value, "win32", False, "Repair the installation")
      for status in (0xC0000135, 0xC0000139, 0xC0000142)
      for value in (status, status - 2**32)),
    (-1073741819, "win32", True, "Try the CPU"),
    (0xC0000005, "win32", False, "try the file again"),
    (0xC0000444, "win32", False, "try the file again"),
    (-15, "linux", False, "SIGTERM"),
    (-9876, "linux", False, "try the file again"),
    (1, "win32", False, "try the file again"),
])
def test_exit_advice(code, platform, loading, expected, monkeypatch):
    from app.services import transcription_service as ts

    monkeypatch.setattr(ts, "sys", SimpleNamespace(platform=platform))
    text = ts._exit_reason({"return_code": code, "_gpu_loading": loading})
    assert expected in text and str(-code if expected == "SIGTERM" else code) in text
    if platform == "win32" and code != 1:
        assert f"0x{code & 0xffffffff:08X}" in text


@pytest.mark.parametrize("boundary", ["", '{"event":"ready"}', '{"event":"progress","last_stage":"decode"}'])
def test_exit_burst(monkeypatch, boundary):
    from app.services import transcription_service as ts
    from core import _threads
    from tests.core.test_worker_lifecycle_c251b import _app

    app = _app()
    service = ts.TranscriptionService(app)
    lines = ['{"event":"log","message":"Checking the GPU with a short warm-up pass..."}',
             'Traceback (most recent call last):', '  File "C:/private/گفت‌وگو.py", line 10, in process',
             'MemoryError: private transcript', boundary, 'Fatal Python error: Aborted', '',
             'Current thread 0x1234 (most recent call first):', '  <no Python frame>']
    process = SimpleNamespace(pid=4242, stdout=iter(line + "\n" for line in lines), wait=lambda: 1)
    monkeypatch.setattr(ts.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(_threads, "safe_thread", lambda target, **kwargs: target())
    monkeypatch.setattr(service, "_engine_snapshot", lambda: {})
    service.start_worker()
    event = next(e for e in app.worker_events.queue if e["event"] == "worker_exit")
    assert "private" not in str(event)
    if boundary:
        assert event["observed_code"] == "worker_native_abort"
        assert not event.get("_gpu_loading")
    else:
        assert event["exception_family"] == "MemoryError"
        assert event["_gpu_loading"]


def test_waiting_exit(monkeypatch):
    from app.services import transcription_service as ts
    from core.task import TranscriptionTask
    from tests.core.test_worker_lifecycle_c251b import _app

    monkeypatch.setattr(ts, "sys", SimpleNamespace(platform="win32"))
    task = TranscriptionTask("語.wav")
    task.status = "waiting"
    service = ts.TranscriptionService(_app(queue=[task], history=None))
    event = {"return_code": 0xC0000135}
    for token in (1, 2):
        service._note_failed_start({"token": token}, event=event)
        if token == 1:
            assert task.status == "waiting"
    assert task.status == "error" and "Repair the installation" in task.error_reason


def test_abort_after_recorded_failure():
    from core.worker_exit import combine

    record = {"run_id": "current", "observed_code": "worker_import_failed"}
    abort = {"observed_code": "worker_native_abort"}
    assert combine(record, abort, "old") == abort
    assert combine(record, abort, "current")["observed_code"] == "worker_import_failed"
