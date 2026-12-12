"""Readiness and first-run gating must check the folder that the worker opens."""

import sys
from types import SimpleNamespace

from app.app import App
from core import hub, model_manager as mm
from core.backends import availability


def test_hub_copy_does_not_mask_missing_explicit_model(tmp_path, monkeypatch):
    custom = tmp_path / "custom"
    custom.mkdir()
    model = mm.MODEL_REGISTRY["small"].copy()
    cached = hub.model_folder_for(tmp_path, model["name"])
    cached.mkdir()
    (cached / "model.bin").write_bytes(b"cached")
    cfg = {
        "transcribe_backend": "faster_whisper",
        "model": model,
        "whisper_model": "small",
        "model_path": str(custom),
        "hub_folder": str(tmp_path),
    }
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace())
    assert not hub.model_weights_present(cfg["model_path"])
    deep = availability.engine_status("faster_whisper", cfg, deep=True)
    present = App._model_bytes_present(SimpleNamespace(app_config=cfg))
    assert (deep.ready, present) == (False, False)
    assert mm.model_downloaded(cfg, "small")  # The hub inventory is still accurate.
    assert not mm.selected_model_downloaded(cfg)
    (custom / "model.bin").write_bytes(b"custom")
    (cached / "model.bin").unlink()
    assert mm.selected_model_downloaded(cfg)
    assert not mm.model_downloaded(cfg, "small")
