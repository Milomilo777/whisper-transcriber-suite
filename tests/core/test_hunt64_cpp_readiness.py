"""A successful import alone cannot make whisper.cpp ready to transcribe."""

from core.backends import availability, whisper_cpp


def test_deep_probe_requires_the_model_the_worker_will_open(tmp_path, monkeypatch):
    monkeypatch.setattr(whisper_cpp, "is_available", lambda: True)
    monkeypatch.setattr(whisper_cpp, "default_model_path", lambda: tmp_path / "missing.bin")

    status = availability.engine_status("whisper_cpp", {}, deep=True)
    backend = whisper_cpp.WhisperCppBackend()
    assert not backend.load()
    assert "missing" in backend.get_error().lower()
    assert not status.ready, availability.format_engine_status(status)
    assert status.blocked
    assert not availability.engine_status("whisper_cpp", {}, deep=False).ready
    monkeypatch.setattr(whisper_cpp, "DEFAULT_MODEL_SIZE_BYTES", 4)
    whisper_cpp.default_model_path().write_bytes(b"done")
    assert availability.engine_status("whisper_cpp", {}, deep=True).ready
