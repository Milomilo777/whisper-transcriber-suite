"""Restoring empty required model files must not disable the repair download."""
import pytest

from core import tts_kokoro


REQUIRED = ("model.onnx", "voices.bin", "tokens.txt", "espeak-ng-data/phontab",
            "espeak-ng-data/phonindex", "espeak-ng-data/phondata", "espeak-ng-data/intonations")


@pytest.mark.parametrize("damaged", REQUIRED)
def test_kokoro_rejects_empty_required_file(tmp_path, monkeypatch, damaged):
    monkeypatch.setattr(tts_kokoro, "model_dir", lambda: tmp_path)
    (tmp_path / "espeak-ng-data").mkdir()
    for name in REQUIRED:
        (tmp_path / name).write_bytes(b"" if name == damaged else b"present")
    assert not tts_kokoro.is_downloaded()
    (tmp_path / damaged).write_bytes(b"restored")
    assert tts_kokoro.is_downloaded()
    (tmp_path / damaged).unlink()
    assert not tts_kokoro.is_downloaded()
