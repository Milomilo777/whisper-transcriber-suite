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
    # The live recorder switches after two 10 ms windows and fades over 5 ms.
    expected = np.concatenate([(left + right) // 2 for left, right in blocks])
    start = 1024 + 160 if inverted else 2048 + 160
    target = np.concatenate([left for left, _ in blocks])
    weight = np.minimum(80, np.arange(1, len(target) - start + 1))
    expected[start:] += (target[start:] - expected[start:]) * weight // 80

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


@needs_ffmpeg
def test_one_second_range(tmp_path, recording):
    source, voice, inverted, frames = recording
    cut = transcriber._slice_audio_from(source, 20, tmp_path, 21)
    np.testing.assert_array_equal(_read(cut), voice[320000:336000])
    assert sum(frames) <= 32000
    assert speech_collect.known_channel(source) is None
    key = speech_collect._channel_key(source, span=(20, 21))
    assert speech_collect.known_channel(source, key) == inverted
    frames.clear()
    repeat = transcriber._slice_audio_from(source, 20, tmp_path, 21)
    np.testing.assert_array_equal(_read(repeat), _read(cut))
    assert not frames
    frames.clear()
    next_cut = transcriber._slice_audio_from(source, 21, tmp_path, 22)
    np.testing.assert_array_equal(_read(next_cut), voice[336000:352000])
    assert 0 < sum(frames) <= 32000


@needs_ffmpeg
def test_silence_cannot_choose_for_later_speech(tmp_path):
    source = str(tmp_path / "delayed.wav")
    pair = np.zeros((32000, 2), dtype="<i2")
    pair[16000:] = [500, -500]
    with wave.open(source, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    assert not _read(transcriber._slice_audio_from(source, 0, tmp_path, 1)).any()
    assert speech_collect.known_channel(source) is None
    voice = transcriber._slice_audio_from(source, 1, tmp_path, 2)
    np.testing.assert_array_equal(_read(voice), pair[16000:, 0])


@needs_ffmpeg
def test_replacement_during_cut(tmp_path, monkeypatch):
    import subprocess
    source = str(tmp_path / "source.wav")

    def save(sign):
        with wave.open(source, "wb") as wav:
            wav.setparams((2, 2, 16000, 0, "NONE", ""))
            wav.writeframes(np.tile([500, sign * 500], 32000 + sign).astype("<i2").tobytes())

    save(-1)
    run = subprocess.run

    def replace(*args, **kwargs):
        result = run(*args, **kwargs)
        save(1)
        return result

    monkeypatch.setattr(subprocess, "run", replace)
    transcriber._slice_audio_from(source, 0, tmp_path, 1)
    assert not speech_collect.use_first_channel(source, lambda: None)


def test_noisy_inverted_cable_keeps_the_voice(tmp_path):
    pytest.importorskip("faster_whisper")
    rng = np.random.default_rng(1)
    voice = 1500 * np.sin(np.arange(32000) / 9)
    pair = np.column_stack([voice + rng.normal(0, 8, 32000), -voice + rng.normal(0, 8, 32000)])
    path = str(tmp_path / "noisy.wav")
    with wave.open(path, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.astype("<i2").tobytes())
    heard = np.asarray(speech_collect.decode_audio(path))
    assert np.sqrt(np.square(heard).mean()) > 0.02


@pytest.mark.parametrize("centre", ["noise", "speech", "periodic", "loud"])
def test_independent_noise_only(tmp_path, centre):
    rng = np.random.default_rng(17)
    t = np.arange(16000)
    side = (4500 * np.sin(t * .17)).astype(int)
    mix = {"noise": rng.integers(-100, 101, len(t)),
           "speech": (90 * np.sin(t * np.pi / 4)).astype(int),
           "periodic": np.tile([50, 50, -50, -50], 4000),
           "loud": rng.integers(-300, 301, len(t))}[centre]
    pair = np.column_stack([side + mix, -side + mix]).astype("<i2")
    path = str(tmp_path / "錄音.wav")
    with wave.open(path, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    want = side + mix if centre == "noise" else mix
    np.testing.assert_array_equal(speech_collect.decode_audio(path) * 32768, want)
    live = recorder._StereoChoice(16000).mix(pair.tobytes())
    heard = np.frombuffer(live, "<i2")[480:]
    if centre == "noise":
        assert np.std(heard) > 2800
    else:
        np.testing.assert_array_equal(heard, want[480:])


@needs_ffmpeg
@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
@pytest.mark.parametrize("name", ["گفت‌وگو", "錄音"])
def test_cut_choice_is_local(tmp_path, order, name):
    import av

    source = str(tmp_path / (name + ".wav"))
    pair = np.repeat([[1200, -1200], [0, 1200]], 16000, axis=0).astype("<i2")
    with wave.open(source, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    for start in order:
        cut = transcriber._slice_audio_from(source, start, tmp_path, start + 1)
        want = 1200 if start == 0 else 600
        np.testing.assert_array_equal(speech_collect.decode_audio(cut) * 32768, want)
        np.testing.assert_array_equal(np.concatenate(list(speech_collect.speech_blocks(av, cut, 16000))), want)
        resume = transcriber._slice_audio_from(cut, .5, tmp_path)
        np.testing.assert_array_equal(_read(resume), want)
        assert speech_collect.known_channel(source) is None
    wide = transcriber._slice_audio_from(source, 0, tmp_path, 2)
    np.testing.assert_array_equal(_read(wide), pair.mean(axis=1))
    tail = transcriber._slice_audio_from(source, .25, tmp_path)
    np.testing.assert_array_equal(_read(tail), pair[4000:].mean(axis=1))
    assert speech_collect.known_channel(source) is None
    np.testing.assert_array_equal(speech_collect.decode_audio(source) * 32768, pair.mean(axis=1))
    speech_collect.forget()
    assert not speech_collect.use_first_channel(source, lambda: None)
    np.testing.assert_array_equal(_read(transcriber._slice_audio_from(source, 0, tmp_path, 1)), 1200)


def test_gain_with_hiss_and_short_centre_reads():
    side = np.rint(8000 * np.sin(np.arange(16000) * np.pi / 40)).astype(int)
    noise = np.random.default_rng(3).integers(-4, 5, len(side))
    pair = np.column_stack([side, np.rint(-.996 * side) + noise]).astype("<i2")
    assert np.std(np.frombuffer(recorder._StereoChoice(16000).mix(pair.tobytes()), "<i2")) > 5000
    choice = recorder._StereoChoice(16000)
    for c in [20, 20, -20, -20] * 100:
        frame = np.array([8000 + c, -8000 + c], "<i2")
        assert np.frombuffer(choice.mix(frame.tobytes()), "<i2")[0] == c
    choice = recorder._StereoChoice(16000)
    chunk = np.tile([1000, -990], 161).astype("<i2").tobytes()
    for _ in range(4):
        out = choice.mix(chunk)
    assert np.frombuffer(out, "<i2")[-1] == 1000


@pytest.mark.parametrize("kind", ["gain", "hiss", "sparse", "room"])
def test_centre_structure_and_peak_headroom(tmp_path, kind):
    rng = np.random.default_rng(68)
    side = (4000 * np.sin(np.arange(64000) / 7)).astype(int)
    side[::500] = 25000
    mix = {"gain": np.rint(side * .015), "hiss": rng.normal(0, 100, len(side)).round(),
           "sparse": np.resize([60, 0, 0, -60, 0, 0], len(side)),
           "room": np.convolve(rng.normal(0, 220, len(side)), np.ones(12) / 12, "same").round()}[kind]
    pair = np.column_stack([side + mix, -side + mix]).astype("<i2")
    path = str(tmp_path / "صدا.wav")
    with wave.open(path, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    want = pair[:, 0] if kind in {"gain", "hiss"} else mix
    np.testing.assert_array_equal(speech_collect.decode_audio(path) * 32768, want)
    if kind == "sparse":
        np.testing.assert_array_equal(np.frombuffer(recorder._StereoChoice(16000).mix(pair.tobytes()), "<i2"), mix)


@pytest.mark.parametrize("gain", [1, .97])
def test_wiring_changes_within_one_decode(tmp_path, gain):
    import av

    path = str(tmp_path / "گفت‌وگو 錄音.wav")
    voice = np.tile([3000, -3000], 8000)
    silent = np.zeros_like(voice)
    pair = np.concatenate([np.column_stack((voice, voice)), np.column_stack((voice, -gain * voice)),
                           np.column_stack((silent, voice))]).astype("<i2")
    with wave.open(path, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    want = np.concatenate([voice, voice, voice // 2])
    for _ in range(2):
        np.testing.assert_array_equal(speech_collect.decode_audio(path) * 32768, want)
    speech_collect.forget()
    np.testing.assert_array_equal(np.concatenate(list(speech_collect.speech_blocks(av, path, 16000))), want)
    target = str(tmp_path / "mono.wav")
    speech_collect.write_decoded(path, target)
    np.testing.assert_array_equal(_read(target), want)


@needs_ffmpeg
def test_switch_inside_repeated_cut_and_resume(tmp_path):
    path = str(tmp_path / "switch.wav")
    x = np.tile([1800, -1800], 32000)
    pair = np.column_stack((x, x)).astype("<i2")
    pair[32000:48000, 1] *= -1
    pair[48000:, 0] = 0
    with wave.open(path, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    for end in (3, 3, None):
        cut = transcriber._slice_audio_from(path, 1, tmp_path, end)
        want = x[16000:48000] if end else np.concatenate([x[16000:48000], x[48000:] // 2])
        np.testing.assert_array_equal(_read(cut), want)


def test_quiet_centre_with_pauses_keeps_the_mix(tmp_path):
    side = np.tile([6000, -6000], 16000)
    centre = np.tile([20, 20, -20, -20], 8000)
    centre[:16000] = 0
    path = str(tmp_path / "pause.wav")
    with wave.open(path, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(np.column_stack([side + centre, -side + centre]).astype("<i2").tobytes())
    np.testing.assert_array_equal(speech_collect.decode_audio(path) * 32768, centre)


@pytest.mark.parametrize("survivor", [[20, -20], [20, 20, 20, -20]])
def test_quiet_surviving_microphone(tmp_path, survivor):
    left = np.tile([8000, -8000], 80000)
    pair = np.column_stack([left, -left * .998]).astype("<i2")
    pair[-16000:, 0] = 0
    pair[-16000:, 1] = np.resize(survivor, 16000)
    path = str(tmp_path / "quiet.wav")
    with wave.open(path, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    np.testing.assert_array_equal(speech_collect.decode_audio(path)[-16000:] * 32768, pair[-16000:, 1] // 2)


def test_inverted_after_intro_with_hiss(tmp_path):
    voice = np.tile([3000, -3000], 16000)
    pair = np.column_stack((voice, voice)).astype("<i2")
    pair[16000:, 1] *= -1
    pair[16000:, 1] += np.random.default_rng(43).integers(-16, 17, 16000, dtype="<i2")
    path = str(tmp_path / "hiss.wav")
    with wave.open(path, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    np.testing.assert_array_equal(speech_collect.decode_audio(path) * 32768, voice)


def test_replaced_stereo_source_gets_new_decoded_copy(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(_checkpoint, "scratch_dir", lambda: tmp_path)
    path = str(tmp_path / "錄音.wav")
    try:
        for level in (300, 600):
            fresh = str(tmp_path / "new.wav")
            with wave.open(fresh, "wb") as wav:
                wav.setparams((2, 2, 16000, 0, "NONE", ""))
                wav.writeframes(np.tile([level, -level], 16000).astype("<i2").tobytes())
            os.replace(fresh, path)
            np.testing.assert_array_equal(_read(media_audio.cut_source(path)), level)
    finally:
        media_audio.drop_decoded_copies()


def test_close_delay_is_not_a_wiring_change(tmp_path):
    increments = np.random.default_rng(41).integers(-35, 36, 16000)
    left = np.cumsum(increments)
    pair = np.column_stack((left, -np.roll(left, 1))).astype("<i2")
    pair[:8000, 1] = pair[:8000, 0]
    path = str(tmp_path / "delay.wav")
    with wave.open(path, "wb") as wav:
        wav.setparams((2, 2, 16000, 0, "NONE", ""))
        wav.writeframes(pair.tobytes())
    np.testing.assert_allclose(speech_collect.decode_audio(path) * 32768, pair.mean(axis=1), atol=.5)
