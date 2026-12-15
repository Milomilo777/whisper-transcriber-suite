"""The 2.5.1 language switch saved resolved paths without their hub."""
import copy
import json

import pytest

from core import config, hub, language_models as lm, model_manager as mm


@pytest.mark.parametrize("custom", [False, True])
def test_startup_hint_migrates_only_previous_hub_path(tmp_path, custom):
    old, new = tmp_path / "old", tmp_path / "new"
    model = mm.MODEL_REGISTRY["small"].copy()
    path = hub.model_folder_for(tmp_path / "explicit" if custom else old, model["name"])
    previous = {"whisper_model": "small", "model": model, "model_path": str(path)}
    row = lm.LANGUAGE_MODELS["ja"]
    data = {"transcribe_backend": row.engine, "whisper_model": row.model,
            "hub_folder": str(old), lm.PREVIOUS_KEY: previous}
    cfg = config.LoadedConfig(data, copy.deepcopy(data))
    assert lm.suggestions(cfg, None) == [("leave", row)]
    assert previous["model_path"] == str(path)
    assert cfg._config_baseline == data

    cfg["hub_folder"] = str(new)
    lm.restore_previous(cfg)
    config._apply_runtime_fallbacks(cfg)
    expected = path if custom else hub.model_folder_for(new, model["name"])
    assert cfg["model_path"] == str(expected)


@pytest.mark.parametrize("already_moved", [False, True])
def test_switch_back_after_saving_new_hub_and_restarting(tmp_path, monkeypatch, already_moved):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    settings = tmp_path / "config.json"
    monkeypatch.setattr(config, "config_path", lambda: str(settings))
    old, new = tmp_path / "old", tmp_path / "new"
    model = mm.MODEL_REGISTRY["small"].copy()
    path = hub.model_folder_for(old, model["name"])
    row = lm.LANGUAGE_MODELS["ja"]
    settings.write_text(json.dumps({
        "transcribe_backend": row.engine, "whisper_model": row.model,
        "model": mm.MODEL_REGISTRY[row.model],
        "hub_folder": str(new if already_moved else old),
        lm.PREVIOUS_KEY: {"whisper_model": "small", "model": model, "model_path": str(path)},
    }), encoding="utf-8")
    cfg = config.load_config(fetch_online=False)
    assert lm.suggestions(cfg, None) == [("leave", row)]
    cfg["hub_folder"] = str(new)
    config.save_config(cfg)
    restarted = config.load_config(fetch_online=False)
    lm.suggestions(restarted, None)
    lm.restore_previous(restarted)
    config._apply_runtime_fallbacks(restarted)
    # A path outside the hub at first launch is indistinguishable from a
    # custom override, even when it has the standard model directory name.
    assert restarted["model_path"] == str(path if already_moved else hub.model_folder_for(new, model["name"]))
