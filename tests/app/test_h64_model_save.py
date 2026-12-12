"""A worker launched from the old profile cannot honor a failed model switch."""

from unittest.mock import Mock

from app import app as main
from app.dialogs import english_only_model as dialog
from core import model_manager
from core.backends import availability, mlx_whisper_be
from tests.app.test_transcribe_english_only import _Var, fake  # noqa: F401


def _failed_save(app, monkeypatch):
    save = Mock(side_effect=OSError("Cannot replace the settings file"))
    monkeypatch.setattr(main, "save_config", save)
    app._confirm_backend_switch = Mock(return_value=True)
    app.transcription_service = Mock()
    return save


def test_failed_multilingual_switch_does_not_approve_non_english_job(fake, monkeypatch):
    save = _failed_save(fake, monkeypatch)
    monkeypatch.setattr(model_manager, "model_downloaded", lambda *a: True)
    fake._on_model_selected = main.App._on_model_selected.__get__(fake)
    fake._refresh_model_status = fake._sync_translate_option = Mock()
    fake._refresh_language_model_hint = fake._refresh_accuracy_row = Mock()
    fake.answer = dialog.CHOICE_SWITCH
    approved = fake._confirm_english_only_model()

    assert fake.prompts[0].alternative == "tiny"
    save.assert_called_once()
    assert not approved, "The next worker will still read tiny.en from disk"
    assert fake.app_config == {"whisper_model": "tiny.en"}
    assert fake.transcribe_model_var.get() == "Tiny EN"
    fake.transcription_service.stop_all.assert_not_called()


def test_failed_engine_save_does_not_announce_a_successful_switch(fake, monkeypatch):
    save = _failed_save(fake, monkeypatch)
    monkeypatch.setattr(mlx_whisper_be, "is_apple_silicon", lambda: False)
    fake.app_config["transcribe_backend"] = "whisper_cpp"
    fake.transcribe_engine_var = _Var(availability.VALUE_TO_LABEL["faster_whisper"])
    fake._refresh_network_log_window = fake._refresh_engine_status = Mock()
    fake._sync_model_picker_for_engine = fake._refresh_engine_picker_labels = Mock()
    main.App._on_engine_selected(fake)

    save.assert_called_once()
    assert not any("It will be used on the next transcription" in line for line in fake.logged)
    assert fake.app_config["transcribe_backend"] == "whisper_cpp"
    assert fake.transcribe_engine_var.get() == availability.VALUE_TO_LABEL["whisper_cpp"]
    fake.transcription_service.stop_all.assert_not_called()
