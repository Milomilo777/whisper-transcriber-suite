"""A late observation cannot identify the input already decoded."""

import os
import wave

from core import _checkpoint as cp, transcriber as tr
from tests.core.test_transcription_endpoint_bounds import endpoint_case, output_task  # noqa: F401


def test_failed_initial_stat_does_not_grant_a_receipt_for_replacement_media(
    endpoint_case, tmp_path, monkeypatch,
):
    task = output_task(endpoint_case)
    source = endpoint_case.audio
    other = tmp_path / "new.wav"
    with wave.open(str(other), "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(b"\1\0" * 48000)

    original_stat = os.stat

    def on_share(path, *args, **kwargs):
        if path == str(source):
            raise OSError("network share temporarily unavailable")
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(cp, "_RUN_IDENTITY", {})
    with monkeypatch.context() as patch:
        patch.setattr(cp.os, "stat", on_share)
        tr._note_run_identity(task)

    # The decoder has consumed the original recording before the first save.
    task._audio_end = endpoint_case.duration
    segments = [{"start": 0.0, "end": 1.0, "text": "From the old recording"}]
    other.replace(source)
    tr._write_periodic_checkpoint(
        task, segments, 1.0, "en", 0.9, None, transcription_completed=True,
    )

    assert cp.load_checkpoint(task.file_path)["segments"] == segments
    assert cp.load_owned_checkpoint(task.file_path, task.run_id) is None
