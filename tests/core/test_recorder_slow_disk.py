"""The microphone recording on Linux while the disk or the computer is slow: the sound server keeps
128 ms and then throws sound away without a word. Measured with PipeWire; the streams here do the same."""
from __future__ import annotations

import array
import random
import time
import wave

import pytest

from core import recorder as rec
from tests.core.test_recorder_dead_server import _recorder, _Stream
from tests.timing import HANG_TIMEOUT

RATE = 16000
KEPT = 2048


class _Server(_Stream):
    """Sound that comes in real time, each sample telling its place; only the last KEPT frames wait."""

    def __init__(self, drop: tuple[int, int] = (0, 0)) -> None:
        super().__init__(0)
        self.began = time.monotonic()
        self.at = 0  # the next frame to hand out
        self.drop = drop  # sound that never comes: from, to

    def come(self) -> int:
        return int((time.monotonic() - self.began) * RATE)

    @property
    def read_available(self) -> int:
        come = self.come()
        if self.drop[0] <= come < self.drop[1]:
            come = self.drop[0]
        elif self.at < self.drop[1] <= come:
            self.at = self.drop[1]
        self.at = max(self.at, come - KEPT)
        return come - self.at

    def read(self, frames: int):
        piece = array.array("h", (place % 30000 for place in range(self.at, self.at + frames)))
        self.at += frames
        return piece.tobytes(), False


def _slow(monkeypatch, every: int, seconds: float) -> None:
    write, count = rec._CaptureWave.writeframes, [0]

    def slow(self, block: bytes) -> None:
        write(self, block)
        count[0] += 1
        if count[0] % every == 0:
            time.sleep(seconds)

    monkeypatch.setattr(rec._CaptureWave, "writeframes", slow)


def _places(path: str) -> list[int]:
    with wave.open(path, "rb") as take:
        return list(array.array("h", take.readframes(take.getnframes())))


def test_no_sound_is_lost_while_the_disk_is_slow(monkeypatch, tmp_path) -> None:
    server = _Server()
    recorder = _recorder(monkeypatch, tmp_path, server)
    _slow(monkeypatch, 5, 0.6)  # a second of sound is forced to the disk now and then
    recorder.start()
    time.sleep(3)
    stopped_at = server.come()
    places = _places(recorder.stop(timeout=HANG_TIMEOUT))
    assert places == [place % 30000 for place in range(places[0], places[0] + len(places))]
    assert places[0] < KEPT
    # Stop keeps the sound of before, all of it, and nothing of what came while the disk went on.
    assert abs(places[0] + len(places) - stopped_at) < 0.3 * RATE
    assert not recorder.gap_detected and recorder.last_error is None


def test_sound_the_server_threw_away_is_noticed(monkeypatch, tmp_path, caplog) -> None:
    recorder = _recorder(monkeypatch, tmp_path, _Server(drop=(2 * RATE, 2 * RATE + RATE // 4)))
    recorder.start()
    until = time.monotonic() + 15
    while not recorder.gap_detected and time.monotonic() < until:
        time.sleep(0.05)
    assert recorder._overflow_blocks == 1
    recorder.stop()
    said = [record.args[0] for record in caplog.records if "dropped %.2f s" in str(record.msg)]
    assert len(said) == 1 and said[0] == pytest.approx(0.25, abs=0.03)  # type: ignore[index]


def _hear(clock: rec._SoundClock, seconds: float, *, step: int = 683, drift: float = 0.0,
          lost: dict[float, int] | None = None, late: float = 0.0, seed: int = 1) -> list[tuple[float, float]]:
    """Sound in pieces of *step*, looked for every 20 ms and up to *late* later."""
    chance = random.Random(seed)
    now, heard, found = 100.0, 0, []
    missing = sorted((lost or {}).items())
    gone = 0
    while now < 100 + seconds:
        while missing and now - 100 >= missing[0][0]:
            gone += missing.pop(0)[1]
        come = int((now - 100) * RATE * (1 + drift)) // step * step - gone
        if come > heard:
            if said := clock.heard(come - heard, now):
                found.append((now - 100, said))
            heard = come
        now += 0.02 + chance.random() * late
    return found


@pytest.mark.parametrize("drift", [0.0, 0.0005, -0.0005])
@pytest.mark.parametrize("step", [341, 683, 1600])
def test_a_steady_or_a_late_microphone_loses_nothing(drift, step) -> None:
    for seed in range(5):
        assert _hear(rec._SoundClock(RATE), 300, step=step, drift=drift, late=0.05, seed=seed) == []


@pytest.mark.parametrize("frames", [683, 1024, 13648])
def test_missing_sound_is_told_once_with_its_length(frames) -> None:
    found = _hear(rec._SoundClock(RATE), 60, lost={20.0: frames, 40.0: frames})
    assert [round(at) // 20 for at, _ in found] == [1, 2] and all(at % 20 < 5 for at, _ in found)
    assert [said for _, said in found] == pytest.approx([frames / RATE] * 2, abs=0.012)


def test_a_computer_that_stood_still_lost_nothing_if_the_sound_still_came() -> None:
    clock = rec._SoundClock(RATE)
    now, heard = 0.0, 0
    for look in range(2000):
        now += 3.0 if look % 400 == 399 else 0.02
        come = int(now * RATE) // 683 * 683
        if come > heard:
            assert clock.heard(come - heard, now) == 0.0
            heard = come
