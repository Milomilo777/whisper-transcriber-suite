"""Resume after the raw timing record could not be published."""
import json
import os
from pathlib import Path

import pytest

from core import _checkpoint as cp, transcriber as tr
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model, output_task,
)


@pytest.mark.usefixtures("tail_only_decoder")
def test_resume_after_blocked_timing_rename(endpoint_case, monkeypatch):
    task = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(.1, 1.5, "first", []), Segment(2.6, 3, "padding", [])])
    replace = os.replace

    def blocked(src, dst, *args, **kwargs):
        if str(dst).endswith(".timing-recovery.json"):
            if os.name == "nt":
                with open(src, "rb"):
                    return replace(src, dst, *args, **kwargs)
            raise PermissionError("timing destination busy")
        return replace(src, dst, *args, **kwargs)

    with monkeypatch.context() as lock:
        lock.setattr(os, "replace", blocked)
        with pytest.raises(PermissionError) as failure:
            tr.transcribe(task)
    if os.name == "nt":
        assert failure.value.winerror == 32
    assert not task.output_paths
    checkpoint = cp.load_checkpoint(task.file_path)
    assert checkpoint and checkpoint["last_end_time"] == 1.5
    assert [row["text"] for row in checkpoint["segments"]] == ["first"]
    assert not checkpoint["transcription_completed"]

    resumed = output_task(endpoint_case)
    install_model(monkeypatch, [Segment(.1, .6, "second", [])], duration=endpoint_case.duration - 1.5)
    assert tr.resume_transcription(resumed)
    saved = next(Path(p) for p in resumed.output_paths if p.endswith(".json"))
    rows = json.loads(saved.read_text(encoding="utf-8"))
    assert [row["text"] for row in rows] == ["first", "second"]
    assert rows[1]["start"] == pytest.approx(1.6)
    assert not cp.checkpoint_path(task.file_path).exists()
