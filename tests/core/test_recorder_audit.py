import pytest
import core.recorder as r
import time

def test_device_default_rate_handles_missing_device_index():
    class MockSD:
        def query_devices(self, idx=None, kind=None):
            return {"default_samplerate": "48000"}
    assert r._device_default_rate(MockSD(), None) == 48000

def test_device_default_rate_handles_specific_device_index():
    class MockSD:
        def query_devices(self, idx=None, kind=None):
            if idx == 2:
                return {"default_samplerate": "44100"}
            raise ValueError("Wrong index")
    assert r._device_default_rate(MockSD(), 2) == 44100

def test_device_default_rate_returns_zero_on_error():
    class MockSD:
        def query_devices(self, idx=None, kind=None):
            raise Exception("No devices found")
    assert r._device_default_rate(MockSD(), None) == 0

def test_downmix_to_mono_int16_leaves_mono_untouched():
    data = b"\x01\x00\x02\x00"
    assert r._downmix_to_mono_int16(data, 1) == data

def test_downmix_to_mono_int16_downmixes_stereo():
    data = b"\x10\x00\x30\x00"
    assert r._downmix_to_mono_int16(data, 2) == b"\x20\x00"

def _surround(channels, active, level):
    """One second with a 440 Hz tone of RMS ``level`` in the ``active`` channels."""
    import array
    import math

    peak = level * math.sqrt(2) * 32768
    samples = array.array("h")
    for i in range(16000):
        value = round(peak * math.sin(2 * math.pi * 440 * i / 16000))
        samples.extend(value if c in active else 0 for c in range(channels))
    return samples.tobytes()


@pytest.mark.parametrize("numpy", [True, False])
@pytest.mark.parametrize("channels", [6, 8])
def test_speech_in_one_surround_channel_is_not_silence(monkeypatch, channels, numpy):
    from core.live import Segmenter, SegmenterConfig, block_rms

    if not numpy:
        monkeypatch.setitem(__import__("sys").modules, "numpy", None)
    config = SegmenterConfig()
    for channel in range(channels):
        mono = r._downmix_to_mono_int16(_surround(channels, {channel}, .08), channels)
        assert block_rms(mono) > 2 * config.silence_rms, channel
        segmenter = Segmenter(config)
        segmenter.feed(mono)
        assert segmenter.flush(), channel


@pytest.mark.parametrize("numpy", [True, False])
def test_loud_surround_does_not_clip_or_wrap(monkeypatch, numpy):
    import array

    if not numpy:
        monkeypatch.setitem(__import__("sys").modules, "numpy", None)
    ramp = range(-32768, 32768, 64)
    data = array.array("h", [value for value in ramp for _ in range(8)]).tobytes()
    mono = array.array("h")
    mono.frombytes(r._downmix_to_mono_int16(data, 8))
    # Louder in means louder out, up to the end: no flat top and no sign change.
    assert all(a <= b for a, b in zip(mono, mono[1:]))
    assert mono[0] > -32768 and mono[-1] < 32767
    assert len(set(mono)) > len(mono) * 3 // 4


def test_downmix_with_and_without_numpy_agree(monkeypatch):
    pytest.importorskip("numpy")
    import array
    import random

    rng = random.Random(4)
    data = array.array("h", [rng.randint(-32768, 32767) for _ in range(8 * 500)]).tobytes()
    fast = array.array("h", r._downmix_to_mono_int16(data, 8))
    monkeypatch.setitem(__import__("sys").modules, "numpy", None)
    slow = array.array("h", r._downmix_to_mono_int16(data, 8))
    assert max(abs(a - b) for a, b in zip(fast, slow)) <= 1


def test_downmix_to_mono_int16_fallback_without_numpy(monkeypatch):
    # Average both channels, truncating negative fractions toward zero.
    import sys
    monkeypatch.setitem(sys.modules, "numpy", None)
    data = b"\x10\x00\x30\x00\x50\x00\x70\x00\xfd\xff\x00\x00"
    assert r._downmix_to_mono_int16(data, 2) == b"\x20\x00\x60\x00\xff\xff"

def test_list_mic_devices_returns_empty_when_unavailable(monkeypatch):
    monkeypatch.setattr(r, "mic_available", lambda: False)
    assert r.list_mic_devices() == []

def test_recorder_duration_seconds():
    rec = r.Recorder("out.wav")
    rec._started_at = time.time() - 2.0
    rec._stopped_at = time.time()
    assert rec.duration_seconds() == pytest.approx(2.0, abs=0.1)

def test_recorder_is_running_initially_false():
    rec = r.Recorder("out.wav")
    assert rec.is_running() is False
