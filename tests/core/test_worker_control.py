"""Tests for the worker's cooperative cancel/pause/resume control channel.

The worker reads stdin on a dedicated thread so it can apply control
commands to the in-flight task while the main thread is blocked inside
transcribe(). The transcriber polls ``task.cancelled`` / ``task.paused``
between segments. These tests cover the flag-flipping helpers and the
threaded routing (a control command reaching a running transcribe),
without a real Whisper model.
"""
from __future__ import annotations

import io
import json
import threading
import time
import types

import pytest

from core import worker, transcriber as tr, _checkpoint as cp
from tests.core.test_transcription_endpoint_bounds import Segment, endpoint_case, install_model, output_task

from tests.timing import HANG_TIMEOUT

_post_pipeline = tr._run_post_pipeline


@pytest.fixture(autouse=True)
def _reset_current_task():
    """Never let _current_task leak between tests."""
    worker._set_current_task(None)
    yield
    worker._set_current_task(None)


def _task() -> types.SimpleNamespace:
    return types.SimpleNamespace(cancelled=False, paused=False)


def test_apply_control_cancel_sets_flag():
    t = _task()
    worker._set_current_task(t)
    worker._apply_control("cancel")
    assert t.cancelled is True


def test_apply_control_pause_then_resume():
    t = _task()
    worker._set_current_task(t)
    worker._apply_control("pause")
    assert t.paused is True
    worker._apply_control("resume")
    assert t.paused is False


def test_apply_control_without_current_task_is_noop():
    worker._set_current_task(None)
    # Must not raise.
    worker._apply_control("cancel")
    worker._apply_control("pause")
    worker._apply_control("resume")


def test_apply_control_unknown_action_is_noop():
    t = _task()
    worker._set_current_task(t)
    worker._apply_control("self-destruct")
    assert t.cancelled is False and t.paused is False


class _GatedStdin:
    """Iterable stdin stub. Yields the first line immediately, then
    blocks every subsequent line until ``gate`` is set — so a control
    command is only read AFTER the main thread has registered the task
    (the real-world ordering; avoids a false race in the test)."""

    def __init__(self, lines, gate: threading.Event):
        self._lines = list(lines)
        self._gate = gate
        self._i = 0

    def __iter__(self):
        return self

    def __next__(self):
        if self._i == 0:
            self._i += 1
            return self._lines[0]
        if not self._gate.wait(timeout=HANG_TIMEOUT):
            raise StopIteration
        if self._i < len(self._lines):
            line = self._lines[self._i]
            self._i += 1
            return line
        raise StopIteration


def test_control_command_cancels_running_transcribe(monkeypatch, capsys):
    """End-to-end through main(): a 'cancel' read on the reader thread
    reaches a transcribe that is actively polling task.cancelled."""
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)

    running = threading.Event()

    def fake_transcribe(task, progress_cb, log_cb, language_cb=None):
        # Simulate a long transcribe that honours cooperative cancel.
        running.set()  # tell the gated stdin it's safe to deliver 'cancel'
        deadline = time.monotonic() + HANG_TIMEOUT
        while time.monotonic() < deadline:
            if task.cancelled:
                return
            threading.Event().wait(0.01)
        raise AssertionError("transcribe was never cancelled")

    monkeypatch.setattr(worker, "transcribe", fake_transcribe)

    lines = [
        json.dumps({"action": "transcribe", "file_path": "/tmp/x.wav"}) + "\n",
        json.dumps({"action": "cancel"}) + "\n",
        json.dumps({"action": "shutdown"}) + "\n",
    ]
    monkeypatch.setattr(worker.sys, "stdin", _GatedStdin(lines, running))

    rc = worker.main()
    assert rc == 0
    events = [json.loads(l) for l in capsys.readouterr().out.strip().splitlines() if l.strip()]
    kinds = [e["event"] for e in events]
    assert "started" in kinds and "done" in kinds


def test_done_is_emitted_after_the_in_flight_task_is_cleared(monkeypatch, capsys):
    """A control command racing the end of a task must not land on the
    finished task (and be swallowed) while it is actually meant for the
    next queued task.

    The parent only learns the task ended from the "done" event, so the
    worker must clear the in-flight slot BEFORE emitting it.
    """
    monkeypatch.setattr(worker, "load_existing_model", lambda cb: True)

    seen: dict[str, object] = {}

    def fake_transcribe(task, progress_cb, log_cb, language_cb=None):
        seen["task"] = task

    real_emit = worker.emit

    def spy_emit(event, **payload):
        if event == "done":
            seen["current_at_done"] = worker._current_task
            # Simulate a cancel racing in while "done" is on the wire.
            worker._apply_control("cancel")
            task = seen["task"]
            seen["cancel_flipped"] = bool(getattr(task, "cancelled", False))
        real_emit(event, **payload)

    monkeypatch.setattr(worker, "transcribe", fake_transcribe)
    monkeypatch.setattr(worker, "emit", spy_emit)

    inputs = (
        json.dumps({"action": "transcribe", "file_path": "/tmp/x.wav"}) + "\n"
        + json.dumps({"action": "shutdown"}) + "\n"
    )
    monkeypatch.setattr(worker.sys, "stdin", io.StringIO(inputs))

    assert worker.main() == 0

    assert seen["current_at_done"] is None
    assert seen["cancel_flipped"] is False


@pytest.mark.parametrize("prefix", [False, True])
def test_cancel_during_native_decode(endpoint_case, monkeypatch, prefix):
    task = output_task(endpoint_case)
    stopped = threading.Event()
    saved = []

    def exit_worker(code):
        saved.append(cp.checkpoint_path(task.file_path).exists())
        stopped.set()

    def decode():
        if prefix:
            yield Segment(0., 1., "می‌روم 中文")
        worker._apply_control("cancel", task)
        stopped.wait(2)

    monkeypatch.setattr(worker, "_hard_exit", exit_worker)
    monkeypatch.setattr(worker, "_current_task", task)
    install_model(monkeypatch, decode())
    tr.transcribe(task)
    assert saved == [prefix]
    if prefix:
        assert json.loads(cp.checkpoint_path(task.file_path).read_text("utf-8"))["segments"][0]["text"] == "می‌روم 中文"


def test_cancel_cannot_kill_unsaved_clip(monkeypatch, endpoint_case):
    task = output_task(endpoint_case)
    task.cancelled = True
    task.output_paths = tr._WrittenOutputs()
    task.output_paths.partial_unsaved = True
    task.cancel_save = lambda: True
    monkeypatch.setattr(worker, "_current_task", task)
    monkeypatch.setattr(worker, "_hard_exit", lambda code: pytest.fail("lost clip"))
    worker._stop_native_call(task)


@pytest.mark.parametrize("stage", ["model", "language", "alignment"])
def test_native_stage_cancel(endpoint_case, monkeypatch, stage):
    from core import alignment

    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(0., 1.)])
    exited = threading.Event()
    checks = []

    def blocked(*args, **kwargs):
        worker._apply_control("cancel", task)
        checks.append(exited.wait(2))

    monkeypatch.setattr(worker, "_current_task", task)
    monkeypatch.setattr(worker, "_hard_exit", lambda code: exited.set())
    if stage == "alignment":
        monkeypatch.setattr(tr, "_run_post_pipeline", _post_pipeline)
        monkeypatch.setitem(tr.config, "alignment", "stable_ts")
        monkeypatch.setattr(alignment, "is_available", lambda: True)
        monkeypatch.setattr(alignment, "refine_word_timestamps_in_place", blocked)
    else:
        monkeypatch.setattr(tr, "_ensure_default_backend_loaded" if stage == "model" else "_apply_language_prior", blocked)
    tr.transcribe(task)
    assert checks == [True]
    assert cp.checkpoint_path(task.file_path).exists() == (stage == "alignment")


def test_native_exit_keeps_first_side_before_unwind(endpoint_case, monkeypatch):
    from tests.core.test_channel_transcription import recording

    task = output_task(endpoint_case)
    recording(endpoint_case.audio)
    task.audio_track, task.separate_channels = 0, True
    kept, exits = [], []
    task.kept_text_cb = kept.append
    monkeypatch.setattr(cp, "partials_dir", lambda: endpoint_case.audio.parent)
    monkeypatch.setattr(cp, "scratch_dir", lambda: endpoint_case.audio.parent)
    monkeypatch.setattr(worker, "_current_task", task)
    monkeypatch.setattr(worker, "_hard_exit", lambda code: exits.append(list(kept)))

    def decode():
        yield Segment(0., 1., "می‌روم 中文")
        task.cancelled = True
        worker._stop_native_call(task)

    install_model(monkeypatch, decode())
    tr.transcribe(task)
    assert len(kept) == 1 and exits == [kept]
