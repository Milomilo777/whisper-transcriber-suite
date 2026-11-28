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
