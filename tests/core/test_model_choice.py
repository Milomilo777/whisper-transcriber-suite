"""``model_choice``: every place that sets a model also records how it was picked."""
from __future__ import annotations

import types
from pathlib import Path
from typing import Any

import pytest

from core import config as cfg_mod
from tests.app.test_presets_dialog import host
from tests.core.test_advanced_model_change import _advanced_fake, _fake_app
from tests.core.test_fresh_install_model import _load, isolated_config  # noqa: F401 - fixture


def test_a_new_install_is_the_default_and_an_old_config_is_unknown(isolated_config: Path) -> None:  # noqa: F811
    config = _load()
    assert config["model_choice"] == "default"
    cfg_mod.save_config(config)
    assert _load()["model_choice"] == "default"


def test_an_existing_config_stays_unknown(isolated_config: Path) -> None:  # noqa: F811
    isolated_config.write_text('{"theme": "dark", "whisper_model": "small"}', encoding="utf-8")
    assert _load()["model_choice"] == ""


@pytest.mark.parametrize(("language", "mode"), [("es", "best"), ("fa", "best")])
def test_quick_start_is_kept_through_a_save_and_a_switch_back(
    isolated_config: Path, tmp_path: Path, language: str, mode: str,  # noqa: F811
) -> None:
    from app.dialogs import quick_start as qs
    from core import language_models as lm

    config = _load()
    qs.apply_choice(config, qs.QuickStartChoice(language, mode, str(tmp_path / "out")))
    cfg_mod.save_config(config)
    saved = _load()
    assert saved["model_choice"] == "quick_start"
    if lm.active(saved) is not None:
        assert lm.restore_previous(saved)["model_choice"] == "quick_start"


def test_switching_back_to_an_unknown_choice_is_saved_as_unknown(isolated_config: Path) -> None:  # noqa: F811
    from core import language_models as lm

    isolated_config.write_text('{"theme": "dark", "whisper_model": "small"}', encoding="utf-8")
    config = _load()
    lm.apply_language_model(config, lm.LANGUAGE_MODELS["fa"])
    cfg_mod.save_config(config)
    config = _load()
    assert config["model_choice"] == "language_offer"
    lm.restore_previous(config)
    cfg_mod.save_config(config)
    assert _load()["model_choice"] == ""


@pytest.mark.parametrize(("args", "choice"), [((), "manual"), (("advisor",), "advisor")])
def test_the_transcribe_tab_pick(monkeypatch: pytest.MonkeyPatch, args: Any, choice: str) -> None:
    from app import app as app_module
    from tests.core.test_model_selector import _Svc, _Var

    monkeypatch.setattr(app_module, "save_config", lambda _c: None)
    config = {"whisper_model": "small"}
    fake = types.SimpleNamespace(
        app_config=config, transcribe_model_var=_Var("Tiny"), _transcribe_model_label_to_slug={"Tiny": "tiny"},
        transcription_service=_Svc(), _confirm_backend_switch=lambda **_k: True, log=lambda _m: None,
        _refresh_model_status=lambda: None, _sync_translate_option=lambda: None,
        _refresh_language_model_hint=lambda: None, _refresh_accuracy_row=lambda: None)
    app_module.App._on_model_selected(fake, *args)  # type: ignore[arg-type]
    assert (config["whisper_model"], config["model_choice"]) == ("tiny", choice)


@pytest.mark.parametrize(("label", "expected"), [("Medium", "manual"), ("Large", "advisor")])
def test_advanced_settings_change_it_only_with_the_model(
    monkeypatch: pytest.MonkeyPatch, label: str, expected: str,
) -> None:
    from app.dialogs import advanced as adv

    monkeypatch.setattr(adv, "save_config", lambda _c: None)
    monkeypatch.setattr(adv, "catalog_resolve_entry", lambda _c, slug: {"name": slug, "url": "u", "md5": "m"})
    config = {"whisper_model": "large-v3", "transcribe_backend": "faster_whisper", "model_choice": "advisor"}
    dialog = _advanced_fake(_fake_app(config)[0], chosen_label=label,
                            slug_map={"Medium": "medium", "Large": "large-v3"})
    adv.AdvancedDialog._save_and_close(dialog)  # type: ignore[arg-type]
    assert config["model_choice"] == expected


def test_a_preset_with_another_model_is_a_manual_pick(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.dialogs import presets

    monkeypatch.setattr(presets, "save_config", lambda _c: None)
    app = host()
    app.app_config["model_choice"] = "advisor"
    presets.apply_settings(app, {"vad_enabled": False})
    assert app.app_config["model_choice"] == "advisor"
    presets.apply_settings(app, {"whisper_model": "small"})
    assert app.app_config["model_choice"] == "manual"
