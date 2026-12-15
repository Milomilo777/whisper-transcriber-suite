"""A short copy of the pinned default is not a complete whisper.cpp model."""

from core.backends import whisper_cpp as cpp


def test_size_check_and_load_use_one_path(tmp_path, monkeypatch):
    incomplete = tmp_path / "partial"
    complete = tmp_path / "full"
    incomplete.write_bytes(b"a")
    complete.write_bytes(b"ab")
    choices = iter((incomplete, complete))
    monkeypatch.setattr(cpp, "DEFAULT_MODEL_SIZE_BYTES", 2)
    monkeypatch.setattr(cpp, "model_path_for_load", lambda: next(choices))
    monkeypatch.setattr(cpp, "is_available", lambda: True)
    backend = cpp.WhisperCppBackend()
    assert not backend.load()
    assert "incomplete" in backend.get_error()
    assert next(choices) == complete


def test_default_download_does_not_declare_a_short_copy_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(cpp, "model_dir", lambda: tmp_path)
    dest = cpp.default_model_path()
    with dest.open("wb") as stream:
        stream.truncate(100_000_001)
    assert dest.stat().st_size < cpp.DEFAULT_MODEL_SIZE_BYTES
    monkeypatch.setattr(cpp, "is_available", lambda: True)
    backend = cpp.WhisperCppBackend()
    assert not backend.load()
    assert "incomplete" in backend.get_error().lower()

    def unavailable(*args, **kwargs):
        raise OSError("download unavailable")

    monkeypatch.setattr(cpp.offline, "require_online", lambda *args: None)
    monkeypatch.setattr(cpp.urllib.request, "urlopen", unavailable)
    try:
        result = cpp.download_default_model()
    except (OSError, RuntimeError):
        return  # A failed repair or explicit refusal is honest.
    assert result == str(dest)
    assert dest.stat().st_size == cpp.DEFAULT_MODEL_SIZE_BYTES
