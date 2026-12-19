"""Windows Live waits for microphone consent before monitoring capture."""
from __future__ import annotations

import sys
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import live, recorder
from tests.timing import HANG_TIMEOUT


@pytest.fixture
def mic(tmp_path, monkeypatch):
    def start(factory):
        monkeypatch.setattr(recorder, "mic_available", lambda: True)
        monkeypatch.setattr(recorder, "_WINDOWS", True, raising=False)
        monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(
            query_devices=lambda *a, **kw: dict(index=0, hostapi=0, max_input_channels=1,
                                                default_samplerate=16000),
            query_hostapis=lambda i: dict(name="MME"), RawInputStream=factory))
        session = live.LiveSession(transcribe_chunk=lambda p: "", work_dir=str(tmp_path / "جلسه"))
        session.start()
        return session

    return start


def _deny(**kwargs):
    raise OSError("Unanticipated host error")


@pytest.mark.parametrize("keep", [True, False])
def test_refused_open_retires_empty_reservation(mic, keep):
    session = mic(_deny)
    session._recorder._thread.join(HANG_TIMEOUT)
    session.mark_interrupted()
    session.stop()
    assert session.last_error == "Unanticipated host error"
    session.keep_recording = keep
    assert session.finish_recording() == ""
    assert not Path(session.work_dir).exists()


def test_changed_reservation_survives_cancel_while_opening(mic):
    entered, release = threading.Event(), threading.Event()

    def opening(**kwargs):
        entered.set()
        release.wait(HANG_TIMEOUT)
        _deny()

    session = mic(opening)
    path = Path(session.recording_path)
    try:
        assert entered.wait(HANG_TIMEOUT)
        path.write_bytes(b"partial")
        session.keep_recording = False
        session.startup_cancel.set()
    finally:
        release.set()
        session._recorder._thread.join(HANG_TIMEOUT)
        session.stop()
        session.finish_recording()
    assert path.read_bytes() == b"partial"


def test_changed_reservation_survives_refusal(mic):
    session = mic(_deny)
    session._recorder._thread.join(HANG_TIMEOUT)
    path = Path(session.recording_path)
    path.write_bytes(b"partial")
    session.stop()
    session.finish_recording()
    assert path.read_bytes() == b"partial"


@pytest.mark.parametrize("warning", ["gap", "signal"])
def test_waiting_for_consent_is_not_missing_audio(mic, monkeypatch, warning):
    entered, resume = threading.Event(), threading.Event()
    wall = [100.0]
    monkeypatch.setattr(recorder, "time", SimpleNamespace(time=lambda: wall[0], monotonic=time.monotonic))

    def ask(**kwargs):
        entered.set()
        resume.wait(HANG_TIMEOUT)
        _deny()

    session = mic(ask)
    try:
        assert entered.wait(HANG_TIMEOUT)
        wall[0] += 30
        if warning == "gap":
            assert not session.gap_detected
        else:
            assert session.input_signal_state(now=time.monotonic() + 30) == "ok"
    finally:
        resume.set()
        session.stop()
        session.finish_recording()
    assert not session.gap_detected


def test_first_read_stall_and_partial_take_are_preserved(mic, monkeypatch):
    entered, resume = threading.Event(), threading.Event()
    wall = [100.0]
    monkeypatch.setattr(recorder, "time", SimpleNamespace(time=lambda: wall[0], monotonic=time.monotonic))

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, count):
            if entered.is_set():
                raise OSError("device lost")
            entered.set()
            resume.wait(HANG_TIMEOUT)
            return b"\x00\x00", False

    session = mic(lambda **kwargs: Stream())
    try:
        assert entered.wait(HANG_TIMEOUT)
        wall[0] += 30
        assert session.gap_detected
        assert session.input_signal_state(now=time.monotonic() + 30) == "no_audio"
    finally:
        resume.set()
        session._recorder._thread.join(HANG_TIMEOUT)
        session.stop()
    assert session.last_error == "device lost"
    session.keep_recording = False
    with wave.open(session.finish_recording(), "rb") as take:
        assert take.readframes(1024) == b"\x00\x00"
