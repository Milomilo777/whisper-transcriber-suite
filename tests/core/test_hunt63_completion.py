"""A malformed completion flag must never silently skip the rest of the file."""

import json

import pytest

from core import _checkpoint as cp, transcriber as tr
from tests.core.test_transcription_endpoint_bounds import Segment, endpoint_case, install_model, output_task


@pytest.mark.usefixtures("tail_only_decoder")
def test_string_false_never_publishes_a_prefix_as_a_complete_transcript(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    prefix = [{"start": 0.0, "end": 1.0, "text": "first sentence"}]
    tr._write_periodic_checkpoint(task, prefix, 1.0, "en", 0.9, None)
    path = cp.checkpoint_path(task.file_path)
    data = json.loads(path.read_bytes())
    assert data["transcription_completed"] is False
    data["transcription_completed"] = "false"
    path.write_text(json.dumps(data), encoding="utf-8")

    install_model(monkeypatch, [Segment(0.1, 0.6, "last sentence", [])], duration=1.488)
    assert tr.resume_transcription(output_task(endpoint_case))
    text = endpoint_case.audio.with_suffix(".txt").read_text(encoding="utf-8")
    assert "first sentence" in text and "last sentence" in text


def test_numeric_flag_cannot_bypass_the_partial_backend_check(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    monkeypatch.setitem(tr.config, "transcribe_backend", "nvidia_asr")
    tr._write_periodic_checkpoint(
        task, [{"start": 0.0, "end": 1.0, "text": "prefix"}], 1.0, "en", 0.9, None,
    )
    path = cp.checkpoint_path(task.file_path)
    data = json.loads(path.read_bytes())
    data["transcription_completed"] = 1
    original = json.dumps(data).encode("utf-8")
    path.write_bytes(original)
    monkeypatch.setattr(tr, "_prepare_task_input", lambda *a: pytest.fail("unsupported partial"))
    assert not tr.resume_transcription(output_task(endpoint_case))
    assert path.read_bytes() == original
    assert not endpoint_case.writes
