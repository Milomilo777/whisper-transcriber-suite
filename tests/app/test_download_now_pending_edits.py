"""Keep unsaved work accessible when starting a model download."""

from tkinter import messagebox
from unittest.mock import Mock

from app.dialogs import advanced
from core import config
from core.backends.availability import VALUE_TO_LABEL
from tests.core.test_advanced_simplified import _V, _fake_app, _fake_dialog


def test_download_does_not_discard_the_local_engine_and_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    settings = config.load_config(fetch_online=False)
    settings.update(transcribe_backend="google_cloud_stt", initial_prompt="prior text")
    config.save_config(settings)
    app = _fake_app(settings)
    app.after = Mock()
    dialog = _fake_dialog(
        app, _backend_display=_V(VALUE_TO_LABEL["faster_whisper"]),
        _model_display=_V("Medium"), _model_label_to_slug={"Medium": "medium"},
        _model_downloaded=lambda slug: False, _initial_prompt=_V("new terms"),
        grab_release=Mock(), destroy=Mock(),
    )
    monkeypatch.setattr(messagebox, "askyesno", lambda *a, **k: False)

    advanced.AdvancedDialog._download_selected_model(dialog)

    if dialog.destroy.called:
        saved = config.load_config(fetch_online=False)
        assert (saved["transcribe_backend"], saved["initial_prompt"]) == ("faster_whisper", "new terms")
    assert dialog.destroy.called
    app.after.assert_called_once()


def test_save_and_download_is_disabled_for_installed_model():
    dialog = _fake_dialog(
        _fake_app({}), _model_combo=Mock(), _download_button=Mock(),
        _selected_backend=lambda: "faster_whisper", _model_downloaded=lambda slug: True,
    )
    advanced.AdvancedDialog._sync_model_picker_engine_state(dialog)
    dialog._download_button.configure.assert_called_once_with(state="disabled")


def test_explicit_local_download_survives_another_windows_cloud_pick(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    cfg = config.load_config(fetch_online=False)
    cfg["transcribe_backend"] = "faster_whisper"
    config.save_config(cfg)
    other = config.load_config(fetch_online=False)
    other["transcribe_backend"] = "cloud_stt"
    config.save_config(other)
    app = _fake_app(cfg)
    app.after = Mock()
    app.transcription_service.restart_when_idle = Mock()
    dialog = _fake_dialog(
        app, _backend_display=_V(VALUE_TO_LABEL["faster_whisper"]),
        _model_display=_V("Medium"), _model_label_to_slug={"Medium": "medium"},
        _model_downloaded=lambda slug: False, grab_release=Mock(), destroy=Mock(),
    )
    advanced.AdvancedDialog._download_selected_model(dialog)
    saved = config.load_config(fetch_online=False)
    assert saved["transcribe_backend"] == "faster_whisper"
    assert saved["whisper_model"] == "medium"
    app.after.assert_called_once()


def test_offline_save_precedes_restart_and_suppresses_download(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    cfg = config.load_config(fetch_online=False)
    cfg["work_offline"] = False
    app = _fake_app(cfg)
    app.transcription_service.restart_when_idle = Mock()
    app.after = Mock()
    events = []
    app._sync_offline_menu = lambda: events.append(("offline", cfg["work_offline"]))
    dialog = _fake_dialog(
        app, _model_display=_V("Medium"), _model_label_to_slug={"Medium": "medium"},
        _model_downloaded=lambda slug: False, _work_offline=_V(True),
        _ui_language_display=_V("Deutsch"), _ui_language_value=lambda name: "de",
        _notify_ui_language_restart=lambda value: events.append(("restart", value)),
        grab_release=Mock(), destroy=Mock(),
    )
    advanced.AdvancedDialog._download_selected_model(dialog)
    assert events == [("offline", True), ("restart", "de")]
    app.after.assert_not_called()
    assert config.load_config(fetch_online=False)["work_offline"]
