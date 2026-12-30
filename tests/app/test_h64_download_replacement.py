"""A completed download should never hand off different media at the same path."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.domain.tasks import VideoDownloadTask


@pytest.mark.parametrize("burn", [False, True])
def test_download_replaced_while_waiting_for_model(tmp_path, burn):
    media = tmp_path / "talk.mp4"
    media.write_bytes(b"downloaded talk")
    download = VideoDownloadTask(
        "https://example.invalid/talk", str(tmp_path), "Video", {},
        detected_language="en", make_subbed_video=burn,
    )
    download.saved_path = str(media)
    download.status = "transcribing"
    pending = []
    app = SimpleNamespace(
        queue=[], app_config={}, log=Mock(), refresh=Mock(), refresh_download_queue=Mock(),
        _warn_english_only=Mock(), download_service=Mock(),
        _when_worker_ready=lambda ready, **kw: pending.append(ready),
    )
    App.enqueue_transcription_from_download(app, str(media), "en", download)
    ready, = pending
    assert not app.queue
    replacement = tmp_path / "different.mp4"
    replacement.write_bytes(b"a different recording")
    replacement.replace(media)
    ready()

    assert not app.queue, "The queued file now contains an unrelated recording"
    assert download.status != "transcribing"
    assert media.read_bytes() == b"a different recording"


def test_changed_download_is_rejected_before_dispatch(tmp_path, monkeypatch):
    from app.services import transcription_service
    from app.services.transcription_service import TranscriptionService

    from core import media_audio

    # Force the background reader to begin only after the replacement.
    pending = []
    monkeypatch.setattr(media_audio, "start_recording_samples", pending.append)
    message = "The selected file changed. Choose it again."
    monkeypatch.setattr(transcription_service, "_", lambda text, **kw: "translated " + text)
    media = tmp_path / "talk.mp4"
    media.write_bytes(b"original")
    download = VideoDownloadTask("https://example.invalid/talk", str(tmp_path), "Video", {})
    download.saved_path = str(media)
    download.status = "transcribing"
    worker = dict(process=Mock(poll=lambda: None), ready=True, task=None)
    app = SimpleNamespace(
        queue=[], workers=[worker], app_config={}, log=Mock(), refresh=Mock(),
        refresh_download_queue=Mock(), _warn_english_only=Mock(),
        _when_worker_ready=lambda ready, **kw: ready(),
    )
    app._release_waiting_download = App._release_waiting_download.__get__(app)
    App.enqueue_transcription_from_download(app, str(media), "en", download)
    queued, = app.queue
    media.write_bytes(b"another recording")
    media_audio._observe_recordings(pending.pop())
    service = TranscriptionService(app)
    service._dispatch_command_async = Mock()
    service.dispatch_waiting()
    service._dispatch_command_async.assert_not_called()
    assert queued.status == "error" and download.status == "finished"
    assert queued.error_reason == "translated " + message
    assert transcription_service.failure_reason(str(media), message) == queued.error_reason


def test_sample_before_append_still_identifies_growth(tmp_path):
    from core import media_audio
    from core.task import TranscriptionTask, source_growing

    media = tmp_path / "录音.mp4"
    media.write_bytes(b"first")
    queued = TranscriptionTask(str(media))
    queued.source_identity = media_audio.repair_identity(media)
    media_audio._observe_recordings([queued])
    with media.open("ab") as stream:
        stream.write(b"second")
    assert source_growing(queued)
