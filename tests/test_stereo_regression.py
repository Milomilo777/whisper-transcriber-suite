"""Loopback and selected ranges must retain the voice in a stereo recording."""
from contextlib import nullcontext
import sys
from types import SimpleNamespace
import wave

import pytest

np = pytest.importorskip("numpy")
from core import _checkpoint, media_audio, recorder, speech_collect, transcriber
from tests.core.test_delayed_audio_timeline import needs_ffmpeg


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("inverted", [False, True])
def test_loopback_holds_one_choice(tmp_path, monkeypatch, fallback, inverted):
    take = str(tmp_path / "take.wav")
    mic = recorder.Recorder(take, mode="loopback")
    side = np.tile([8000, -8000], 512)
    centre = np.tile([20, 20, -20, -20], 256)
    blocks = [(side, -side + side // 100), (side, -side - side // 100)] if inverted else [
        (centre + side, centre - side), (side, -side)]
    click = np.zeros_like(side)
    click[0] = 32000
    blocks.insert(0, (click, click))
    expected = np.concatenate([left if inverted else (left + right) // 2 for left, right in blocks])

    def read(count, **kwargs):
        data = np.column_stack(blocks.pop(0)).astype("<i2")
        if not blocks:
            mic._stop_event.set()
        return data.tobytes()

    stream = SimpleNamespace(get_read_available=lambda: 1024, read=read,
                             stop_stream=lambda: None, close=lambda: None)
    driver = SimpleNamespace(get_default_wasapi_loopback=lambda: dict(
        index=3, maxInputChannels=2, defaultSampleRate=16000), open=lambda **kwargs: stream)
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", SimpleNamespace(
        PyAudio=lambda: nullcontext(driver), paInt16=8))
    if fallback:
        monkeypatch.setitem(sys.modules, "numpy", None)
    mic._loopback_loop()
    assert mic.last_error is None and not blocks
    np.testing.assert_array_equal(_read(take), expected)


def _read(path):
    with wave.open(path) as wav:
        assert wav.getnchannels() == 1
        return np.frombuffer(wav.readframes(wav.getnframes()), "<i2")


@pytest.fixture(params=[True, False])
def recording(tmp_path, monkeypatch, request):
    inverted = request.param
    source = str(tmp_path / "گفت‌وگو.wav")
    monkeypatch.setattr(_checkpoint, "scratch_dir", lambda: tmp_path)
    voice = np.tile([80, -80], 8000 * 48).astype("<i2")
    pair = np.column_stack([voice, -voice if inverted else voice])
    if inverted:
        pair[0] = 32767
    with wave.open(source, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    original = speech_collect._sound
    frames = []

    def count(*args, **kwargs):
        for block in original(*args, **kwargs):
            if not isinstance(block, int):
                frames.append(block.samples)
            yield block

    monkeypatch.setattr(speech_collect, "_sound", count)
    yield source, voice, inverted, frames
    media_audio.drop_decoded_copies()


def test_single_click_does_not_veto_rescue(recording):
    source, voice, inverted, frames = recording
    assert speech_collect.use_first_channel(source, lambda: None) == inverted
    assert sum(frames) == len(voice)
    speech_collect.forget()
    frames.clear()
    np.testing.assert_array_equal(speech_collect.decode_audio(source)[1:], voice[1:] / 32768)
    assert sum(frames) == len(voice)


def test_quiet_centre_survives_loud_sides(tmp_path):
    source = str(tmp_path / "wide.wav")
    side = np.tile([8000, -8000], 8000)
    centre = np.tile([20, 20, -20, -20], 4000)
    with wave.open(source, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(np.column_stack([centre + side, centre - side]).astype("<i2").tobytes())
    np.testing.assert_array_equal(speech_collect.decode_audio(source), centre / 32768)
