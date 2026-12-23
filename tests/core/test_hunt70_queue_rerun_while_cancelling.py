"""A Re-run pressed before the worker answered a Cancel takes the download row over."""

from __future__ import annotations

import pytest

from app import app as ui
from app.domain.tasks import VideoDownloadTask
from core.task import TranscriptionTask
from tests.core.test_worker_lifecycle_c251b import _app


@pytest.mark.parametrize("subtitled", [False, True])
def test_rerun_between_cancel_and_reply_reattaches_the_download_row(tmp_path, subtitled):
    media = tmp_path / "video.mp4"
    media.write_bytes(b"media")
    row = VideoDownloadTask("https://example.org/v", str(tmp_path), "Best", "best")
    row.history_id, row.status, row.saved_path = 7, "transcribing", str(media)
    row.make_subbed_video = subtitled
    old = TranscriptionTask(str(media))
    old.download_id, old.source_download = 7, row
    # What App.cancel leaves until the worker's "done" arrives.
    old.cancelled, old.status = True, "cancelled"
    row.transcription_task = old
    app = _app(download_queue=[row], refresh_download_queue=lambda: None)
    app.queue.append(old)
    new = TranscriptionTask(str(media))
    new.download_id = 7

    ui._queue_approved(app, new)

    if subtitled:  # the burn belongs to the cancelled job, as after the reply
        assert row.transcription_task is old and getattr(new, "source_download", None) is None
    else:
        assert row.transcription_task is new and new.source_download is row
        assert old.source_download is None and row.status == "transcribing"
