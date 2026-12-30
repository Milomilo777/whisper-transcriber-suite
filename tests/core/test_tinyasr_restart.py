"""Resume a TinyASR partial through the startup history selection."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import _interrupted_checkpoint
from core import transcriber as tr
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401


@pytest.mark.parametrize("backend,code,text", [("tinyasr", "fa", "می‌شود"), ("kirinki", "ja", "日本語です。")])
def test_restart_routes_only_the_owned_tinyasr_prefix(endpoint_case, monkeypatch, backend, code, text):
    monkeypatch.setitem(tr.config, "transcribe_backend", backend)
    original = output_task(endpoint_case)
    original.language = code
    prior = [{"start": 0.0, "end": 1.0, "text": text}]
    tr._write_periodic_checkpoint(original, prior, 1.0, code, 0.0, None, periodic=True)

    resumed = output_task(endpoint_case)
    resumed.language = code
    resumed.resume = True
    dispatch = {"owner": resumed.run_id}
    row = {"file_path": resumed.file_path, "run_options": {"checkpoint_dispatch": dispatch}}
    assert _interrupted_checkpoint(row) == ""
    dispatch["owner"] = original.run_id
    receipt = _interrupted_checkpoint(row, resumed)
    assert receipt and receipt == original.published_checkpoint_id
    resumed.resume_from_checkpoint = receipt

    class DecoderReached(Exception):
        pass

    decode = Mock(side_effect=DecoderReached)
    engine = SimpleNamespace(device="cpu", transcribe_to_segments=decode)
    monkeypatch.setattr(tr, "_get_alt_backend", lambda *args: engine)
    with pytest.raises(DecoderReached):
        tr.resume_transcription(resumed)
    decode.assert_called_once()
    assert decode.call_args.args[0] == resumed.file_path
    assert decode.call_args.kwargs["prior"] == prior


@pytest.mark.parametrize("raw", [True, False])
def test_tinyasr_reuses_verified_sound(endpoint_case, monkeypatch, raw):
    from core import separator

    tr.config.update(transcribe_backend="tinyasr", demucs_enabled=True)
    original = output_task(endpoint_case)
    original.language = "fa"
    stem = endpoint_case.audio.with_name("stem.wav")
    stem.write_bytes(endpoint_case.audio.read_bytes())
    sound = original.file_path if raw else str(stem)
    separate = Mock(side_effect=[sound, str(stem)])
    monkeypatch.setattr(separator, "separate_vocals", separate)
    assert tr._vocal_input(original, None) == sound
    prior = [{"start": 0., "end": 1., "text": "می‌شود"}]
    tr._write_periodic_checkpoint(original, prior, 1., "fa", 0., None, periodic=True)
    resumed = output_task(endpoint_case)
    resumed.resume, resumed.language = True, "fa"
    resumed.resume_from_checkpoint = original.published_checkpoint_id
    decode = Mock(side_effect=InterruptedError)
    monkeypatch.setattr(tr, "_get_alt_backend", lambda *_: SimpleNamespace(device="cpu", transcribe_to_segments=decode))
    with pytest.raises(InterruptedError):
        tr.resume_transcription(resumed)
    assert decode.call_args.args[0] == sound
    assert decode.call_args.kwargs["prior"] == prior
    assert resumed.vocal_render == original.vocal_render
    assert separate.call_count == (1 if raw else 2)

@pytest.mark.parametrize("diarization", [False, True])
def test_tinyasr_resume_finishes_progress_after_save(endpoint_case, monkeypatch, diarization):
    tr.config.update(transcribe_backend="tinyasr", diarization_enabled=diarization)
    original = output_task(endpoint_case)
    original.language = "fa"
    prior = [{"start": 0., "end": 1., "text": "می‌شود"}]
    tr._write_periodic_checkpoint(original, prior, 1., "fa", 0., None, periodic=True)
    resumed = output_task(endpoint_case)
    resumed.resume, resumed.language = True, "fa"
    resumed.resume_from_checkpoint = original.published_checkpoint_id

    def decode(path, **kwargs):
        kwargs["progress_cb"](100)
        return kwargs["prior"] + [dict(start=1., end=2., text="سلام")], SimpleNamespace(language="fa", probability=1.)

    monkeypatch.setattr(tr, "_get_alt_backend", lambda *_: SimpleNamespace(device="cpu", transcribe_to_segments=decode))
    events = []
    assert tr.resume_transcription(resumed, progress_cb=lambda p: events.append((p, bool(resumed.output_paths))))
    assert events == [(85 if diarization else 99, False), (100, True)]
