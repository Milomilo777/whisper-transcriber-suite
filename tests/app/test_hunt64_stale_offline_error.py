"""Drain an offline error only after a fresh online generation owns the slot."""
from queue import Queue
from unittest.mock import Mock

from app.app import App
from app.services import download_service as ds
from tests.core.test_downloads_keep_user_files import URL_B, _task
from tests.core.test_worker_lifecycle_c251b import _app


def test_old_offline_refusal_cannot_fail_a_running_resume(tmp_path, monkeypatch):
    first, second = _task(tmp_path), _task(tmp_path, url=URL_B)
    first.status = "running"
    app = _app(download_queue=[first], download_current=first,
               download_events=Queue(), subtitle_status_var=Mock())
    service = app.download_service = ds.DownloadService(app)
    launches = []
    monkeypatch.setattr("core._threads.safe_thread",
                        lambda fn, args, name: launches.append((fn, args)))
    offline = Mock(return_value=False)
    monkeypatch.setattr(ds.offline, "is_offline", offline)
    monkeypatch.setattr(ds.yt_dlp_update, "begin_download", Mock())
    monkeypatch.setattr(ds.yt_dlp_update, "end_download", Mock())
    monkeypatch.setattr(service, "maybe_update_yt_dlp", lambda item: setattr(offline, "return_value", True))
    service._run_task(first)
    assert any(ev[0] == "error" for ev in app.download_events.queue)
    generation = first._run_generation
    App.pause_download(app, first)
    offline.return_value = False
    monkeypatch.setattr(service, "maybe_update_yt_dlp", Mock())
    App.resume_download(app, first)
    resume, args = launches.pop()
    app.download_queue.append(second)
    observed = []

    def while_transferring(task, run_generation):
        service.poll()
        observed.append((run_generation, task.status, app.download_current is task))

    monkeypatch.setattr(service, "_media_phase", while_transferring)
    resume(*args)
    assert observed == [(generation + 1, "running", True)]
    assert not launches and second.status == "waiting"
