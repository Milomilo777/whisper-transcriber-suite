"""Separate buffered input from arrivals during a delayed query."""


import pytest

from core import recorder as rec


@pytest.mark.parametrize("delay,queued,late", [(0, 2305, 0), (.36, 0, 5120), (.2, 5120, 3200), (.08, 5120, 1280)])
def test_direct_snapshot(monkeypatch, delay, queued, late):
    take = rec.Recorder("unused")
    take._stopped_at = 100.
    monkeypatch.setattr(rec.time, "time", lambda: 100. + delay)
    take._mic_guard.acquire()
    stream = type("Input", (), dict(read_available=queued + late, samplerate=16000))
    take._freeze_input(stream)
    assert take._mic_tail == queued
    assert take.gap_detected == (delay > .125)


def test_read_across_stop(monkeypatch):
    take = rec.Recorder("unused")
    monkeypatch.setattr(rec.time, "time", lambda: 100.02)

    class Input:
        samplerate = 16000
        read_available = 120

        def read(self, n):
            take._stopped_at = 100.
            take._stop_event.set()
            return bytes(n * 2), False

    assert take._next_block(Input()) == (bytes(824 * 2), False)
    assert not take.gap_detected


@pytest.mark.parametrize("delay,warns", [(.0005, False), (.031, False), (.068, False), (.3, True)])
def test_an_ordinary_stop_does_not_warn_about_missing_sound(monkeypatch, delay, warns):
    """A Stop nearly always meets a read of 64 ms in flight; the delays are from a real microphone."""
    take = rec.Recorder("unused")
    monkeypatch.setattr(rec.time, "time", lambda: 100. + delay)

    class Input:
        samplerate = 16000
        read_available = 0

        def read(self, n):
            take._stopped_at = 100.
            take._stop_event.set()
            return bytes(n * 2), False

    take._next_block(Input())
    assert take.gap_detected == warns


@pytest.mark.parametrize("delay", [-1., .02])
def test_unavailable_count(monkeypatch, delay):
    take = rec.Recorder("unused")
    monkeypatch.setattr(rec.time, "time", lambda: 100. + delay)

    class Input:
        samplerate = 16000

        def read(self, n):
            take._stopped_at = 100.
            take._stop_event.set()
            return bytes(n * 2), False

    data = take._next_block(Input())
    assert data == (None if delay < 0 else (bytes(704 * 2), False))
    assert take.gap_detected


def test_adjusted_wall_clock(monkeypatch):
    take = rec.Recorder("unused")
    monkeypatch.setattr(rec.time, "time", lambda: 100.)
    monkeypatch.setattr(rec, "monotonic", lambda: 50.)
    take.request_stop()
    monkeypatch.setattr(rec, "monotonic", lambda: 50.36)
    take._mic_guard.acquire()
    take._freeze_input(type("Input", (), dict(read_available=5120, samplerate=16000)))
    assert take._mic_tail == 0 and take.gap_detected
