"""Refuse mistyped timecodes even if the caption dialog is suppressed."""
from unittest.mock import Mock

from app.services import download_service as ds
from tests.app.test_link_handoff import _Var
from tests.core.test_download_timecode_submission import _enqueue_app


def test_bad_bound_is_checked_before_remembered_caption_choice(tmp_path, monkeypatch):
    app, _ = _enqueue_app("0:00:00", "1;30")
    app.download_folder_var.set(str(tmp_path))
    app.auto_transcribe_var = _Var(True)
    app.app_config.update(auto_transcribe_after_download=True, download_caption_choice="captions")
    app.current_video_language = "en"
    app.current_video_caption_langs = {"en": "manual"}
    app.subtitle_lang_var.set("Automatic")
    warn = Mock()
    monkeypatch.setattr("tkinter.messagebox.showwarning", warn)
    monkeypatch.setattr(ds, "save_config", Mock())
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    service = ds.DownloadService(app)
    monkeypatch.setattr(service, "process_queue", Mock())

    service.enqueue_from_form()

    assert app.download_queue == []
    warn.assert_called_once()
    assert warn.call_args.args[0] == "Invalid time range"
