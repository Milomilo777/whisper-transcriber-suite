"""A local staging read failure must preserve earlier recognition results."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from core import transcriber
from core.backends import cloud_stt as gemini, google_cloud_stt as google
from core.backends.base import PartialResultError
from tests.core.test_cloud_retry_partial import _google
from tests.core.test_google_cloud_stt import _result
from tests.core.test_hunt64_cloud_source import cloud_backend


def test_google_keeps_prior_text_if_next_encoded_file_is_locked(tmp_path, monkeypatch):
    source = tmp_path / "source.wav"
    source.touch()
    sent = []

    def recognize(request, timeout):
        sent.append(request)
        return SimpleNamespace(results=[_result("keep me", result_end=2)])

    backend = _google(monkeypatch, tmp_path, recognize)
    backend._ready = True
    original_open = open

    def read(path, mode="r", *args, **kwargs):
        if mode == "rb" and Path(path) == tmp_path / "g10.flac":
            raise PermissionError("scanner has the second FLAC open")
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(google, "open", read, raising=False)
    monkeypatch.setattr(google.offline, "require_online", lambda *args: None)
    with pytest.raises(PartialResultError) as failure:
        backend.transcribe_to_segments(str(source), duration=20)
    assert len(sent) == 1
    assert [s["text"] for s in failure.value.segments] == ["keep me"]


def test_gemini_keeps_prior_text_if_second_slice_vanishes_before_size_probe(tmp_path, monkeypatch):
    source = tmp_path / "source.ts"
    source.touch()
    sent = []

    def encode(path, start, end):
        chunk = tmp_path / "piece.flac"
        chunk.write_bytes(b"audio" * 2000)
        if start > 0:
            chunk.unlink()  # A temp cleaner runs as the encoder exits.
        return str(chunk)

    backend = cloud_backend(monkeypatch, gemini, encode, sent.append)
    monkeypatch.setattr(transcriber, "get_duration", lambda path: 0.0)
    monkeypatch.setattr(gemini, "ffprobe_is_usable", lambda: True)
    monkeypatch.setattr(gemini, "probe_flac_slice", lambda path: True)
    with pytest.raises(PartialResultError) as failure:
        backend.transcribe_to_segments(str(source), duration=0)
    assert len(sent) == 1
    assert [s["text"] for s in failure.value.segments] == ["first"]
