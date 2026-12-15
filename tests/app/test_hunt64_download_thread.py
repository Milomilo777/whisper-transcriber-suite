"""No download worker exists to send a terminal event if startup fails."""
from unittest.mock import Mock

from app.app import App
from app.domain.tasks import VideoDownloadTask
from app.services.download_service import DownloadService
from tests.core.test_worker_lifecycle_c251b import _app


def test_release_download_slot_if_thread_start_fails(monkeypatch, tmp_path):
    first, second = [
        VideoDownloadTask(f"https://example.org/{i}", str(tmp_path), "MP4", {})
        for i in range(2)
    ]
    app = _app(download_queue=[first, second], download_current=None, _loop_errors={}, loop=Mock(),
               transcription_service=Mock(), _log_loop_error=Mock())
    app.download_service = DownloadService(app)
    launch = Mock(side_effect=[RuntimeError("can't start new thread"), None])
    monkeypatch.setattr("core._threads.safe_thread", launch)

    App.loop(app)
    assert launch.called
    App.cancel_download(app, first)
    App.loop(app)

    assert app.download_current is second
    assert second.status == "running"
