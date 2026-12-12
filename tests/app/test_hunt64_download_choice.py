"""Changing the next link's settings must leave the first link's action intact."""
from unittest.mock import Mock

import pytest

from app.app import App
from app.services import download_service as ds
from tests.app.test_link_handoff import _Var
from tests.core.test_download_timecode_submission import _enqueue_app


@pytest.mark.parametrize("requested", [False, True])
def test_download_retains_its_own_transcription_choice(tmp_path, monkeypatch, requested):
    app, _ = _enqueue_app("", "")
    app.download_folder_var.set(str(tmp_path))
    app.app_config["auto_transcribe_after_download"] = requested
    app.auto_transcribe_var = _Var(requested)
    app.current_video_language = "en"
    app.current_video_caption_langs = {"en": "manual"}
    choose = Mock(return_value=("transcribe", False))
    monkeypatch.setattr("app.dialogs.caption_choice.ask_caption_choice", choose)
    app.history = app.download_current = None
    app.update_caption_shortcut_state = Mock()
    app.enqueue_transcription_from_download = Mock()
    app.log = Mock()
    monkeypatch.setattr(ds, "save_config", Mock())
    monkeypatch.setattr("app.app.save_config", Mock())
    monkeypatch.setattr(ds.desktop_alert, "download_done", Mock())
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    service = ds.DownloadService(app)
    monkeypatch.setattr(service, "process_queue", Mock())
    service.enqueue_from_form()
    assert choose.call_count == int(requested)
    task, = app.download_queue
    task.status = "running"
    app.download_current = task

    app.auto_transcribe_var.set(not requested)
    App._save_auto_transcribe_pref(app)
    media = tmp_path / "v.mp4"
    media.write_bytes(b"first download")
    service._finish(task, "finished", saved_path=str(media))

    assert app.enqueue_transcription_from_download.call_count == int(requested)


@pytest.mark.parametrize("checked", [False, True])
def test_form_action_beats_stale_saved_preference(tmp_path, monkeypatch, checked):
    app, _ = _enqueue_app("", "")
    app.download_folder_var.set(str(tmp_path))
    app.app_config["auto_transcribe_after_download"] = not checked
    app.auto_transcribe_var = _Var(checked)
    app.current_video_language = "en"
    app.current_video_caption_langs = {"en": "manual"}

    def choose(*args, **kwargs):
        # The answer takes precedence even if the switch changes during the dialog.
        app.auto_transcribe_var.set(False)
        return "transcribe", False

    monkeypatch.setattr("app.dialogs.caption_choice.ask_caption_choice", choose)
    monkeypatch.setattr(ds, "save_config", Mock())
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    service = ds.DownloadService(app)
    monkeypatch.setattr(service, "process_queue", Mock())
    service.enqueue_from_form()
    task, = app.download_queue
    assert task.auto_transcribe is checked
