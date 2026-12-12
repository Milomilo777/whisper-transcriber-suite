"""Model-dependent guidance must match the job the queue will actually run."""
from types import SimpleNamespace
from unittest.mock import Mock

from app import app as ui
from app.dialogs import english_only_model
from core import media_audio, model_manager
from core.task import TranscriptionTask
from tests.core.test_presets_accuracy import _Var


def test_locate_checks_the_original_language_against_the_current_model(
    tmp_path, monkeypatch, run_batch_checks_inline,
):
    failed = TranscriptionTask(str(tmp_path / "absent.wav"))
    failed.language, failed.status = "fr", "error"
    replacement = tmp_path / "restored.wav"
    replacement.touch()
    app = run_batch_checks_inline(ui.App.__new__(ui.App))
    app.queue = [failed]
    app.app_config = {"whisper_model": "tiny.en", "model": model_manager.catalog_resolve_entry({}, "tiny.en"),
                      "transcribe_backend": "faster_whisper", "output_formats": ["srt"]}
    app._selected_transcribe_language = lambda: "en"
    app.transcribe_lang_var = _Var("English")
    app._ensure_transcribe_ready = Mock(return_value=True)
    app.refresh = Mock()
    app.log = Mock()
    monkeypatch.setattr(media_audio, "_probe", lambda *a: {"streams": [{}], "format": {"duration": "60"}})
    monkeypatch.setattr(ui.filedialog, "askopenfilename", lambda **kw: str(replacement))
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: True)
    ask = Mock(return_value=english_only_model.CHOICE_CANCEL)
    monkeypatch.setattr(english_only_model, "ask_english_only", ask)
    # The normal interactive model check rejects this combination on Cancel.
    assert not app._confirm_english_only_model(language_override=failed.language)
    ask.reset_mock()
    app._locate_task_file(failed)
    assert app.queue == [failed], [(t.status, t.language, app.app_config["whisper_model"]) for t in app.queue]
    ask.assert_called_once()
    app._ensure_transcribe_ready.assert_not_called()


def test_reruns_check_saved_languages_before_loading(monkeypatch):
    app = ui.App.__new__(ui.App)
    app.app_config = {"whisper_model": "tiny.en"}
    app.log = Mock()
    app.transcription_service = SimpleNamespace(ensure_worker_ready=Mock(return_value=True))
    task = TranscriptionTask("talk.wav")
    task.languages = ("en", "fr")
    app.queue = [task]
    ask = Mock(return_value=english_only_model.CHOICE_CANCEL)
    monkeypatch.setattr(english_only_model, "ask_english_only", ask)
    monkeypatch.setattr(model_manager, "model_downloaded", lambda *a: True)
    app._rerun_task(task)
    app._bulk_rerun([task])
    assert ask.call_count == 2
    app.transcription_service.ensure_worker_ready.assert_not_called()
    assert app.queue == [task]
