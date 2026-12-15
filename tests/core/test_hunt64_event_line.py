"""The parent needs a complete JSON line even after stray native output."""

import io
import json
import sys

import pytest

from core import worker
from core.task import TranscriptionTask


@pytest.mark.parametrize("event", ["ready", "done", "live_result"])
def test_worker_transition_survives_unterminated_diagnostic(monkeypatch, event):
    merged = io.StringIO()
    monkeypatch.setattr(sys, "stdout", merged)
    monkeypatch.setattr(worker, "_stdout_is_process_fd1", lambda: True)
    monkeypatch.setattr(worker, "_report_gpu_fallback", lambda: None)
    monkeypatch.setattr(worker, "record", lambda: None)
    merged.write("native progress 100%")
    if event == "live_result":
        worker.emit(event, id="chunk", text="word")
    elif event == "ready":
        worker.emit("ready", device="cpu")
    else:
        task = TranscriptionTask("talk.wav")
        task.output_paths = ["talk.txt"]
        worker._emit_done(task, task.file_path, "job-1")
    worker.emit("heartbeat", ts=100.0)

    parsed = []
    for line in merged.getvalue().splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            parsed.append(value["event"])
    assert parsed == [event, "heartbeat"]
