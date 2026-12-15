"""A transient window error says nothing about the next file's timing support."""

import numpy as np

from core.backends import nvidia_asr as na


def test_nvidia_timed_output_recovers_after_one_allocation_failure(monkeypatch):
    monkeypatch.setattr(na, "_decode_window", lambda *args: np.ones(na.TARGET_SR, dtype=np.float32))
    backend = na.NvidiaAsrBackend(config={})
    backend._ready = True
    backend._device = "cpu"

    def recognize(inputs, **kwargs):
        if not kwargs.get("return_timestamps"):
            return {"text": "hello"}
        if name == "second.wav":
            raise MemoryError("temporary allocation failure")
        return {"text": "hello", "chunks": [{"text": "hello", "timestamp": (0.0, 0.5)}]}

    backend._pipe = recognize
    result = []
    for name in ("first.wav", "second.wav", "third.wav"):
        segments, _ = backend.transcribe_to_segments(name, want_words=True, duration=1.0)
        assert segments[0]["text"] == "hello"
        result.append(bool(segments[0].get("words")))
    assert result == [True, False, True]
