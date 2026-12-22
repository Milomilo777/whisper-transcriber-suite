"""A container that announces less audio than it holds must not cut the transcript short."""
from __future__ import annotations

from pathlib import Path
import subprocess
from types import SimpleNamespace
import wave

import numpy as np
import pytest

from core import media_audio, transcriber as tr
from core.backends import cloud_stt, google_cloud_stt, nvidia_asr
from core.backends.base import LanguageInfo, PartialResultError
from tests.core.test_delayed_audio_timeline import _FFMPEG, needs_ffmpeg
from tests.core.test_google_cloud_stt import _result
from tests.core.test_hunt64_cloud_source import cloud_backend
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401


def _wav(target: Path, seconds: float) -> str:
    with wave.open(str(target), "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", ""))
        audio.writeframes(b"\x01\x00" * int(16000 * seconds))
    return str(target)


@needs_ffmpeg
def test_the_audio_after_the_announced_end_is_measured(tmp_path):
    path = _wav(tmp_path / "long.wav", 30)
    assert media_audio.audio_after(path, 20) == pytest.approx(10, abs=0.01)
    assert media_audio.audio_after(path, 20, limit=3) == pytest.approx(3, abs=0.01)
    assert media_audio.audio_after(path, 30) == 0
    assert media_audio.audio_after(str(tmp_path / "gone.wav"), 1) == 0


@needs_ffmpeg
def test_a_matroska_header_that_is_too_short_does_not_hide_the_rest(tmp_path):
    source = tmp_path / "long.mkv"
    subprocess.run([_FFMPEG, "-nostdin", "-v", "error", "-y", "-i", _wav(tmp_path / "a.wav", 30),
                    "-c:a", "flac", str(source)], check=True, capture_output=True)
    data = source.read_bytes()
    at = data.index(b"\x44\x89\x88")  # the segment's Duration element, an 8-byte float in ms
    source.write_bytes(data[:at + 3] + np.array([12000.0], ">f8").tobytes() + data[at + 11:])
    assert tr.get_duration(str(source)) == pytest.approx(12, abs=0.1)
    assert media_audio.audio_after(str(source), 12) == pytest.approx(18, abs=0.1)


def _local(monkeypatch, tail: float):
    """Parakeet with a recogniser that reports which seconds it was given."""
    backend = nvidia_asr.NvidiaAsrBackend(config={})
    backend._chunk_seconds = 20.0
    heard = []
    monkeypatch.setattr(backend, "is_ready", lambda: True)
    monkeypatch.setattr(media_audio, "audio_after", lambda path, end, **kw: tail)

    def window(path, start, end):
        heard.append((start, end))
        return np.ones(int((end - start) * 16000), np.float32)

    monkeypatch.setattr(nvidia_asr, "_decode_window", window)
    backend._pipe = lambda *a, **kw: {"text": "words", "chunks": []}
    return backend, heard


def test_a_local_engine_goes_on_to_the_real_end(monkeypatch, tmp_path):
    backend, heard = _local(monkeypatch, 30.0)
    segments, _ = backend.transcribe_to_segments(_wav(tmp_path / "a.wav", 1), duration=60.0)
    assert heard[-1] == (80.0, 90.0) and [w[0] for w in heard] == [0.0, 20.0, 40.0, 60.0, 80.0]
    assert segments[-1]["end"] == pytest.approx(90)


def test_codec_padding_adds_no_window(monkeypatch, tmp_path):
    backend, heard = _local(monkeypatch, 0.03)
    backend.transcribe_to_segments(_wav(tmp_path / "a.wav", 1), duration=60.0)
    assert heard[-1] == (40.0, 60.0)


def _paid(monkeypatch, tmp_path, module, tail):
    spans, limits = [], []

    def after(path, end, *, limit=None, **kwargs):
        limits.append(limit)
        return min(tail, limit)

    def encode(path, start, end):
        spans.append((start, end))
        piece = tmp_path / "piece.flac"
        piece.write_bytes(b"audio" * 2000)
        return str(piece)

    monkeypatch.setattr(media_audio, "audio_after", after)
    backend = cloud_backend(monkeypatch, module, encode, lambda content: None)
    source = tmp_path / "meeting.mkv"
    source.write_bytes(b"x")
    return backend, str(source), spans, limits


@pytest.mark.parametrize("module", [cloud_stt, google_cloud_stt])
def test_a_paid_engine_sends_a_small_rest(monkeypatch, tmp_path, module):
    backend, source, spans, limits = _paid(monkeypatch, tmp_path, module, 3.0)
    segments, _ = backend.transcribe_to_segments(source, duration=30.0)
    assert spans[-1] == (30.0, 33.0) and len(segments) == 4
    assert limits[0] <= 4.0, "measuring must stop soon after the allowance"


@pytest.mark.parametrize("module", [cloud_stt, google_cloud_stt])
@pytest.mark.parametrize("duration, tail", [(30.0, 3.5), (6000.0, 301.0)])
def test_a_paid_engine_does_not_send_a_large_rest(monkeypatch, tmp_path, module, duration, tail):
    backend, source, spans, _ = _paid(monkeypatch, tmp_path, module, tail)
    backend._chunk_seconds = duration / 3
    with pytest.raises(PartialResultError, match="longer") as failure:
        backend.transcribe_to_segments(source, duration=duration)
    assert len(spans) == 3 and spans[-1][1] == duration
    assert len(failure.value.segments) == 3
    used = getattr(backend, "completed_seconds", None) or backend._last_billable_seconds
    assert used == pytest.approx(duration)


@pytest.mark.parametrize("module", [cloud_stt, google_cloud_stt])
def test_a_cancel_is_not_reported_as_a_longer_recording(monkeypatch, tmp_path, module):
    backend, source, spans, _ = _paid(monkeypatch, tmp_path, module, 30.0)
    segments, _ = backend.transcribe_to_segments(source, duration=30.0, cancelled=lambda: len(spans) >= 1)
    assert len(spans) == 1 and len(segments) <= 1


@pytest.mark.parametrize("tail, sent_end, billed", [(3.0, 0.0, 33.0), (30.0, 30.0, 30.0)])
def test_a_batch_upload_follows_the_same_rule(monkeypatch, tmp_path, tail, sent_end, billed):
    """Batch mode sends one file; 0.0 as its end means everything."""
    backend, source, spans, _ = _paid(monkeypatch, tmp_path, google_cloud_stt, tail)
    uri = "gs://bucket/audio.flac"
    answer = SimpleNamespace(results={uri: SimpleNamespace(inline_result=SimpleNamespace(
        transcript=SimpleNamespace(results=[_result("first", result_end=2.0)])))})
    backend._batch_mode, backend._bucket = True, "bucket"
    monkeypatch.setattr(google_cloud_stt, "storage_available", lambda: True)
    monkeypatch.setattr(backend, "_build_client", lambda: SimpleNamespace(
        batch_recognize=lambda **kw: SimpleNamespace(result=lambda **opts: answer)))
    monkeypatch.setattr(backend, "_upload_to_gcs", lambda *a: (uri, "audio.flac"))
    monkeypatch.setattr(backend, "_delete_gcs_blob", lambda *a: None)
    if sent_end:
        with pytest.raises(PartialResultError, match="longer") as failure:
            backend.transcribe_to_segments(source, duration=30.0)
        segments = failure.value.segments
    else:
        segments, _ = backend.transcribe_to_segments(source, duration=30.0)
    assert spans == [(0.0, sent_end)] and segments[0]["text"] == "first"
    assert backend._last_billable_seconds == billed


@pytest.mark.parametrize("engine, planned", [("cloud_stt", 40.0), ("whisper_cpp", 80.0)])
def test_an_open_range_keeps_the_announced_length_for_paid_engines(endpoint_case, monkeypatch, engine, planned):
    """The slice really holds 80 s although the file announces 60 s."""
    seen = []

    class Engine:
        def transcribe_to_segments(self, path, *, duration, **kwargs):
            seen.append(duration)
            return [], LanguageInfo("en", 1.0)

    monkeypatch.setattr(tr, "get_duration", lambda path: 60.0)
    monkeypatch.setattr(tr, "_slice_audio_from",
                        lambda *a, **kw: _wav(endpoint_case.audio.with_name("slice.wav"), 80))
    monkeypatch.setattr(tr, "_remember_audio_end", lambda task, *a, **kw: setattr(task, "_audio_end", 100.0))
    task = output_task(endpoint_case)
    task.clip_start = 20.0
    tr._transcribe_via_alt_backend(engine, task, None, None, None, backend=Engine())
    assert seen == [pytest.approx(planned)]


@pytest.mark.parametrize("engine", ["whisper", "whisper_cpp"])
@pytest.mark.parametrize("frames", [0, 32000])
def test_a_range_after_the_announced_end_is_tried(endpoint_case, monkeypatch, engine, frames):
    """The rest of such a recording can be reached with a time range."""
    monkeypatch.setattr(tr, "get_duration", lambda path: 60.0)
    monkeypatch.setattr(tr, "_slice_audio_from",
                        lambda *a, **kw: _wav(endpoint_case.audio.with_name("slice.wav"), frames / 16000))
    monkeypatch.setattr(tr, "_remember_audio_end", lambda task, *a, **kw: setattr(task, "_audio_end", 62.0))
    task = output_task(endpoint_case)
    task.clip_start = 60.0

    class Engine:
        def transcribe_to_segments(self, *args, **kwargs):
            return [{"start": 0.0, "end": 1.0, "text": "the rest"}], LanguageInfo("en", 1.0)

    from tests.core.test_transcription_endpoint_bounds import Segment, install_model
    install_model(monkeypatch, [Segment(0.0, 1.0, "the rest")], duration=2.0)

    def run():
        if engine == "whisper":
            tr.transcribe(task)
        else:
            tr._transcribe_via_alt_backend(engine, task, None, None, None, backend=Engine())

    if frames:
        run()
        assert endpoint_case.writes[-1][0]["start"] == pytest.approx(60.0)
    else:
        with pytest.raises(RuntimeError, match="nothing to"):
            run()
