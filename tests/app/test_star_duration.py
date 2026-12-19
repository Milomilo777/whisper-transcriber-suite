"""Only audio decoded by this successful run qualifies for an early invitation."""
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from app.services.transcription_service import TranscriptionService, _apply_done_metadata
from core.task import TranscriptionTask


def _finish(tmp_path, *, seconds=1200, words=3, keep_status=False, **flags):
    source = tmp_path / "گفت‌وگو.wav"
    output = source.with_suffix(".srt")
    output.write_text("سلام دنیا", encoding="utf-8")
    task = TranscriptionTask(str(source))
    task.output_paths = [str(output)]
    task.output_formats = ["srt"]
    task.status = "error" if keep_status else "running"
    for key, value in flags.items():
        setattr(task, key, value)
    event = {"word_count": words, "audio_duration": 4500}
    if seconds is not None:
        event.update(speed_audio_s=seconds, speed_x=2, speed_resumed=flags.get("speed_resumed", False))
    _apply_done_metadata(task, event)
    app = SimpleNamespace(
        app_config={}, update_overall_progress=Mock(), open_sample_result=Mock(),
        show_last_result=Mock(), note_job_success=Mock(),
    )
    service = TranscriptionService(app)
    service._post_usage_stats = Mock()
    service.finish_task({"task": task, "temporary": False}, keep_status=keep_status)
    return app.note_job_success.call_args_list


def test_only_current_run_audio_counts(tmp_path):
    assert _finish(tmp_path) == [call(media_seconds=1200)]
    assert _finish(tmp_path, resume=True, seconds=30) == [call(media_seconds=30)]


@pytest.mark.parametrize("flags", [
    {"resume": True, "seconds": None},  # checkpoint needed only export
    {"speed_resumed": True},  # merged words may all predate a silent tail
    {"words": 0},
    {"no_speech": True},
    {"cancelled": True},  # late cancel after the output was already saved
])
def test_ordinary_counter_only(tmp_path, flags):
    assert _finish(tmp_path, **flags) == [call()]


@pytest.mark.parametrize("flags", [{"keep_status": True}, {"open_when_done": True}])
def test_failed_or_sample_never_counts(tmp_path, flags):
    assert _finish(tmp_path, **flags) == []
