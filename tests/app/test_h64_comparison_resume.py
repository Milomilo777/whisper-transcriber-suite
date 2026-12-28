"""Resuming a failed comparison in Queue must still produce a comparable run."""

from unittest.mock import Mock

import pytest

from app.app import App
from app.services.transcription_service import output_formats_for
from core.task import TranscriptionTask, apply_run_options, task_run_options


@pytest.mark.parametrize("route", ["menu", "bar"])
def test_resume_keeps_comparison_link_and_json(tmp_path, route):
    original = tmp_path / "interview.json"
    original.write_text("[]", encoding="utf-8")
    source = tmp_path / "interview.wav"
    source.touch()
    failed = TranscriptionTask(str(source))
    failed.status = "error"
    failed.live_marks = [.7]
    failed.source_identity = (11, 22, 33)
    failed.resume_checkpoint_id = "b" * 32
    failed.comparison_source = str(original)
    failed.output_formats = ["txt", "json"]
    failed.task_settings = {"word_timestamps": True}
    # The same job already recovers this information via History.
    restored = TranscriptionTask(str(source))
    apply_run_options(restored, task_run_options(failed))
    assert restored.comparison_source == str(original)
    assert restored.output_formats == ["txt", "json"]

    app = App.__new__(App)
    app.queue = [failed]
    app.app_config = {"output_formats": ["srt"]}
    app._closing = False
    app.transcription_service = Mock()
    app.transcription_service.ensure_worker_ready.return_value = True
    app.refresh = Mock()
    if route == "menu":
        app.resume_task(failed)
    else:
        app._selected_tasks = lambda: [failed]
        app._update_queue_action_bar = Mock()
        app._action_bar_resume()

    resumed, = app.queue  # the resumed job takes the place of the failed row
    assert resumed is not failed
    assert resumed.live_marks == [.7] and resumed.live_marks is not failed.live_marks
    assert resumed.resume_from_checkpoint == failed.resume_checkpoint_id
    formats = output_formats_for(resumed, app.app_config["output_formats"])
    assert (resumed.comparison_source, formats) == (str(original), ["txt", "json"])
