"""Windowed cloud recognition must stay on the recording originally chosen."""

import base64
from pathlib import Path
from types import SimpleNamespace
import wave

import pytest

from core.backends import cloud_stt as gemini, google_cloud_stt as google
from core.backends.base import PartialResultError
from tests.core.test_google_cloud_stt import _FakeCloudSpeech, _result


def cloud_backend(monkeypatch, module, encode, on_send):
    """Exercise the real chunk loop, substituting the encoder and remote API only."""
    monkeypatch.setattr(module.offline, "require_online", lambda *args: None)
    monkeypatch.setattr(module, "_encode_chunk_flac", encode)
    if module is gemini:
        backend = gemini.CloudSttBackend(config={"cloud_stt_api_key": "synthetic"})
        assert backend.load()

        def post(url, body, timeout, cancelled=None):
            parts = body["contents"][0]["parts"]
            on_send(base64.b64decode(parts[1]["inline_data"]["data"]))
            content = {"parts": [{"text": "[00:00.000 --> 00:02.000] first"}]}
            return {"candidates": [{"content": content, "finishReason": "STOP"}]}

        monkeypatch.setattr(backend, "_post_json", post)
    else:
        backend = google.GoogleCloudSttBackend(config={})
        backend._ready = True
        backend._project_id = "fixture"

        def recognize(request, timeout):
            on_send(request.kw["content"])
            return SimpleNamespace(results=[_result("first", result_end=2.0)])

        monkeypatch.setattr(backend, "_build_client", lambda: SimpleNamespace(recognize=recognize))
        monkeypatch.setattr(backend, "_cloud_speech_types", lambda: _FakeCloudSpeech)
    backend._chunk_seconds = 10.0
    return backend


@pytest.mark.parametrize("module", [gemini, google])
@pytest.mark.parametrize("during_encode", [False, True])
def test_replacement_audio_never_enters_a_later_request(tmp_path, monkeypatch, module, during_encode):
    source, other = tmp_path / "meeting.wav", tmp_path / "replacement.wav"
    for path, sample in [(source, b"A"), (other, b"B")]:
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 1, 8000, 0, "NONE", ""))
            audio.writeframes(sample * 8000 * 20)

    def encode(path, start, end):
        chunk = tmp_path / "piece.flac"
        if start and during_encode:
            other.replace(source)
        with wave.open(str(path), "rb") as audio:
            audio.setpos(int(start * 8000))
            chunk.write_bytes(audio.readframes(int((end - start) * 8000)))
        return str(chunk)

    sent = []

    def on_send(content):
        sent.append(content)
        if len(sent) == 1 and not during_encode:
            other.replace(source)

    backend = cloud_backend(monkeypatch, module, encode, on_send)
    try:
        segments, _ = backend.transcribe_to_segments(str(source), duration=20)
    except PartialResultError as exc:
        assert [s["text"] for s in exc.segments] == ["first"]
    else:
        assert len(segments) == 2
    assert sent and all(chunk == b"A" * 80000 for chunk in sent)
    assert not (tmp_path / "piece.flac").exists()


@pytest.mark.parametrize("module", [gemini, google])
def test_recording_on_drive_without_file_ids_is_staged_once(tmp_path, monkeypatch, module):
    source = tmp_path / "meeting.wav"
    source.write_bytes(b"first" * 20)
    original_identity = gemini._source_identity

    def no_identifiers(path):
        if Path(path) == source:
            return (1, 0, 100, 0, 0)  # Also mask coarse filesystem timestamps.
        return original_identity(path)

    monkeypatch.setattr(gemini, "_source_identity", no_identifiers)
    staged, sent = [], []

    def encode(path, start, end):
        staged.append(Path(path))
        chunk = tmp_path / "piece.flac"
        chunk.write_bytes(Path(path).read_bytes())
        return str(chunk)

    def on_send(data):
        sent.append(data)
        source.write_bytes(b"other" * 20)

    backend = cloud_backend(monkeypatch, module, encode, on_send)
    backend.transcribe_to_segments(str(source), duration=20)
    assert sent == [b"first" * 20] * 2
    assert staged[0] == staged[1] != source
    assert not staged[0].exists()
    assert source.read_bytes() == b"other" * 20


def test_google_checks_source_before_client_setup(tmp_path, monkeypatch):
    source = tmp_path / "meeting.wav"
    source.write_bytes(b"original")
    sent = []

    def encode(path, start, end):
        chunk = tmp_path / "piece.flac"
        chunk.write_bytes(Path(path).read_bytes())
        return str(chunk)

    backend = cloud_backend(monkeypatch, google, encode, sent.append)
    build = backend._build_client

    def replace_during_setup():
        source.write_bytes(b"unrelated replacement")
        return build()

    monkeypatch.setattr(backend, "_build_client", replace_during_setup)
    with pytest.raises(RuntimeError, match="recording changed"):
        backend.transcribe_to_segments(str(source), duration=8)
    assert not sent
