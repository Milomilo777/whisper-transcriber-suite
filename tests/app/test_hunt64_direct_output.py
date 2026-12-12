"""Successful direct transfers should respect the chosen output format."""
from pathlib import Path

import pytest

from app.domain.tasks import VideoDownloadTask
from app.services.format_service import FormatService
from tests.core.test_smtv_audio_from_video import _episode, _fake_stream, _format_app, _service, _terminal


@pytest.mark.parametrize("mode, output", [("Audio", "wav"), ("Audio and video", "webm")])
def test_success_uses_requested_output_for_a_direct_file(tmp_path, mode, output):
    episode = _episode("720p", "audio")
    app = _format_app()
    FormatService(app)._apply_smtv_formats(episode)
    task = VideoDownloadTask(
        episode.page_url, str(tmp_path), "SMTV", {
            "mode": mode, "episode": episode, "output": output,
            "audio": app.audio_format_map[app.audio_format_var.get()],
            "video": app.video_format_map[app.video_format_var.get()],
        },
    )
    service, events = _service(_fake_stream)
    service._run_smtv_task(task)
    done, = _terminal(events)

    assert done[0] == "done_full"
    assert Path(done[2]["saved_path"]).suffix == "." + output
