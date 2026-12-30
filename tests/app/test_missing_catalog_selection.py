"""Losing a catalog entry should not turn a prompt edit into a model change."""

from unittest.mock import Mock

from app.dialogs import advanced
from tests.core.test_advanced_simplified import _V, _base_cfg, _fake_app, _fake_dialog


def test_missing_selection_survives_an_unrelated_advanced_save(tmp_path, monkeypatch):
    cfg = dict(_base_cfg(), whisper_model="former-pick", model_catalog={},
               model={"name": "former-multilingual", "hf_repo": "example/former"},
               model_path=str(tmp_path))
    dialog = _fake_dialog(
        _fake_app(cfg), _store=False, _selected_backend=lambda: "faster_whisper",
        _whisper_model=_V(cfg["whisper_model"]), _initial_prompt=_V("updated"),
        _model_downloaded=lambda slug: False, _hub_folder_display=_V(str(tmp_path)),
        _model_picker_disabled_reason=Mock(), _show_model_info=Mock(), _download_selected_model=Mock(),
        _change_model_folder=Mock(), _open_model_folder=Mock(), _download_whisper_cpp_model=Mock(),
        _open_hardware_wizard=Mock(), _move_storage=Mock(), _storage_display=_V("Default"),
        _use_default_storage=Mock(), _try_graphics=Mock(),
    )
    for helper in ("ttk", "section_labelframe", "bind_tooltip", "help_icon", "engine_options", "_more_options"):
        monkeypatch.setattr(advanced, helper, Mock())
    advanced.engine_options.return_value = []
    monkeypatch.setattr(advanced.tk, "StringVar", _V)
    monkeypatch.setattr(advanced.tk, "BooleanVar", _V)
    monkeypatch.setattr(advanced, "save_config", lambda settings: None)

    advanced.AdvancedDialog._build_engine_section(dialog, Mock())
    advanced.AdvancedDialog._save_and_close(dialog)

    assert cfg["initial_prompt"] == "updated"
    assert (cfg["whisper_model"], cfg["model_path"]) == ("former-pick", str(tmp_path))
