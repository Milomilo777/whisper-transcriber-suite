"""Successful direct transfers should respect the chosen output format."""
from pathlib import Path

import pytest

from app.domain.tasks import VideoDownloadTask
from app.services import download_service as ds
from app.services.format_service import FormatService
from tests.core.test_smtv_audio_from_video import _episode, _fake_stream, _format_app, _service, _terminal


@pytest.mark.parametrize("mode, output, muxer", [
    ("Audio", "wav", "wav"), ("Audio", "m4a", "ipod"),
    ("Audio and video", "webm", "webm"), ("Audio and video", "mkv", "matroska"),
])
def test_success_uses_requested_output_for_a_direct_file(tmp_path, mode, output, muxer, monkeypatch):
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
    monkeypatch.setattr(ds, "_smtv_ffmpeg_available", lambda: True)
    monkeypatch.setattr(ds, "_smtv_ffmpeg", lambda: "encoder")
    monkeypatch.setattr(ds.burn_subs, "probe_duration", lambda path: 60.0)
    commands = []

    def encode(command, **kwargs):
        commands.append(command)
        assert Path(command[command.index("-i") + 1]).read_bytes() == b"video bytes"
        Path(command[-1]).write_bytes(b"converted")

    monkeypatch.setattr(ds.burn_subs, "_run_ffmpeg", encode)
    service._run_smtv_task(task)
    done, = _terminal(events)

    assert done[0] == "done_full"
    assert Path(done[2]["saved_path"]).suffix == "." + output
    assert Path(done[2]["saved_path"]).read_bytes() == b"converted"
    command, = commands
    assert command[command.index("-f") + 1] == muxer
    if output == "webm":
        assert "libvpx-vp9" in command and "libopus" in command
    if output == "m4a":
        assert "aac" in command


@pytest.mark.parametrize("mode, output, option", [
    ("Audio", "wav", "--audio-format"), ("Audio and video", "webm", "--merge-output-format"),
])
def test_alternate_source_uses_the_same_output_choice(tmp_path, mode, output, option, monkeypatch):
    from tests.core.test_smtv_youtube_fallback import _svc, _task

    service, events, commands, saved = _svc(tmp_path)
    task = _task(tmp_path, mode=mode)
    task.format_info["output"] = output
    monkeypatch.setattr(ds, "yt_dlp_js_args", lambda path: [])
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    service._run_smtv_with_fallback(task, 1, object())
    command, = commands
    assert command[command.index(option) + 1] == output
    assert not any(event[0] == "done_full" for event in events.queue)
    assert saved.exists()
    error, = [event for event in events.queue if event[0] == "error"]
    assert error.output_paths == [str(saved)]
    task.transcript_paths = []
    service.app.download_current = task
    service.app.log = lambda message: None
    monkeypatch.setattr(service, "process_queue", lambda: None)
    service._dispatch_event(service.app, *error, generation=error.generation, output_paths=error.output_paths)
    assert task.saved_path == str(saved)
    assert task.transcript_paths == []
