"""A completed draft is retained only for its open reader."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import transcription_service as svc
from core.task import TranscriptionTask


@pytest.mark.parametrize("status,reader", [("running", False), ("running", True),
                                           ("error", False), ("cancelled", False)])
def test_finished_draft_lifetime(monkeypatch, status, reader):
    task = TranscriptionTask("گفت‌وگو.wav")
    task.status = status
    task.draft_cues = [(0., 1., "درس‌یک"), (1., 2., "二")]
    window = task.draft_window = Mock() if reader else None
    app = Mock(app_config={}, queue=[task], history=None, download_queue=[])
    service = svc.TranscriptionService(app)
    service._post_usage_stats = service._run_finish_hooks = Mock()
    service._derive_transcript_stats = Mock(return_value=(2, 2.))
    monkeypatch.setattr(svc.desktop_alert, "job_ended", Mock())
    service.finish_task({"task": task}, keep_status=status != "running")
    if status != "running":
        assert len(task.draft_cues) == 2
        return
    assert task.status == "finished"
    if reader:
        assert len(task.draft_cues) == 2
        callback = window.bind.call_args.args[1]
        callback(SimpleNamespace(widget=object()))
        assert len(task.draft_cues) == 2
        task.draft_window = None
        callback(SimpleNamespace(widget=window))
    assert not task.draft_cues

def test_failed_reader_binding_does_not_interrupt_success(monkeypatch):
    import tkinter as tk
    task = TranscriptionTask("语音.wav")
    task.status = "running"
    task.draft_cues = [(0., 1., "语音")]
    task.draft_window = Mock()
    task.draft_window.bind.side_effect = tk.TclError("reader closed")
    app = Mock(app_config={}, queue=[task], history=None, download_queue=[])
    service = svc.TranscriptionService(app)
    service._post_usage_stats = service._run_finish_hooks = Mock()
    service._derive_transcript_stats = Mock(return_value=(1, 1.))
    monkeypatch.setattr(svc.desktop_alert, "job_ended", Mock())
    service.finish_task({"task": task})
    app.show_last_result.assert_called_once_with(task)
    assert not task.draft_cues
