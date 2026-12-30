"""Progress should use the decoded duration once it becomes known."""
import subprocess

import pytest

from core import transcriber as tr
from tests.core.test_transcription_endpoint_bounds import (
    Segment, endpoint_case, install_model, output_task,
)


@pytest.mark.parametrize("mode", ["probe_timeout", "resume_timeout", "clip_past_end"])
@pytest.mark.parametrize("middle_tick", [False, True])
def test_long_decode_progress_tracks_the_known_audio_span(endpoint_case, monkeypatch, mode, middle_tick):
    task = output_task(endpoint_case)
    hour = 3600.0
    duration = 6 * hour
    monkeypatch.setitem(tr.config, "diarization_enabled", False)
    # Simulate compressed input, so only decoder sample counts give an exact duration.
    monkeypatch.setattr(tr, "_pcm_duration", lambda path, **kwargs: None)

    def probe(path):
        if mode == "clip_past_end":
            return duration
        raise RuntimeError("duration probe timed out") from subprocess.TimeoutExpired("ffprobe", 60)

    monkeypatch.setattr(tr, "get_duration", probe)
    # No length from the track probe, so the stub above is what counts.
    monkeypatch.setattr(tr.media_audio, "track_and_duration", lambda path: (None, 0.0))
    offset = 0.0
    if mode == "clip_past_end":
        task.clip_start = offset = hour
        task.clip_end = 24 * hour
    if mode == "resume_timeout":
        offset = hour
        tr._write_periodic_checkpoint(
            task, [{"start": 0, "end": offset, "text": "prior"}], offset, "en", 0.99, None,
        )

    # Ends at hours 2, 3 and 5 on the source timeline.
    ends = [n * hour - offset for n in (2, 3, 5)]
    install_model(monkeypatch, [Segment(end - 2, end, f"cue {i}") for i, end in enumerate(ends)],
                  duration=duration - offset)
    if middle_tick:
        def ticks(segments, **kwargs):
            for i, segment in enumerate(segments):
                yield tr._loop_guard.LoopGuardTick(segment.end) if i == 1 else segment

        monkeypatch.setattr(tr._loop_guard, "guard_repeats", ticks)
    progress = []
    if mode == "resume_timeout":
        assert tr.resume_transcription(task, progress_cb=progress.append)
    else:
        tr.transcribe(task, progress_cb=progress.append)
    assert task._audio_end == duration
    assert progress[-1] == 100
    # Sampled at hours 2, 3 and 5. Allow the export reserve and rounding.
    expected = (20, 40, 80) if mode == "clip_past_end" else (33, 50, 83)
    for target in expected:
        assert any(abs(target - p) <= 3 for p in progress[:-1]), progress
    assert progress == sorted(progress)


def test_a_resumed_run_logs_each_new_line_on_the_time_of_the_file(endpoint_case, monkeypatch):
    task, log = output_task(endpoint_case), []
    tr._write_periodic_checkpoint(
        task, [{"start": 0.0, "end": 0.5, "text": "saved"}], 0.5, "en", 0.99, None,
    )
    monkeypatch.setattr(tr._resume_seam, "overlap", lambda saved, cursor: (cursor, ""))
    install_model(monkeypatch, [Segment(0.6, 1.2, "first new line"), Segment(1.2, 1.9, "second new line")],
                  duration=1.988)
    assert tr.resume_transcription(task, log_cb=log.append)
    lines = [line.split("] ", 1)[1] for line in log if " --> " in line]
    assert lines == ["[68%] 00:00:01 --> 00:00:01 | first new line", "[96%] 00:00:01 --> 00:00:02 | second new line"]
