"""A success queued just before shutdown must survive the next launch."""
from queue import Queue
from unittest.mock import Mock

from app import app as app_module
from app.app import App
from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService
from core.history import HistoryDB
from tests.core.test_worker_lifecycle_c251b import _app


def test_exit_persists_an_already_posted_download_success(tmp_path, monkeypatch):
    monkeypatch.setattr(app_module, "live_save_before_exit", lambda app: True)
    monkeypatch.setattr(app_module, "stop_live_session", Mock())
    monkeypatch.setattr(app_module, "stop_voice_clone_worker", Mock())
    monkeypatch.setattr(app_module.messagebox, "askyesno", Mock(return_value=True))
    dl = VideoDownloadTask("https://example.org/movie", str(tmp_path), "MP4", {})
    dl.status = "running"
    dl._run_generation = 1
    path = tmp_path / "history.db"
    app = _app(
        _exit_from_tray=True, tray=None, _folder_watcher=None, history=HistoryDB(path),
        withdraw=Mock(), destroy=Mock(), _save_window_geometry=Mock(), _shutdown_server_on_exit=Mock(),
        transcription_service=Mock(), download_queue=[dl], download_current=dl, download_events=Queue(),
    )
    app.download_service = service = DownloadService(app)
    service._start_history(dl)
    movie = tmp_path / "movie.mp4"
    movie.write_bytes(b"completed")
    service._post_terminal("done_full", dl, {"status": "finished", "saved_path": str(movie)}, 1)
    # The durable record cannot depend on a final poll or exit callback.
    assert app.history.list_downloads()[0]["output_paths"] == [str(movie)]
    App.on_exit(app)
    app.destroy.assert_called_once()

    reopened = HistoryDB(path)
    try:
        reopened.mark_interrupted()
        row, = reopened.list_downloads()
        assert row["status"] == "finished"
        assert row["output_paths"] == [str(movie)]
    finally:
        reopened.close()


def test_old_generation_cannot_persist_a_late_download(tmp_path):
    dl = VideoDownloadTask("https://example.org/movie", str(tmp_path), "MP4", {})
    dl.status, dl._run_generation, dl.history_id = "running", 2, 1
    app = _app(history=Mock(), download_events=Queue())
    movie = tmp_path / "old.mp4"
    movie.write_bytes(b"completed")
    DownloadService(app)._post_terminal("done_full", dl, {"status": "finished", "saved_path": str(movie)}, 1)
    app.history.finish_download.assert_not_called()
