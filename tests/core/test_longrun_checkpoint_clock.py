"""Changing the wall clock must not suspend periodic recovery saves."""
from types import SimpleNamespace

import pytest

from core import _checkpoint as cp, transcriber as tr
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model, output_task,
)


@pytest.mark.usefixtures("tail_only_decoder")
@pytest.mark.parametrize("resume", [False, True])
def test_wall_clock_correction_does_not_delay_recovery_save(endpoint_case, monkeypatch, resume):
    task = output_task(endpoint_case)
    offset = 0.5 if resume else 0.0
    if resume:
        tr._write_periodic_checkpoint(
            task, [{"start": 0, "end": offset, "text": "prior"}], offset, "en", 0.9, None,
        )
    elapsed = 0.0
    wall = tr.time.time()
    clock = SimpleNamespace(
        monotonic=lambda: 1000.0 + elapsed,
        time=lambda: wall + elapsed - (3600 if elapsed else 0),
        sleep=tr.time.sleep,
    )
    monkeypatch.setattr(tr, "time", clock)
    saved = []

    def decode():
        nonlocal elapsed
        for i in range(3):
            elapsed += 25.0
            yield Segment(i * 0.5, i * 0.5 + 0.4, f"section {i}")
        # What a hard kill here would leave, before any final write.
        data = cp.load_checkpoint(task.file_path)
        saved.extend(cue["text"] for cue in (data or {}).get("segments", []))

    install_model(monkeypatch, decode(), duration=endpoint_case.duration - offset)
    if resume:
        assert tr.resume_transcription(task)
    else:
        tr.transcribe(task)
    assert saved[-1:] == ["section 2"], saved
