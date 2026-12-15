"""A link sent to Transcribe must not opt in an unrelated download already under way."""

from unittest.mock import Mock

from app import app as main
from app.services import download_service as dl
from tests.app.test_link_handoff import URL, _Var, _transcribe_tab_app


def test_second_link_does_not_transcribe_first_download(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "save_config", lambda cfg: None)
    monkeypatch.setattr(dl, "save_config", lambda cfg: None)
    monkeypatch.setattr(dl.offline, "is_offline", lambda: False)
    monkeypatch.setattr(dl.desktop_alert, "download_done", Mock())
    app = _transcribe_tab_app()
    app.ensure_online = lambda reason: True
    app.download_url_var.set("https://example.invalid/first.mp3")
    app.download_folder_var = _Var(str(tmp_path))
    app.download_mode_var = _Var("Audio")
    app.audio_format_var = _Var("Best audio")
    app.video_format_var = _Var()
    app.output_format_var = _Var("mp3")
    app.audio_format_map = {"Best audio": {"kind": "best_audio"}}
    app.video_format_map = {}
    app.current_video_title = "First"
    app.current_video_language = ""
    app.download_subtitles_var = _Var(False)
    app.subtitle_lang_var = _Var("Automatic")
    app.download_queue = []
    app.refresh_download_queue = Mock()
    app.enqueue_transcription_from_download = Mock()
    service = dl.DownloadService(app)
    service._refused_store_policy = Mock(return_value=False)
    service.process_queue = Mock()
    assert not app.auto_transcribe_var.get()
    service.enqueue_from_form()
    first, = app.download_queue
    assert first.auto_transcribe is False
    app.download_current = first
    first.status = "running"

    # The second link has not even finished looking up formats.
    main.App.add(app)
    assert app.pending_link_start == URL and first.url != URL
    saved = tmp_path / "first.mp3"
    saved.write_bytes(b"first")
    service._finish(first, "finished", str(saved))

    app.enqueue_transcription_from_download.assert_not_called()
    assert first.status == "finished"
    app.download_service = service
    main.App._rerun_download(app, first)
    assert app.download_queue[-1].auto_transcribe is False
