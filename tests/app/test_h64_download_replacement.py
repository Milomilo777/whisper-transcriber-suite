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
