"""Cloud chunk selection and local usage should measure the actual slice."""

import wave

import pytest

from core import config, transcriber as tr
from core.backends.base import LanguageInfo
from core.backends.cloud_stt import plan_chunks
from core.task import TranscriptionTask


@pytest.mark.parametrize("source_duration", [70.0, 0.0, 1200.0])
def test_clip_past_eof_counts_only_available_audio(tmp_path, monkeypatch, source_duration):
    source = tmp_path / "talk.wav"
    tail = tmp_path / "slice.wav"
    for path, seconds in ((source, 70), (tail, 60)):
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            stream.writeframes(bytes(seconds * 32000))

    chunks = []
    totals = {}

    class Backend:
        def transcribe_to_segments(self, path, *, duration, **kwargs):
            assert path == str(tail)
            chunks.extend(plan_chunks(duration, 480.0, chunk_when_unknown=True))
            self.completed_seconds = duration
            return [{"start": 0.0, "end": 1.0, "text": "Weather"}], LanguageInfo("en", 1.0)

    monkeypatch.setattr(tr, "config", {"transcribe_backend": "cloud_stt"})
    monkeypatch.setattr(tr._checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda *args: source_duration)
    monkeypatch.setattr(tr, "_slice_audio_from", lambda *args, **kwargs: str(tail))
    monkeypatch.setattr(tr, "_run_post_pipeline", lambda *args, **kwargs: 0)
    monkeypatch.setattr(config, "update_config", lambda update: update(totals))
    task = TranscriptionTask(str(source))
    task.clip_start, task.clip_end = 10.0, 1210.0
    task.output_formats = ["txt"]

    tr._transcribe_via_alt_backend("cloud_stt", task, None, None, None, backend=Backend())

    assert task._audio_end == 70.0
    assert not tail.exists()
    assert (chunks, totals["cloud_stt_minutes_used"]) == ([(0.0, 60.0)], 1.0)


@pytest.mark.parametrize("source_duration", [0.0, 1200.0])
def test_empty_slice_never_reaches_the_provider(tmp_path, monkeypatch, source_duration):
    tail = tmp_path / "empty.wav"
    with wave.open(str(tail), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(b"")

    class Backend:
        def transcribe_to_segments(self, *args, **kwargs):
            pytest.fail("No request for empty audio")

    monkeypatch.setattr(tr, "config", {"transcribe_backend": "cloud_stt"})
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda *args: source_duration)
    monkeypatch.setattr(tr._checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(tr, "_slice_audio_from", lambda *args, **kwargs: str(tail))
    task = TranscriptionTask(str(tmp_path / "talk.wav"))
    task.clip_start, task.clip_end = 10.0, 1210.0
    with pytest.raises(RuntimeError, match="nothing to transcribe"):
        tr._transcribe_via_alt_backend("cloud_stt", task, None, None, None, backend=Backend())
    assert not tail.exists()
    assert not task.output_paths
