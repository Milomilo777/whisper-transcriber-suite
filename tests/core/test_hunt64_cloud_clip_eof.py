"""The end of a real PCM slice bounds paid recognition requests."""

from pathlib import Path
import wave

import pytest

from core import transcriber as tr
from core.backends import cloud_stt, google_cloud_stt
from core.task import TranscriptionTask
from tests.core.test_hunt64_cloud_source import cloud_backend


@pytest.mark.parametrize("module,seconds", [(cloud_stt, 480), (google_cloud_stt, 55)])
def test_clip_end_beyond_source_does_not_send_empty_containers(tmp_path, monkeypatch, module, seconds):
    source = tmp_path / "short.wav"
    piece = tmp_path / "slice.wav"
    with wave.open(str(source), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(b"ab" * 16000 * 8)
    piece.write_bytes(source.read_bytes())
    task = TranscriptionTask(str(source))
    task.clip_end = 600.0
    sent = []
    header = b"fLaC" + bytes(8188)

    def encode(path, start, end):
        chunk = tmp_path / "chunk.flac"
        chunk.write_bytes(header if start >= 8 else header + b"audio")
        return str(chunk)

    backend = cloud_backend(monkeypatch, module, encode, sent.append)
    backend._chunk_seconds = seconds
    monkeypatch.setattr(module, "probe_flac_slice", lambda path: Path(path).read_bytes() != header)
    monkeypatch.setattr(tr, "config", {"transcribe_backend": backend.name})
    monkeypatch.setattr(tr, "_accumulate_cloud_minutes", lambda seconds, cb: None)
    monkeypatch.setattr(tr, "_prepare_transcription_audio", lambda path, cb: 8.0)
    monkeypatch.setattr(tr._checkpoint, "partials_dir", lambda: tmp_path)
    monkeypatch.setattr(tr, "_slice_audio_from", lambda *args, **kw: str(piece))

    class RecognitionFinished(Exception):
        pass

    recognize = backend.transcribe_to_segments

    def stop_before_export(*args, **kwargs):
        recognize(*args, **kwargs)
        raise RecognitionFinished

    monkeypatch.setattr(backend, "transcribe_to_segments", stop_before_export)
    with pytest.raises(RecognitionFinished):
        tr._transcribe_via_alt_backend(backend.name, task, None, None, None, backend=backend)
    assert task._audio_end == 8.0
    assert sent == [header + b"audio"]
