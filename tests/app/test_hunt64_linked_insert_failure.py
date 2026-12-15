"""A failed dispatch must also end the linked subtitled-video job."""
import sqlite3
from unittest.mock import Mock

from app.app import App
from app.domain.tasks import TranscriptionTask, VideoDownloadTask
from app.services import transcription_service as ts
from tests.core.test_worker_lifecycle_c251b import _Alive, _app


def test_insert_retry_exhaustion_closes_the_download(tmp_path, monkeypatch):
    media = tmp_path / "talk.mp4"
    media.write_bytes(b"downloaded")
    dl = VideoDownloadTask("https://example.org/talk", str(tmp_path), "MP4", {}, make_subbed_video=True)
    dl.saved_path = str(media)
    dl.status = "transcribing"
    task = TranscriptionTask(str(media))
    task.source_download = dl
    dl.transcription_task = task
    app = _app(queue=[task], download_queue=[dl], history=Mock(), parallel_workers=1)
    app.history.insert_transcription.side_effect = sqlite3.OperationalError("disk is full")
    app._release_waiting_download = lambda item: App._release_waiting_download(app, item)
    app.workers.append({"id": 1, "process": _Alive(), "ready": True, "task": None})
    service = ts.TranscriptionService(app)
    monkeypatch.setattr(ts, "_MAX_HISTORY_INSERT_ATTEMPTS", 2)
    monkeypatch.setattr(ts.desktop_alert, "chain_failed", Mock())

    service.dispatch_waiting()
    assert task.status == "waiting" and dl.status == "transcribing"
    service.dispatch_waiting()
    assert task.status == "error"
    assert dl.status == "error" and dl.end_time is not None
    assert task.source_download is None and dl.transcription_task is None
    assert not App._jobs_active(app)
