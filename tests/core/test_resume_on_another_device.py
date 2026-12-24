"""Moving an interrupted job from the GPU to the CPU must not cost the saved part."""
from __future__ import annotations

import hashlib
import json

import pytest

from core import _checkpoint as cp

GPU = {
    "device": "cuda", "compute_type": "float16", "batch_size": 16, "alignment": "none", "vad_enabled": True,
    "model": {"name": "faster-whisper-large-v3", "hf_repo": "Systran/faster-whisper-large-v3"},
    "whisper_model": "large-v3", "transcribe_backend": "faster_whisper",
}


def _reason(saved: str, cfg: dict, tmp_path, monkeypatch) -> str:
    monkeypatch.setattr(cp, "partials_dir", lambda: tmp_path)
    media = tmp_path / "talk.wav"
    if not media.exists():
        media.write_bytes(b"sound")
    cp.write_checkpoint(
        str(media), backend="faster_whisper", model_name="m", language="en", language_probability=1.0,
        cfg_fingerprint=saved, last_end_time=1.0, segments=[{"start": 0.0, "end": 1.0, "text": "hi"}],
        checkpoint_time=1.0)
    data = cp.load_checkpoint(str(media))
    assert data is not None
    return cp.validate_checkpoint(data, backend="faster_whisper", model_name="m",
                                  cfg_fingerprint=cp.accepted_fingerprints(cfg))


@pytest.mark.parametrize("change", [
    {"device": "cpu"}, {"device": "cpu", "compute_type": "int8"}, {"batch_size": 4}, {"device": "auto"},
])
def test_the_same_model_resumes_on_another_device(change, tmp_path, monkeypatch):
    assert _reason(cp.config_fingerprint(GPU), {**GPU, **change}, tmp_path, monkeypatch) == ""


@pytest.mark.parametrize("change", [
    {"model": {"name": "faster-whisper-large-v3", "hf_repo": "someone/else"}}, {"whisper_model": "tiny"},
    {"vad_enabled": False}, {"denoise_enabled": True}, {"initial_prompt": "names"}, {"alignment": "stable_ts"},
])
def test_a_setting_that_changes_the_text_still_refuses(change, tmp_path, monkeypatch):
    assert "config changed" in _reason(cp.config_fingerprint(GPU), {**GPU, **change}, tmp_path, monkeypatch)


@pytest.mark.parametrize("drop", [{"alignment"}, set()])
def test_a_part_saved_by_an_earlier_version_resumes_with_unchanged_settings(drop, tmp_path, monkeypatch):
    # The exact text that 2.6 hashed, once without and once with the filled-in default.
    old = hashlib.sha1(json.dumps({k: v for k, v in GPU.items() if k not in drop}, sort_keys=True,
                                  default=str).encode(), usedforsecurity=False).hexdigest()
    assert old != cp.config_fingerprint(GPU)
    assert _reason(old, GPU, tmp_path, monkeypatch) == ""
    assert "config changed" in _reason(old, {**GPU, "vad_enabled": False}, tmp_path, monkeypatch)
