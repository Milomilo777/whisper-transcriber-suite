"""The microphone recording on Linux when no more sound comes: PortAudio's ALSA read() then never returns,
not even after abort(). The streams here behave as real ones did with a PipeWire that was killed or frozen."""
from __future__ import annotations

import sys
import threading
import time
import types
import wave

import pytest

from core import recorder as rec

BLOCK = b"\x05\x00" * 1024


class _PortAudioError(Exception):
    pass


class _Stream:
    """Gives *blocks*, then what *then* says: "stuck", "dead" or "late"."""

    samplerate = 16000

    def __init__(self, blocks: int, then: str = "stuck", block: bytes = BLOCK) -> None:
        self.left, self.then, self.block = blocks, then, block
        self.closed = False
        self.looks = self.reads = self.closes = 0
        self.never = threading.Event()

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def close(self, ignore_errors: bool = True) -> None:
        self.closes += 1
        self.closed = True

    def abort(self) -> None:
        """It returns, and the read goes on waiting."""

    @property
    def read_available(self) -> int:
        self.looks += 1
        if self.left:
            return 1024
        if self.then == "dead":
            raise _PortAudioError("Unanticipated host error", -9999, (-9979, 0, ""))
        if self.then == "overflow":
            self.then, self.left = "stuck", 1
            raise _PortAudioError("Input overflowed", -9981)
        if self.then == "late" and self.looks > 10:
            self.then, self.left = "stuck", 1
        return 0

    def read(self, frames: int):
        assert frames == 1024
        self.reads += 1
        if not self.left:
            self.never.wait()
        self.left -= 1
        return self.block, False


def _recorder(monkeypatch, tmp_path, stream: _Stream, platform: str = "linux") -> rec.Recorder:
    sound = types.ModuleType("sounddevice")
    info = {"name": "default", "index": 0, "hostapi": 0, "max_input_channels": 1, "default_samplerate": 16000.0}
    sound.query_devices = lambda device=None, kind=None: info if kind else [info]  # type: ignore[attr-defined]
    sound.query_hostapis = lambda _index: {"name": "ALSA"}  # type: ignore[attr-defined]
    sound.RawInputStream = lambda **_options: stream  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", sound)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(rec, "_LOOKS", 30)
    return rec.Recorder(mode="mic", output_path=str(tmp_path / "take.wav"))


def _wait(recorder: rec.Recorder) -> None:
    assert recorder._thread is not None
    recorder._thread.join(20)
    assert not recorder.is_running()


def _frames(recorder: rec.Recorder) -> int:
    with wave.open(recorder.stop(), "rb") as take:
        return take.getnframes()


@pytest.mark.parametrize("then", ["stuck", "dead"])
def test_a_dead_sound_server_ends_the_recording_and_keeps_it(monkeypatch, tmp_path, then) -> None:
    stream = _Stream(3, then)
    recorder = _recorder(monkeypatch, tmp_path, stream)
    recorder.start()
    _wait(recorder)
    assert recorder.last_error == "The audio device stopped sending sound."
    assert _frames(recorder) == 3 * 1024
    assert stream.reads == 3 and stream.closes == 1


def test_a_late_first_block_and_a_silent_microphone_are_no_failure(monkeypatch, tmp_path) -> None:
    for number, stream in enumerate((_Stream(0, "late"), _Stream(100, block=bytes(2048)), _Stream(1, "overflow"))):
        recorder = _recorder(monkeypatch, tmp_path, stream)
        monkeypatch.setattr(rec, "_LOOKS", 10_000)
        heard: list[bytes] = []
        recorder.on_frames = lambda block, _rate, heard=heard: heard.append(block)
        recorder.start()
        wanted = (1, 100, 2)[number]
        until = time.monotonic() + 20
        while len(heard) < wanted and time.monotonic() < until:
            time.sleep(0.01)
        assert recorder.is_running() and recorder.last_error is None
        assert _frames(recorder) == wanted * 1024
        assert recorder.last_error is None and stream.closes == 1


def test_stop_does_not_wait_for_a_block(monkeypatch, tmp_path) -> None:
    recorder = _recorder(monkeypatch, tmp_path, _Stream(2))
    monkeypatch.setattr(rec, "_LOOKS", 10_000)
    monkeypatch.setattr(recorder, "_abort_stream", lambda: pytest.fail("the stream was aborted"))
    recorder.start()
    time.sleep(0.2)
    recorder.stop(timeout=10)
    assert not recorder.is_running() and recorder.last_error is None


class _Pieces(_Stream):
    """Sound that comes in pieces; each may be read once and no more than is there."""

    def __init__(self, sizes: list[int], sound: bytes) -> None:
        super().__init__(0)
        self.sizes, self.sound = sizes, sound

    @property
    def read_available(self) -> int:
        self.looks += 1
        return self.sizes[0] if self.sizes and self.looks % 2 else 0

    def read(self, frames: int):
        assert 0 < frames <= self.sizes[0]
        self.sizes[0] -= frames
        if not self.sizes[0]:
            self.sizes.pop(0)
        piece, self.sound = self.sound[:frames * 2], self.sound[frames * 2:]
        return piece, frames == 7


def test_pieces_become_whole_blocks_and_none_is_lost(monkeypatch, tmp_path) -> None:
    sizes = [341, 2048, 7, 1, 700, 1024, 90]
    sound = bytes(n * 31 % 251 for n in range(sum(sizes) * 2))
    recorder = _recorder(monkeypatch, tmp_path, _Pieces(list(sizes), sound))
    monkeypatch.setattr(rec, "_LOOKS", 10_000)
    heard: list[bytes] = []
    recorder.on_frames = lambda block, _rate: heard.append(block)
    recorder.start()
    until = time.monotonic() + 20
    while len(heard) < len(sound) // 2048 and time.monotonic() < until:
        time.sleep(0.01)
    time.sleep(0.2)
    with wave.open(recorder.stop(), "rb") as take:
        assert take.readframes(take.getnframes()) == sound == b"".join(heard)
    assert [len(block) for block in heard[:-1]] == [2048] * (len(sound) // 2048)
    assert recorder._overflow_blocks == 1 and recorder.last_error is None


def test_a_negative_answer_is_a_failure(monkeypatch, tmp_path) -> None:
    recorder = _recorder(monkeypatch, tmp_path, _Stream(0))
    monkeypatch.setattr(_Stream, "read_available", -9999)
    monkeypatch.setattr(rec, "_LOOKS", 1_000_000)
    recorder.start()
    _wait(recorder)
    assert recorder.last_error == "The audio device stopped sending sound."


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_other_systems_read_as_before(monkeypatch, tmp_path, platform) -> None:
    stream = _Stream(3)
    recorder = _recorder(monkeypatch, tmp_path, stream, platform)
    recorder.start()
    until = time.monotonic() + 20
    while stream.reads < 4 and time.monotonic() < until:
        time.sleep(0.01)
    assert stream.reads == 4 and stream.looks == 0
    stream.left = 1000
    stream.never.set()
    recorder.stop(timeout=10)


def test_ten_seconds_without_a_block_are_waited(monkeypatch) -> None:
    assert rec._LOOKS * rec._LOOK_WAIT_S >= 10


def test_after_the_failure_the_next_recording_and_a_new_search_for_devices_work(monkeypatch, tmp_path) -> None:
    dead = _recorder(monkeypatch, tmp_path, _Stream(3, "dead"))
    dead.start()
    _wait(dead)
    dead.stop()
    calls: list[str] = []
    again = _recorder(monkeypatch, tmp_path, _Stream(5))
    sound = sys.modules["sounddevice"]
    monkeypatch.setattr(sound, "_terminate", lambda: calls.append("term"), raising=False)
    monkeypatch.setattr(sound, "_initialize", lambda: calls.append("init"), raising=False)
    monkeypatch.setattr(rec, "_LOOKS", 10_000)
    again.output_path = str(tmp_path / "again.wav")
    heard: list[bytes] = []
    again.on_frames = lambda block, _rate: heard.append(block)
    again.start()
    until = time.monotonic() + 20
    while len(heard) < 5 and time.monotonic() < until:
        time.sleep(0.01)
    assert _frames(again) == 5 * 1024 and again.last_error is None
    assert calls == []  # the open PortAudio still serves
    assert rec.rescan_mic_devices() and calls == ["term", "init"]  # the dead stream does not hold it back


@pytest.mark.parametrize("frames", [173, 1024, 1297])
def test_disconnect_preserves_every_piece(monkeypatch, tmp_path, frames):
    class Unplugged(_Pieces):
        @property
        def read_available(self):
            if not self.sizes:
                raise OSError("disconnected")
            return super().read_available

    pcm = bytes(i % 251 for i in range(frames * 2))
    recorder = _recorder(monkeypatch, tmp_path, Unplugged([frames], pcm))
    heard = bytearray()
    recorder.on_frames = lambda block, rate: heard.extend(block)
    recorder._mic_loop()
    with wave.open(recorder.stop()) as saved:
        assert saved.readframes(frames + 1) == pcm == heard
    assert recorder.last_error == rec._NO_MORE_SOUND
