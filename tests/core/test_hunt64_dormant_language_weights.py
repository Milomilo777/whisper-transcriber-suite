"""Normalizing a dormant one-language slug must also retire its weights path."""

import pytest

from core import config, hub, language_models as lm, model_manager as mm


@pytest.mark.parametrize("custom", [False, True])
def test_switch_back_never_pairs_general_whisper_with_kotoba_weights(tmp_path, custom):
    japanese = lm.LANGUAGE_MODELS["ja"]
    cfg = {
        "hub_folder": str(tmp_path),
        "transcribe_backend": "faster_whisper",
        "whisper_model": japanese.model,
        "model": mm.catalog_resolve_entry({}, japanese.model),
    }
    config._apply_runtime_fallbacks(cfg)
    kotoba = hub.model_folder_for(tmp_path, cfg["model"]["name"])
    kotoba.mkdir()
    (kotoba / "model.bin").write_bytes(b"Japanese weights")
    assert cfg["model_path"] == str(kotoba)
    if custom:
        moved = tmp_path / "custom"
        kotoba.rename(moved)
        cfg["model_path"] = str(moved)

    cfg["transcribe_backend"] = "nvidia_asr"
    german = lm.LANGUAGE_MODELS["de"]
    assert lm.suggestion(cfg, "de") == ("offer", german)
    lm.apply_language_model(cfg, german)
    assert lm.suggestion(cfg, None) == ("leave", german)
    lm.restore_previous(cfg)
    assert cfg["transcribe_backend"] == "nvidia_asr"
    cfg["model_path"] = config._persistable_model_path(cfg)
    cfg["transcribe_backend"] = "faster_whisper"
    config._apply_runtime_fallbacks(cfg)

    assert cfg["whisper_model"] == mm.DEFAULT_MODEL_SLUG
    assert lm.active(cfg) is None
    assert cfg["model_path"] == str(hub.model_folder_for(tmp_path, cfg["model"]["name"]))
