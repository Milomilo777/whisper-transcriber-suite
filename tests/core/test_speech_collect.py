"""One-copy speech gathering (core/speech_collect.py) equals faster-whisper's collect_chunks."""
from __future__ import annotations

import numpy as np
import pytest

fw_vad = pytest.importorskip("faster_whisper.vad")
fw_transcribe = pytest.importorskip("faster_whisper.transcribe")

from core import speech_collect  # noqa: E402


def _upstream():
    fn = fw_vad.collect_chunks
    return getattr(fn, "__wrapped__", fn)


def _chunks(spans):
    return [{"start": s, "end": e} for s, e in spans]


def _same(audio, spans, sr=16000):
    want_a, want_m = _upstream()(audio, _chunks(spans), sr)
    got_a, got_m = speech_collect.gather_speech(audio, _chunks(spans), sr)
    assert len(got_a) == len(want_a) == 1
    assert got_a[0].dtype == want_a[0].dtype
    np.testing.assert_array_equal(got_a[0], want_a[0])
    assert got_m == want_m


@pytest.mark.parametrize("spans", [
    [(0, 10)],
    [(5, 100), (100, 150), (400, 400), (700, 999)],
    [(10, 20)] * 3,           # repeated region
    [(0, 0)],                 # empty region only
])
def test_gather_equals_upstream(spans):
    _same(np.linspace(-1, 1, 1000, dtype=np.float32), spans)


def test_gather_keeps_float64_promotion_and_sampling_rate():
    _same(np.linspace(-1, 1, 1000), [(1, 50), (60, 70)], sr=8000)


def test_install_patches_both_names_and_routes_finite_durations_upstream(monkeypatch):
    assert speech_collect.install() is True
    assert speech_collect.install() is True  # idempotent
    patched = fw_vad.collect_chunks
    assert getattr(patched, "_wts_speech_collect", False)
    assert fw_transcribe.collect_chunks is patched
    audio = np.arange(2000, dtype=np.float32)
    spans = _chunks([(0, 600), (700, 1500), (1600, 1990)])
    # Batched pipeline: finite max_duration splits into several chunks -> upstream.
    want = _upstream()(audio, [dict(c) for c in spans], 16000, 0.05)
    got = patched(audio, [dict(c) for c in spans], 16000, 0.05)
    assert len(got[0]) == len(want[0]) > 1
    for g, w in zip(got[0], want[0]):
        np.testing.assert_array_equal(g, w)
    assert got[1] == want[1]
    # No chunks -> upstream's empty result.
    assert patched(audio, [])[1] == _upstream()(audio, [])[1]
    # The plain path (max_duration=inf) takes the one-copy gather.
    seen = []
    real = speech_collect.gather_speech
    monkeypatch.setattr(speech_collect, "gather_speech",
                        lambda *a, **k: seen.append(1) or real(*a, **k))
    patched(audio, [dict(c) for c in spans])
    assert seen == [1]


def test_install_refuses_a_collect_chunks_it_cannot_reproduce(monkeypatch):  # noqa: D103
    def other(audio, chunks, sampling_rate=16000, max_duration=float("inf")):
        a, m = _upstream()(audio, chunks, sampling_rate, max_duration)
        return [a[0] * 2], m

    monkeypatch.setattr(fw_vad, "collect_chunks", other)
    monkeypatch.setattr(fw_transcribe, "collect_chunks", other)
    assert speech_collect.install() is False
    assert fw_vad.collect_chunks is other


def test_gather_copies_once():
    # Upstream re-copies the growing array per region: total copied bytes are
    # quadratic. The fast path's peak is about one result plus the slice list.
    import tracemalloc

    audio = np.zeros(16000 * 600, dtype=np.float32)
    spans = [(i * 3200, i * 3200 + 1600) for i in range(3000)]
    tracemalloc.start()
    try:
        speech_collect.gather_speech(audio, _chunks(spans))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    result_bytes = 3000 * 1600 * 4
    assert peak < result_bytes * 1.5, (peak, result_bytes)


# ------------------------------------------------- one buffer from decode to features

def _wav(tmp_path, samples, rate=16000, channels=1):
    import wave

    path = tmp_path / "in.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((channels, 2, rate, 0, "NONE", ""))
        out.writeframes(np.asarray(samples, dtype=np.int16).tobytes())
    return str(path)


def _noise(n):
    return np.random.default_rng(3).integers(-32768, 32768, n, dtype=np.int16)


def _upstream_decode():
    from faster_whisper.audio import decode_audio

    return decode_audio


@pytest.mark.parametrize("rate, channels, count", [
    (16000, 1, 16000 * 70),    # several decoder blocks
    (44100, 2, 44100 * 2 * 40),
    (8000, 1, 8001),
    (8000, 1, 0),
])
def test_decode_equals_upstream(tmp_path, rate, channels, count):
    path = _wav(tmp_path, _noise(count), rate, channels)
    want, got = _upstream_decode()(path), speech_collect.decode_audio(path)
    assert got.dtype == want.dtype
    np.testing.assert_array_equal(got, want)
    np.testing.assert_array_equal(np.pad(got, (0, 512)), np.pad(want, (0, 512)))


def test_two_channels_that_cancel_each_other_out_are_heard(tmp_path):
    left = (_noise(48000) // 2).astype(np.int16)
    path = _wav(tmp_path, np.column_stack([left, -left]).reshape(-1), 16000, 2)
    heard = np.asarray(speech_collect.decode_audio(path))
    assert np.allclose(heard, left / 32768.0, atol=2 / 32768)
    # A quiet recording is mixed as before, also when one channel is empty.
    faint = (left // 200).astype(np.int16)
    for right in (faint, np.zeros_like(faint)):
        path = _wav(tmp_path, np.column_stack([faint, right]).reshape(-1), 16000, 2)
        assert np.array_equal(np.asarray(speech_collect.decode_audio(path)), _upstream_decode()(path))


def test_the_whole_path_holds_one_float_copy_of_the_audio(tmp_path):
    import tracemalloc

    from core import vad_window

    assert speech_collect.install() is True
    assert getattr(fw_transcribe.decode_audio, "_wts_speech_collect", False)
    seconds = 300
    path = _wav(tmp_path, _noise(16000 * seconds))
    spans = [(i * 16000, i * 16000 + 15000) for i in range(seconds)]
    whole = 16000 * seconds * 4
    with vad_window.windowed_vad(30):
        tracemalloc.start()
        try:
            audio = fw_transcribe.decode_audio(path)
            padded = np.pad(audio, (0, 512 - len(audio) % 512))
            pieces, _meta = fw_transcribe.collect_chunks(audio, _chunks(spans))
            joined = np.concatenate(pieces, axis=0)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert np.shares_memory(padded, joined)
    assert type(joined) is np.ndarray and len(joined) == 15000 * seconds
    # The 16-bit samples (half a copy) live next to it only while decoding.
    assert peak < whole * 1.6, (peak, whole)


def test_padding_is_a_copy_when_the_vad_would_write_into_it(tmp_path):
    # One VAD pass over the whole array hands the model the padded array itself.
    audio = speech_collect.decode_audio(_wav(tmp_path, _noise(16000)))
    assert not np.shares_memory(np.pad(audio, (0, 512)), audio)


@pytest.mark.parametrize("spans", [
    [(10, 20)] * 3,                        # repeated: moving in place would lose data
    [(500, 900), (100, 200)],              # not ascending
    [(100, 5000), (4000, 9000)],           # overlapping
    [(0, 100), (100, 100), (150, 16000)],  # ascending: moved in place
])
def test_gather_from_the_decoded_buffer_equals_upstream(tmp_path, spans):
    path = _wav(tmp_path, _noise(16000))
    want, _m = _upstream()(_upstream_decode()(path), _chunks(spans), 16000)
    got, _m = speech_collect.gather_speech(speech_collect.decode_audio(path), _chunks(spans))
    np.testing.assert_array_equal(np.concatenate(got, axis=0), np.concatenate(want, axis=0))


@pytest.mark.parametrize("version, factor", [("1.3.0", 1), ("1.2.1", 2)])
def test_another_faster_whisper_keeps_its_own_decoder(monkeypatch, version, factor):
    import faster_whisper

    def other(*args, **kwargs):
        return _upstream_decode()(*args, **kwargs) * factor

    monkeypatch.setattr(faster_whisper, "__version__", version)
    monkeypatch.setattr(fw_transcribe, "decode_audio", other)
    assert speech_collect.install() is True
    assert fw_transcribe.decode_audio is other


def test_a_file_without_sound_fails_as_upstream_does(tmp_path):
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"not audio")
    with pytest.raises(Exception) as want:
        _upstream_decode()(str(bad))
    with pytest.raises(type(want.value)):
        speech_collect.decode_audio(str(bad))


hypothesis = pytest.importorskip("hypothesis")
st = hypothesis.strategies


@hypothesis.settings(max_examples=60, deadline=None)
@hypothesis.given(
    n=st.integers(min_value=1, max_value=5000),
    raw=st.lists(st.tuples(st.integers(0, 5000), st.integers(0, 400)), min_size=1, max_size=40),
)
def test_property_gather_equals_upstream(n, raw):
    audio = np.random.default_rng(n).standard_normal(n).astype(np.float32)
    spans = [(min(s, n), min(s + d, n)) for s, d in raw]
    _same(audio, spans)
