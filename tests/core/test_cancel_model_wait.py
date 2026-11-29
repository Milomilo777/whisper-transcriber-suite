"""A cancelled task must not stay pinned while the model load it waits for runs.

The cooperative-cancel contract (docs/ARCHITECTURE.md, "Cancellation contract"):
the transcriber checks ``task.cancelled`` between segments. The wait for
``MODEL_READY`` sits BEFORE the first segment, and a lazy model reload (the
web/LAN server after a language-model job releases the general model, or a
worker that switched engines per file) can take tens of seconds to minutes —
long enough for a Cancel during it to look dead and the worker to stay busy.
The wait loop must honour the cancel like every other pre-decode stage.
"""
from __future__ import annotations

import threading

import pytest


def test_cancel_during_model_wait_ends_the_task_promptly(monkeypatch, tmp_path):
    import core.transcriber as t
    from core.task import TranscriptionTask

    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"\x00")  # presence only; never decoded here
    task = TranscriptionTask(str(audio))
    task.output_formats = ["srt"]

    # The model is (still) loading and never becomes ready on its own, and a
    # cancel arrives while transcribe() waits for it — like a control applied
    # to the in-flight task during a lazy reload.
    monkeypatch.setattr(t, "MODEL", None)
    monkeypatch.setattr(t, "PIPELINE", None)
    monkeypatch.setattr(t, "MODEL_READY", False)
    monkeypatch.setattr(t, "MODEL_ERROR", None)

    def _cancel_soon() -> None:
        task.cancelled = True

    timer = threading.Timer(0.3, _cancel_soon)
    timer.start()

    done = threading.Event()

    def _run() -> None:
        try:
            t.transcribe(task, log_cb=lambda message: None)
        finally:
            done.set()

    worker = threading.Thread(target=_run, name="probe-transcribe", daemon=True)
    worker.start()
    # Without the cancel check the wait loop spins until MODEL_READY flips;
    # with it, the task ends right after the cancel lands.
    assert done.wait(5.0), (
        "transcribe() did not return after the task was cancelled while "
        "waiting for the model to become ready"
    )
    timer.cancel()
    worker.join(1.0)

    assert task.cancelled is True
    assert task.output_paths is None, "a cancelled pre-decode task wrote outputs"


def test_model_wait_still_waits_and_then_decodes(monkeypatch, tmp_path):
    """Control: without a cancel the same wait proceeds once the model is ready."""
    import core.transcriber as t
    from core.task import TranscriptionTask

    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"\x00")
    task = TranscriptionTask(str(audio))
    task.output_formats = ["srt"]

    monkeypatch.setattr(t, "MODEL", None)
    monkeypatch.setattr(t, "MODEL_READY", False)
    monkeypatch.setattr(t, "MODEL_ERROR", None)
    monkeypatch.setattr(t, "get_duration", lambda p: 100.0)
    monkeypatch.setattr(t._checkpoint, "delete_checkpoint", lambda *a, **k: None)

    class _Seg:
        start = 0.0
        end = 5.0
        text = " hi"
        words = None

    class _Info:
        language = "en"
        language_probability = 0.9
        duration = 100.0

    decode_paths: list[object] = []

    class _Model:
        def transcribe(self, path, **kwargs):
            decode_paths.append(path)
            return iter([_Seg()]), _Info()

    def _flip_ready() -> None:
        # Through monkeypatch, so both values are restored at teardown even
        # though this runs on the timer thread after the assert below.
        monkeypatch.setattr(t, "MODEL", _Model())
        monkeypatch.setattr(t, "MODEL_READY", True)

    timer = threading.Timer(0.4, _flip_ready)
    timer.start()

    try:
        t.transcribe(task, log_cb=lambda message: None)
    finally:
        timer.cancel()

    assert decode_paths, "the decode never ran after the model became ready"
