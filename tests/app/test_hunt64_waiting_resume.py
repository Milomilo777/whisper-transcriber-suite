"""Queue two transfers and control the order of the update wait and Resume."""
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

from app.app import App
from app.services import download_service as ds
from tests.core.test_downloads_keep_user_files import _task, URL_B


def test_resume_while_next_job_owns_the_slot_keeps_first_worker_stopped(tmp_path, monkeypatch):
    first, second = _task(tmp_path), _task(tmp_path, url=URL_B)
    first.status = "running"
    app = SimpleNamespace(download_queue=[first, second], download_current=first,
                          download_events=Queue(), refresh_download_queue=Mock())
    service = app.download_service = ds.DownloadService(app)
    starts = []
    monkeypatch.setattr("core._threads.safe_thread",
                        lambda fn, args, name: starts.append(args[0]))
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    monkeypatch.setattr(ds.yt_dlp_update, "begin_download", Mock())
    monkeypatch.setattr(ds.yt_dlp_update, "end_download", Mock())

    def while_waiting(task):
        App.pause_download(app, task)
        App.resume_download(app, task)
        assert starts == [second]
        assert app.download_current is second and task.status == "waiting"

    monkeypatch.setattr(service, "maybe_update_yt_dlp", while_waiting)
    phase = Mock()
    monkeypatch.setattr(service, "_media_phase", phase)
    service._run_task(first)

    assert starts == [second]
    assert first.status == "waiting" and app.download_current is second
    assert not any(e[0] == "error" for e in app.download_events.queue)
    phase.assert_not_called()
