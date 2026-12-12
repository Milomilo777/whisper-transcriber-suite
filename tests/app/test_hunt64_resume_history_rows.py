"""One resumed download should have exactly one history row."""
from queue import Queue
from unittest.mock import Mock

from app.app import App
from app.services import download_service as ds
from core.history import HistoryDB
from tests.core.test_downloads_keep_user_files import _task
from tests.core.test_worker_lifecycle_c251b import _app


def test_resume_during_first_history_insert_does_not_orphan_a_row(tmp_path, monkeypatch):
    db = HistoryDB(tmp_path / "history.db")
    task = _task(tmp_path)
    task.status = "running"
    try:
        app = _app(download_queue=[task], download_current=task, history=db,
                   download_events=Queue(), subtitle_status_var=Mock())
        app.download_service = service = ds.DownloadService(app)
        monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
        monkeypatch.setattr(ds.yt_dlp_update, "begin_download", Mock())
        monkeypatch.setattr(ds.yt_dlp_update, "end_download", Mock())
        monkeypatch.setattr(ds.desktop_alert, "download_done", Mock())
        monkeypatch.setattr(service, "maybe_update_yt_dlp", Mock())
        monkeypatch.setattr("core._threads.safe_thread", lambda fn, args, name: fn(*args))
        insert = db.insert_download
        first_result = []

        def delayed_insert(**fields):
            if not first_result:
                # The first call has yet to return its ID to the task.
                first_result.append(insert(**fields))
                App.pause_download(app, task)
                App.resume_download(app, task)
                return first_result[0]
            return insert(**fields)

        def finish(item, run_generation):
            path = tmp_path / "talk.mp3"
            path.write_bytes(b"audio")
            result = {"status": "finished", "saved_path": str(path)}
            service._post_terminal("done_full", item, result, run_generation)

        monkeypatch.setattr(db, "insert_download", delayed_insert)
        monkeypatch.setattr(service, "_media_phase", finish)
        service._run_task(task)
        service.poll()
        assert task.status == "finished"
        assert task.history_id == first_result[0]
        db.mark_interrupted()
        assert [row["status"] for row in db.list_downloads()] == ["finished"]
    finally:
        db.close()
