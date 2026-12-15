"""A restored cache containing a weights name alone cannot serve Persian jobs."""

import sys
from types import SimpleNamespace

import pytest

from core import language_models as lm, optional_deps
from core.backends import nvidia_asr


@pytest.mark.parametrize("kind", ["empty", "directory"])
@pytest.mark.parametrize("name", ["model.safetensors", "pytorch_model.bin"])
def test_persian_route_requires_real_weights(tmp_path, monkeypatch, kind, name):
    snapshot = tmp_path / "snapshots" / "revision"
    snapshot.mkdir(parents=True)
    config = snapshot / "config.json"
    config.write_bytes(b"{}")
    weights = snapshot / name
    if kind == "empty":
        weights.touch()
    else:
        weights.mkdir()

    def cached(repo, name):
        path = snapshot / name
        return str(path) if path.exists() else None

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(try_to_load_from_cache=cached))
    monkeypatch.setattr(nvidia_asr, "_deps_available", lambda: True)
    monkeypatch.setattr(optional_deps, "outdated", lambda feature: [])
    assert lm.web_job_model({"transcribe_backend": "faster_whisper"}, "fa") is None
