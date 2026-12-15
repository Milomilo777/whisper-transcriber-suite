"""A derived model location must follow the hub even across a language switch."""

import pytest

from core import config, hub, language_models as lm, model_manager as mm


@pytest.mark.parametrize("custom", [False, True])
def test_switch_back_after_hub_change_preserves_only_real_overrides(tmp_path, custom):
    old_hub, new_hub = tmp_path / "old", tmp_path / "new"
    model = mm.MODEL_REGISTRY["small"].copy()
    original = tmp_path / "custom" if custom else hub.model_folder_for(old_hub, model["name"])
    cfg = {
        "transcribe_backend": "faster_whisper",
        "whisper_model": "small",
        "model": model,
        "hub_folder": str(old_hub),
        "model_path": str(original),
    }
    assert bool(config._persistable_model_path(cfg)) == custom
    row = lm.for_language("ja")
    assert row is not None
    lm.apply_language_model(cfg, row)

    # HubSetupDialog rewrites the path for the currently selected language model.
    cfg["hub_folder"] = str(new_hub)
    cfg["model_path"] = str(hub.model_folder_for(new_hub, cfg["model"]["name"]))
    lm.restore_previous(cfg)

    assert cfg["whisper_model"] == "small"
    assert config._persistable_model_path(cfg) == (str(original) if custom else "")
