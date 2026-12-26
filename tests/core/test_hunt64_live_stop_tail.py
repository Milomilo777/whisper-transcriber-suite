"""A completed WAV block belongs to the final utterance even as Stop begins."""
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock
import wave

import pytest

from core import live, recorder
from tests.timing import HANG_TIMEOUT


@pytest.mark.parametrize(("mode", "rate", "blocks", "queued"), [
    ("mic", 16000, 7, 0), ("loopback", 48000, 19, 0), ("loopback", 48000, 19, 1),
])
def test_stop_includes_final_block_already_in_wav(tmp_path, monkeypatch, mode, rate, blocks, queued):
    block = b"\x00\x20" * 1024
    stream = MagicMock(samplerate=rate)
    stream.__enter__.return_value = stream
    if mode == "mic":
        stream.read.return_value = (block, False)
        driver = SimpleNamespace(
            query_devices=lambda *a, **kw: dict(index=0, hostapi=0, max_input_channels=1),
            query_hostapis=lambda index: dict(name="MME"),
            RawInputStream=lambda **kw: stream,
        )
        monkeypatch.setitem(sys.modules, "sounddevice", driver)
    else:
        # Exactly 19 packets exist. Stop can now inspect the native queue
        # while the sink is forwarding either the last or penultimate one.
        stream.get_read_available.side_effect = lambda: 1024 if stream.read.call_count < blocks else 0
        stream.read.return_value = block
        driver = MagicMock()
        driver.__enter__.return_value = driver
        driver.get_default_wasapi_loopback.return_value = dict(
            index=0, defaultSampleRate=rate, maxInputChannels=1,
        )
        driver.open.return_value = stream
        monkeypatch.setitem(sys.modules, "pyaudiowpatch", SimpleNamespace(
            PyAudio=lambda: driver, paInt16=8,
        ))
        monkeypatch.setattr(recorder, "loopback_available", lambda: True)

    written = threading.Event()
    forward = recorder.Recorder._emit_frames

    def pause_after_write(rec, pcm, actual_rate):
        if stream.read.call_count == blocks - queued:
            written.set()
            rec._stop_event.wait(HANG_TIMEOUT)
        forward(rec, pcm, actual_rate)

    monkeypatch.setattr(recorder.Recorder, "_emit_frames", pause_after_write)
    decoded = []

    def decode(path):
        with wave.open(path, "rb") as chunk:
            decoded.append(chunk.getnframes() / chunk.getframerate())
        return "short reply"

    session = live.LiveSession(decode, str(tmp_path / "session"), mode=mode)
    session.start()
    try:
        assert written.wait(HANG_TIMEOUT)
    finally:
        session.stop()
    assert stream.read.call_count == blocks
    with wave.open(session.recording_path, "rb") as wav:
        assert wav.getnframes() == blocks * 1024
        assert wav.getframerate() == rate
    assert (blocks - 1) * 1024 / rate < 0.4 <= blocks * 1024 / rate
    session.finish_recording()
    assert decoded and decoded[0] >= 0.4, (
        f"No complete tail was decoded. WAV still exists: {Path(session.recording_path).exists()}"
    )
