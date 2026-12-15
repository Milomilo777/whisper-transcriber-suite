"""Restoring empty required model files must not disable the repair download."""
import pytest

from core import tts_kokoro


@pytest.mark.parametrize("damaged", ["model.onnx", "voices.bin"])
def test_kokoro_rejects_empty_required_file(tmp_path, monkeypatch, damaged):
    monkeypatch.setattr(tts_kokoro, "model_dir", lambda: tmp_path)
    for name in ("model.onnx", "voices.bin", "tokens.txt"):
        (tmp_path / name).write_bytes(b"" if name == damaged else b"present")
    (tmp_path / "espeak-ng-data").mkdir()
    assert not tts_kokoro.is_downloaded()
    (tmp_path / damaged).write_bytes(b"restored")
    assert tts_kokoro.is_downloaded()
