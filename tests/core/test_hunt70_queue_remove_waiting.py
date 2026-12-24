"""Removing a waiting transcription of a "Make subtitled video" download is a cancel, not a failure."""
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.app import App
from app.services import subbed_video
from core.task import TranscriptionTask


def test_remove_reports_the_chain_as_cancelled(monkeypatch):
    ended = []
    monkeypatch.setattr(subbed_video, "end_chain", lambda app, dl, status, **kw: ended.append(status))
    task = TranscriptionTask("talk.mp4")
    row = SimpleNamespace(status="transcribing", make_subbed_video=True, transcription_task=task)
    task.source_download = row
    app = MagicMock()
    app.history = None
    app.queue, app.workers = [task], []
    app._release_waiting_download = lambda t: App._release_waiting_download(app, t)

    App.remove_task(app, task)

    assert ended == ["cancelled"] and not app.queue
