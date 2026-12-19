"""A second Add during the first Add's audio-track probe must not be dropped.

``_probe_without_blocking_tk`` waits for the probe thread in a nested Tk loop, so a click on Add (or a
queued Transcribe) that arrives while a probe is pending runs a second, nested probe. It used to answer
``None`` (the "abort this Add" signal) whenever another probe was pending, so the second file silently
never reached the queue. These tests stand in a few lines of fake Tk for the event loop, so no window
opens.
"""
from __future__ import annotations

import time
from threading import Event
from typing import Any, Callable

import pytest

from app.dialogs import media_audio
from core.media_audio import AudioTrack
from tests.timing import HANG_TIMEOUT


class _FakeLoop:
    """The Tk event loop: ``after`` callbacks are shared by every nested ``wait_window``."""

    def __init__(self) -> None:
        self.jobs: list[Callable[[], None]] = []
        self.windows: list[_FakeToplevel] = []

    def pump_until_destroyed(self, window: "_FakeToplevel") -> None:
        deadline = time.monotonic() + HANG_TIMEOUT
        while not window.destroyed:
            assert time.monotonic() < deadline, "the nested loop never finished"
            if self.jobs:
                self.jobs.pop(0)()
            else:
                time.sleep(0.001)


class _FakeMaster:
    def __init__(self) -> None:
        self.loop = _FakeLoop()

    def wait_window(self, window: "_FakeToplevel") -> None:
        self.loop.pump_until_destroyed(window)


class _FakeToplevel:
    def __init__(self, master: _FakeMaster) -> None:
        self.destroyed = False
        self._loop = master.loop
        self._loop.windows.append(self)

    def withdraw(self) -> None:
        pass

    def after(self, _ms: int, callback: Callable[[], None]) -> None:
        self._loop.jobs.append(callback)

    def destroy(self) -> None:
        self.destroyed = True


def _track(ordinal: int) -> AudioTrack:
    return AudioTrack(ordinal=ordinal, language="eng", title="", channels=2, default=ordinal == 0)


@pytest.fixture
def fake_tk(monkeypatch: pytest.MonkeyPatch) -> _FakeMaster:
    monkeypatch.setattr(media_audio.tk, "Toplevel", _FakeToplevel)
    return _FakeMaster()


def test_nested_probe_gets_its_own_tracks_while_another_probe_is_pending(
    monkeypatch: pytest.MonkeyPatch, fake_tk: _FakeMaster,
) -> None:
    release_first = Event()
    answers: dict[str, Any] = {}

    def probe(source: str) -> list[AudioTrack]:
        if source == "first.mp4":
            release_first.wait(HANG_TIMEOUT)
            return [_track(0), _track(1)]
        return [_track(0), _track(1), _track(2)]

    def second_add() -> None:
        # Runs inside the first probe's nested loop, like a click on Add.
        answers["second"] = media_audio._probe_without_blocking_tk(fake_tk, "second.mp4")  # type: ignore[arg-type]
        release_first.set()

    monkeypatch.setattr(media_audio, "probe_audio_tracks", probe)
    fake_tk.loop.jobs.append(second_add)

    answers["first"] = media_audio._probe_without_blocking_tk(fake_tk, "first.mp4")  # type: ignore[arg-type]

    assert answers["second"] is not None, "the nested Add was aborted"
    assert [t.ordinal for t in answers["second"]] == [0, 1, 2]
    assert [t.ordinal for t in answers["first"]] == [0, 1]
    assert all(window.destroyed for window in fake_tk.loop.windows), "a probe left its hidden window behind"


def test_a_later_add_is_probed_after_the_pending_ones_finish(
    monkeypatch: pytest.MonkeyPatch, fake_tk: _FakeMaster,
) -> None:
    monkeypatch.setattr(media_audio, "probe_audio_tracks", lambda _source: [_track(0)])

    first = media_audio._probe_without_blocking_tk(fake_tk, "a.mp4")  # type: ignore[arg-type]
    second = media_audio._probe_without_blocking_tk(fake_tk, "b.mp4")  # type: ignore[arg-type]

    assert first is not None and second is not None
