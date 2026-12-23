"""Download request recovery, driven through the real Tk callbacks without a root."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.domain.tasks import VideoDownloadTask
from tests.core.test_enqueue_after_download_async import _FakeAfter, _FakeApp, _FakeService


@pytest.mark.parametrize("repair", [True, False])
def test_missing_model_then_setup_once(tmp_path, repair):
    path = tmp_path / "گفت‌وگو.mp4"
    path.write_bytes(b"saved")
    svc = _FakeService()
    app = _FakeApp(svc, _FakeAfter())
    app.model_setup_running = False
    app.app_config = {"model_path": str(tmp_path / "offline" / "tiny")}
    row = VideoDownloadTask("https://example.org/a", str(tmp_path), "MP4", {})
    row.saved_path = str(path)
    row.status = "transcribing"
    app.download_queue = [row]
    App.enqueue_transcription_from_download(app, str(path), "fa", row)
    svc._active = False
    app.model_setup_running = True
    app.after.pump()
    assert row.status == "transcribing" and not app.queue
    app.model_setup_running = False
    App._settle_model_requests(app, repair)
    App._settle_model_requests(app, repair)
    svc._ready = True
    app.after.pump()
    assert [t.file_path for t in app.queue] == ([str(path)] if repair else [])
    assert svc.spawns == (2 if repair else 1)
    if not repair:
        assert row.transcript_error == "model"


@pytest.mark.parametrize("status", ["waiting", "cancelled", "error"])
def test_release_is_actionable(status):
    row = VideoDownloadTask("link", ".", "mp4", {})
    row.status = "transcribing"
    task = SimpleNamespace(status=status, source_download=row)
    App._release_waiting_download(SimpleNamespace(refresh_download_queue=Mock()), task)
    assert row.transcript_error and row.end_time
    assert task.source_download is None


def test_dead_process_before_startup_error(tmp_path):
    path = tmp_path / "talk.mp4"
    path.write_bytes(b"file")
    app = _FakeApp(_FakeService(), _FakeAfter())
    row = VideoDownloadTask("link", ".", "mp4", {})
    row.status = "transcribing"
    app.download_queue = [row]
    app.workers = [{"process": SimpleNamespace(poll=lambda: 1), "ready": False}]
    App.enqueue_transcription_from_download(app, str(path), "en", row)
    app.transcription_service._active = False
    app.after.pump()
    assert row.status == "transcribing"
    app.workers.clear()
    App._settle_model_requests(app, True)
    app.transcription_service._ready = True
    app.after.pump()
    assert len(app.queue) == 1


def test_json_transcript_opens_without_running_again(tmp_path):
    row = VideoDownloadTask("link", ".", "mp4", {})
    row.status = "finished"
    path = tmp_path / "talk.json"
    path.write_text("[]")
    row.transcript_paths = [str(path)]
    app = Mock()
    app._selected_downloads.return_value = [row]
    App._download_action_open_transcript(app)
    app.open_transcript_viewer_for.assert_called_once()
    app.enqueue_transcription_from_download.assert_not_called()


def test_open_action_does_not_turn_into_speech(tmp_path, monkeypatch):
    row = VideoDownloadTask("link", ".", "mp4", {})
    row.status = "finished"
    path = tmp_path / "talk.mp4"
    path.write_bytes(b"saved")
    row.saved_path = str(path)
    row.transcript_paths = [str(path.with_suffix(".txt"))]
    app = Mock()
    app._speech_action_row = None
    app._selected_downloads.return_value = [row]
    monkeypatch.setattr("app.app.messagebox.showinfo", Mock())
    App._download_action_open_transcript(app)
    app.enqueue_transcription_from_download.assert_not_called()
    app._speech_action_row = row
    App._download_action_open_transcript(app)
    app.enqueue_transcription_from_download.assert_called_once()


@pytest.mark.parametrize("mixed", [False, True])
def test_retry_failure_does_not_prompt_forever(mixed):
    from app.services.transcription_service import TranscriptionService
    from tests.core.test_worker_lifecycle_c251b import _app

    row = VideoDownloadTask("link", ".", "mp4", {})
    row.model_retried = True
    row.model_continuation = Mock()
    app = _app(model_setup_running=False, download_queue=[row])
    app.ensure_model_with_modal = Mock()
    app._ask_model_download = lambda: True
    retry = row.model_continuation
    first = VideoDownloadTask("other", ".", "mp4", {})
    first.model_continuation = Mock()
    first_resume = first.model_continuation
    if mixed:
        app.download_queue.append(first)
    app._settle_model_requests = App._settle_model_requests.__get__(app)
    app.after = lambda ms, fn: fn() if ms == 0 else None
    app.workers.append({"id": 1, "process": SimpleNamespace(
        pid=111, poll=lambda: None, wait=lambda **kw: 0)})
    app.worker_events.put({"event": "startup_error", "message": "model missing",
                           "_worker_id": 1, "_pid": 111})
    TranscriptionService(app).poll()
    assert app.ensure_model_with_modal.call_count == int(mixed)
    app._settle_model_requests(True)
    retry.assert_called_once_with(False)
    if mixed:
        first_resume.assert_called_once_with(True)
