"""A successful pipe probe says nothing about a discarded terminal record."""

import errno
import io
import json
import sys

import pytest

from core import worker
from core.task import TranscriptionTask


@pytest.mark.parametrize("event", ["ready", "done", "error"])
@pytest.mark.parametrize("failure", ["write", "flush"])
def test_rejected_terminal_write_with_healthy_probe(monkeypatch, event, failure):
    pipe = io.StringIO()

    class Pipe:
        failed = False

        def write(self, data):
            assert data, "a transition must not issue a second, empty write"
            if failure == "write" and not self.failed and data.strip():
                self.failed = True
                raise OSError(errno.EINVAL, "Invalid argument")
            return pipe.write(data)

        def flush(self):
            if failure == "flush" and not self.failed:
                self.failed = True
                raise OSError(errno.EINVAL, "Invalid argument")
            pipe.flush()

        def fileno(self):
            return 1

    output = Pipe()
    monkeypatch.setattr(worker, "_output_pipe_reported", False)
    monkeypatch.setattr(worker, "_report_gpu_fallback", lambda: None)
    monkeypatch.setattr(worker, "record", lambda: None)
    monkeypatch.setattr(worker, "_quiet_stdout_for_exit", lambda: pytest.fail("pipe is live"))
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys, "stderr", pipe)
    task = TranscriptionTask("talk.wav")
    if event == "ready":
        worker.emit("ready", task_id="job-1")
    elif event == "done":
        worker._emit_done(task, task.file_path, "job-1")
    else:
        worker._report_error(RuntimeError("failed"), task, file_path=task.file_path, task_id="job-1")

    assert output.failed
    assert not worker._output_pipe_reported
    records = [json.loads(line) for line in pipe.getvalue().splitlines() if line.startswith("{")]
    assert [r.get("task_id") for r in records if r["event"] == event] == ["job-1"]
