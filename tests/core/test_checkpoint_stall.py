"""A persistently failing checkpoint target must not stall transcription.

Covers the bounded retry window in ``core._checkpoint.write_checkpoint``, the
scratch-file cleanup for every exception type, and the consecutive-failure
skip in ``core.transcriber._write_periodic_checkpoint``.
"""
from __future__ import annotations

import threading
import time

import pytest

from core import _checkpoint as cp
from core import transcriber as t
from core.task import TranscriptionTask
from tests.timing import HANG_TIMEOUT, ManualClock


def _write(source: str, segments: list) -> None:
    cp.write_checkpoint(
        source, backend="faster_whisper", model_name="m", language="en",
        language_probability=0.9, cfg_fingerprint="x", last_end_time=1.0,
        segments=segments, checkpoint_time=time.time(),
    )


@pytest.fixture
def source(monkeypatch, tmp_path):
    monkeypatch.setattr(cp, "partials_dir", lambda: tmp_path)
    p = tmp_path / "audio.wav"
    p.write_bytes(b"x")
    return str(p)


def test_a_permanently_locked_target_stalls_one_write_for_about_a_second(
    monkeypatch, source, tmp_path,
):
    attempts: list = []

    def always_denied(src, dst):
        attempts.append(clock.now)
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(cp.os, "replace", always_denied)
    # Advance only on this writer's backoff. A slow flush cannot use up the retry
    # window, and neither can a sleep in a thread that an earlier test left running.
    clock = ManualClock()
    writer, real_sleep, real_monotonic = threading.get_ident(), time.sleep, time.monotonic
    stop = threading.Event()

    def other_thread():
        while not stop.is_set():
            time.sleep(0.001)

    other = threading.Thread(target=other_thread, daemon=True)
    with monkeypatch.context() as patch:
        patch.setattr(time, "monotonic", lambda: (
            clock.monotonic() if threading.get_ident() == writer else real_monotonic()))
        patch.setattr(time, "sleep", lambda seconds: (
            clock.sleep(seconds) if threading.get_ident() == writer else real_sleep(seconds)))
        other.start()
        try:
            with pytest.raises(PermissionError):
                _write(source, [])
        finally:
            stop.set()
            other.join(HANG_TIMEOUT)
    # It keeps trying until the window ends, a little slower each time.
    gaps = [later - earlier for earlier, later in zip(attempts, attempts[1:])]
    assert attempts[0] == 0.0 and attempts[-1] == clock.now
    assert len(attempts) > 10 and gaps == pytest.approx(sorted(gaps))
    assert cp._REPLACE_RETRY_SECONDS == 1.0
    assert cp._REPLACE_RETRY_SECONDS <= clock.now <= cp._REPLACE_RETRY_SECONDS + 0.1
    assert list(tmp_path.glob("*.tmp")) == []


def test_a_non_oserror_failure_leaves_no_tmp_file(source, tmp_path):
    # An object json cannot serialise raises TypeError mid-write.
    with pytest.raises(TypeError):
        _write(source, [{"text": object()}])
    assert list(tmp_path.glob("*.tmp")) == []


def test_a_successful_write_leaves_no_tmp_file(source, tmp_path):
    _write(source, [{"start": 0.0, "end": 1.0, "text": "a"}])
    assert list(tmp_path.glob("*.tmp")) == []
    assert cp.load_checkpoint(source) is not None


def _failing_writer(monkeypatch, calls: list):
    def fail(*a, **k):
        calls.append(1)
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(t._checkpoint, "write_checkpoint", fail)


def _periodic(task, logs, periodic=True):
    t._write_periodic_checkpoint(
        task, [{"start": 0.0, "end": 1.0, "text": "a"}], 1.0, "en", 0.9,
        logs.append, periodic=periodic,
    )


def test_periodic_writes_stop_after_consecutive_failures(monkeypatch):
    calls: list = []
    _failing_writer(monkeypatch, calls)
    task = TranscriptionTask("audio.wav")
    logs: list[str] = []
    limit = t._CHECKPOINT_MAX_CONSECUTIVE_FAILURES

    for _ in range(limit + 5):
        _periodic(task, logs)

    assert len(calls) == limit
    disabled = [m for m in logs if "disabled for this run" in m]
    assert len(disabled) == 1


def test_cancel_and_final_writes_still_try_after_the_skip(monkeypatch):
    calls: list = []
    _failing_writer(monkeypatch, calls)
    task = TranscriptionTask("audio.wav")
    logs: list[str] = []
    for _ in range(t._CHECKPOINT_MAX_CONSECUTIVE_FAILURES):
        _periodic(task, logs)
    before = len(calls)

    _periodic(task, logs, periodic=False)  # the cancel / final-flush path

    assert len(calls) == before + 1


def test_a_success_resets_the_failure_count(monkeypatch):
    task = TranscriptionTask("audio.wav")
    task.checkpoint_failures = t._CHECKPOINT_MAX_CONSECUTIVE_FAILURES - 1
    monkeypatch.setattr(t._checkpoint, "write_checkpoint", lambda *a, **k: None)
    _periodic(task, [])
    assert task.checkpoint_failures == 0


def test_full_checkpoint_warning(monkeypatch):
    from app.domain.status_line import problem_line

    for code in (28, 39, 112, 13):
        def refuse(*args, **kwargs):
            error = OSError(code if code in (13, 28) else 0, "refusal")
            if code in (39, 112):
                error.winerror = code
            raise error

        monkeypatch.setattr(t._checkpoint, "write_checkpoint", refuse)
        task = TranscriptionTask("audio.wav")
        logs = []
        for _ in range(t._CHECKPOINT_MAX_CONSECUTIVE_FAILURES):
            _periodic(task, logs)
        assert "disabled for this run" in logs[-1]
        line = problem_line("[file=録音.wav] " + logs[-1])
        assert line and "録音.wav" in line
        assert ("The disk is full. Progress cannot be saved." in line) == (code != 13)
