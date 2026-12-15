"""Cancelling a subtitled-video job should have one History outcome across tabs."""

from unittest.mock import Mock

import pytest

from app import app as main
from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService
from core.history import HistoryDB


@pytest.mark.parametrize("tab", ["queue", "download", "loading", "refresh_failure"])
def test_cancel_subtitled_video_with_waiting_transcription(tmp_path, monkeypatch, tab):
    media = tmp_path / "film.mp4"
    media.write_bytes(b"downloaded video")
    app = main.App.__new__(main.App)
    app.app_config = {}
    app.log = app.refresh = app.refresh_download_queue = Mock()
    app._warn_english_only = Mock()
    pending = []
    app._when_worker_ready = lambda ready, **kw: pending.append(ready)
    app.transcription_service = Mock()
    app.transcription_service.send_control.return_value = False
    monkeypatch.setattr(main.desktop_alert, "job_ended", Mock())
    app.chime_on_complete_var = None
    app.queue = []
    job = VideoDownloadTask(
        "https://example.invalid/film", str(tmp_path), "Video", {}, make_subbed_video=True,
    )
    app.download_queue = [job]
    app.download_current = job
    service = app.download_service = DownloadService(app)
    service.process_queue = Mock()
    service._subbed_without_video = Mock(return_value="")
    db = app.history = HistoryDB(tmp_path / "history.db")
    try:
        job.history_id = db.insert_download(job.url)
        service._finish(job, "finished", str(media))
        if tab == "loading":
            app.cancel_download(job)
            pending.pop()()
            assert not app.queue
        else:
            pending.pop()()
            waiting, = app.queue
            assert job.status == "transcribing" and waiting.status == "waiting"
            if tab == "queue":
                app.cancel(waiting)
            else:
                if tab == "refresh_failure":
                    app.refresh_download_queue = Mock(side_effect=[RuntimeError("refresh failed"), None])
                app.cancel_download(job)
                assert job.transcription_task is None and waiting.source_download is None
            assert waiting.status == "cancelled"
        assert job.status == "cancelled"
        row, = db.list_downloads()
        assert row["output_paths"] == [str(media)] and media.exists()
        assert row["status"] == "cancelled"
    finally:
        db.close()
