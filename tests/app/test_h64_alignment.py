"""Adding a second file must not cancel a running job after an optional install."""

import json
from types import SimpleNamespace

from app.app import App
from app.services.transcription_service import TranscriptionService
from core.task import TranscriptionTask


def test_accepting_alignment_for_next_job_does_not_stop_the_first(monkeypatch):
    first = TranscriptionTask("interview.wav")
    first.task_id = "first"
    first.status = "running"
    process = SimpleNamespace(poll=lambda: None)
    worker = dict(id=1, process=process, task=first, ready=True)
    app = SimpleNamespace(
        _closing=False, workers=[worker], queue=[first], log=lambda line: None,
        app_config={"alignment": "stable_ts"}, _model_bytes_present=lambda: True,
    )
    service = app.transcription_service = TranscriptionService(app)
    sent = []

    def capture(target, shutdown, before):
        sent.extend(json.loads(line) for line in [*before, shutdown])

    monkeypatch.setattr(service, "_send_shutdown_async", capture)
    monkeypatch.setattr(service, "_wait_for_exit", lambda *args: [])
    monkeypatch.setattr(service, "ensure_worker_ready", lambda parent: True)
    app._offer_optional_install = lambda feature, label, size: App._finish_optional_install(
        app, True, label
    )

    App._ensure_transcribe_ready(app)
    assert sent == [], "Installation consent did not authorize cancelling the interview"
    assert worker["stale"] and worker["task"] is first
