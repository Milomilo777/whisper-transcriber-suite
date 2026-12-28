"""The mic loop must surface PortAudio input overflow, not swallow it.

``sounddevice.RawInputStream.read`` returns ``(data, overflowed)``:
``overflowed`` True means PortAudio dropped samples between reads — the
consumer loop fell behind (a slow disk write or a slow live sink is
enough). The dropped samples are gone for good, and everything recorded
after them sits EARLIER on the file's timeline than it happened, so the
WAV, the live tap and every timestamp built from them are wrong. The
loss must at least be reported instead of passing silently.
"""
from __future__ import annotations

import logging
import sys
import types

from core import recorder as rec


def test_mic_loop_reports_input_overflow(tmp_path, monkeypatch, caplog):
    out = tmp_path / "out.wav"
    r = rec.Recorder(output_path=str(out), mode="mic")
    monkeypatch.setattr(rec, "mic_available", lambda: True)
    block = b"\x01\x02" * 512

    calls = {"n": 0}

    class _FakeStream:
        samplerate = 16_000

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            calls["n"] += 1
            if calls["n"] >= 3:
                r._stop_event.set()  # end the loop after a few blocks
            # The first read reports dropped samples; the rest are clean.
            return (block, calls["n"] == 1)

    fake_sd = types.ModuleType("sounddevice")
    fake_sd.RawInputStream = lambda **kw: _FakeStream()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    with caplog.at_level(logging.WARNING, logger="core.recorder"):
        r._mic_loop()

    assert calls["n"] >= 3, "the loop must keep reading past an overflow"
    assert r._overflow_blocks == 1, (
        "a reported overflow must be counted, not dropped on the floor"
    )
    warnings = [rec.message.lower() for rec in caplog.records
                if rec.levelno >= logging.WARNING]
    assert any("overflow" in message for message in warnings), (
        "dropped audio must be logged so the shortened timeline is traceable"
    )
    with rec.wave.open(str(out), "rb") as wf:
        assert wf.getnframes() == 3 * 512

def test_direct_clock_shortfall(tmp_path, monkeypatch):
    from contextlib import nullcontext

    for count, step, loss in [(17, .108, True), (60, .108, True), (2000, .0642, False)]:
        take = rec.Recorder(str(tmp_path / f"{count}-{step}.wav"), mode="mic")
        times = iter(3 + i * step for i in range(count))
        now = [0.]
        def read(n):
            if step == .108 and now[0] > 8:
                assert take.gap_detected
            now[0] = next(times)
            if now[0] >= 3 + (count - 1) * step:
                take._stop_event.set()
            return bytes(n * 2), False
        stream = types.SimpleNamespace(read=read, samplerate=16000)
        monkeypatch.setitem(sys.modules, "sounddevice", types.SimpleNamespace(
            RawInputStream=lambda **kw: nullcontext(stream)))
        monkeypatch.setattr(rec, "monotonic", lambda: now[0])
        take._mic_loop()
        assert not take.last_error
        assert take.gap_detected == loss


def test_clock_allows_catchup_and_drift():
    clock = rec._DirectClock(16000)
    for i in range(4000):
        now = i * .0642
        assert not clock.heard(1024, max(now, 10.) if 9 < now < 10 else now)
    assert not clock.missing_at_stop()

def test_buffered_catchup():
    clock = rec._DirectClock(16000)
    for i in range(1, 64):
        now = i * .064 if i == 1 else max(i * .064, 1.814)
        assert not clock.heard(1024, now)
        assert not clock.missing_at_stop()


def test_paced_drain():
    clock = rec._DirectClock(16000)
    for i in range(80):
        now = .064 if not i else max((i + 1) * .064, 1.814 + (i - 1) * .04)
        assert not clock.heard(1024, now)
        assert not clock.missing_at_stop()


def test_short_catchup_at_stop():
    clock = rec._DirectClock(16000)
    for now in (0., 1., 1.058, 1.116, 1.174):
        assert not clock.heard(1024, now)
    assert not clock.missing_at_stop()
