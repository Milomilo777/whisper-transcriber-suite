"""A task paused during the updater wait has already started a history row."""
from queue import Queue
from unittest.mock import Mock

import pytest

from app.app import App
from app.services import download_service as ds
from core.history import HistoryDB
from tests.core.test_downloads_keep_user_files import _task
from tests.core.test_worker_lifecycle_c251b import _app


@pytest.mark.parametrize("captions", [False, True])
def test_prelaunch_pause_reaches_history(tmp_path, monkeypatch, captions):
    task = _task(tmp_path)
    task.caption_only = captions
    task.status = "running"
    db = HistoryDB(tmp_path / "history.db")
    try:
        app = _app(download_queue=[task], download_current=task, history=db,
                   download_events=Queue(), subtitle_status_var=Mock())
        app.download_service = service = ds.DownloadService(app)
        monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
        monkeypatch.setattr(ds.yt_dlp_update, "begin_download", Mock())
        monkeypatch.setattr(ds.yt_dlp_update, "end_download", Mock())
        monkeypatch.setattr(service, "maybe_update_yt_dlp", lambda item: App.pause_download(app, item))
        phase = Mock()
        monkeypatch.setattr(service, "_media_phase", phase)

        service._run_task(task)
        service.poll()

        phase.assert_not_called()
        assert task.status == "paused" and app.download_current is None
        row, = db.list_downloads()
        assert row["status"] == "paused"
    finally:
        db.close()
