"""Missing speaker models must reach the result card when labels were requested."""

import pytest

from core import diarization, transcriber as tr, worker
from core.task import TranscriptionTask


@pytest.mark.parametrize("enabled", [False, True])
def test_unavailable_speaker_model_in_done_event(monkeypatch, enabled):
    monkeypatch.setattr(tr, "config", {
        "diarization_enabled": enabled,
        "hallucination_detect_enabled": False,
        "auto_chapters_enabled": False,
    })
    monkeypatch.setattr(diarization, "availability_reason", lambda: "missing model")
    events = []
    monkeypatch.setattr(worker, "emit", lambda event, **data: events.append((event, data)))
    monkeypatch.setattr(worker, "_report_gpu_fallback", lambda: None)
    monkeypatch.setattr(worker, "record", lambda: None)
    task = TranscriptionTask("talk.wav")
    if not enabled:
        task.speaker_labels_failed = True  # A reused task starts with an older warning.
    segments = [{"start": 0.0, "end": 2.0, "text": "Good morning"}]
    assert tr._run_post_pipeline(task, segments, "en", None) == 0
    worker._emit_done(task, task.file_path, "job-1")

    (event, fields), = events
    assert event == "done"
    assert fields["speaker_labels_failed"] is enabled
