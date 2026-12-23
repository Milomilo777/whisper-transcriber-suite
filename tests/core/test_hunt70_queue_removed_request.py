"""Removing a "Video saved - No transcript" row also drops its transcript request."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.app import App
from app.domain.tasks import VideoDownloadTask
from core.history import HistoryDB


def _saved_without_transcript(history: HistoryDB, media) -> VideoDownloadTask:
    row_id = history.insert_download("https://example.org/v")
    history.finish_download(row_id, "finished", [str(media)], transcript_pending=True)
    row = VideoDownloadTask("https://example.org/v", str(media.parent), "Best", "best")
    row.history_id = row_id
    row.status = "finished"
    row.transcript_error = "paused"
    row.saved_path = str(media)
    return row


@pytest.mark.parametrize("action", ["remove", "remove ended"])
def test_removed_row_does_not_return_at_next_launch(tmp_path, action):
    media = tmp_path / "video.mp4"
    media.write_bytes(b"media")
    history = HistoryDB(tmp_path / "history.db")
    row = _saved_without_transcript(history, media)
    app = SimpleNamespace(history=history, download_queue=[row], queue=[],
                          refresh_download_queue=lambda: None)

    if action == "remove":
        App.remove_download(app, row)
    else:
        App.clear_completed_downloads(app)

    assert app.download_queue == []
    assert history.pending_downloads() == []
    assert media.read_bytes() == b"media"
