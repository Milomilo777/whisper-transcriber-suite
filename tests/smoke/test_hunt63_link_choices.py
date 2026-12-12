"""Exercise the real yt-dlp selector and subtitle writer with local metadata."""
import json
from pathlib import Path
from queue import Queue
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from app.domain.languages import resolve_caption_kind
from app.domain.tasks import VideoDownloadTask
from app.services import download_service as downloads
from app.services.format_service import FormatService, caption_lang_map


@pytest.fixture
def replay(tmp_path, monkeypatch):
    binary = shutil.which("yt-dlp")
    if not binary:
        pytest.skip("Put the packaged yt-dlp on PATH for these offline smoke tests")
    monkeypatch.setattr(downloads, "yt_dlp_js_args", lambda *_: [])
    app = SimpleNamespace(
        app_config={"output_formats": ["txt"]}, download_events=Queue(),
        entry_file=__file__, yt_dlp_path=lambda: binary, bin_path=lambda: "",
    )
    service = downloads.DownloadService(app)
    metadata = tmp_path / "fixture.info.json"
    url = "http://127.0.0.1:1/lecture.mp4"
    info = {
        "id": "lecture", "title": "Lecture", "extractor": "generic", "extractor_key": "Generic",
        "formats": [dict(format_id="18", url=url, ext="mp4", height=360,
                         acodec="mp4a.40.2", vcodec="avc1", language="fr")],
    }
    task = VideoDownloadTask(url, str(tmp_path), "Lecture", {
        "mode": "Audio and video", "output": "mp4",
    })

    def offline(command):
        # Keep the app's options. Replace just the link with a local extractor result.
        metadata.write_text(json.dumps(info), encoding="utf-8")
        return [
            binary, "--ignore-config", "--no-cache-dir", "--no-check-formats",
            "--load-info-json", str(metadata), *command[1:command.index("--")],
        ]

    return service, task, info, offline


def _caption_result(replay, monkeypatch):
    service, task, info, offline = replay
    task.format_info = {"mode": "Captions", "output": ""}
    task.caption_only = task.subtitles_enabled = True
    task.subtitle_lang = "en"
    task.caption_kind = resolve_caption_kind(caption_lang_map(info), "en")
    build = service.build_subtitle_command
    monkeypatch.setattr(service, "build_subtitle_command", lambda *a, **kw: offline(build(*a, **kw)))
    service._run_caption_only_task(task)
    events = list(service.app.download_events.queue)
    paths = [p["saved_path"] for kind, _, p in events if kind == "done_full"]
    assert len(paths) == 1, [(kind, p) for kind, _, p in events]
    return Path(paths[0]).read_text(encoding="utf-8")


def _vtt(body):
    return [{"ext": "vtt", "data": "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n" + body + "\n"}]


def test_fetch_preserves_previous_raw_captions(replay, monkeypatch, tmp_path):
    _, _, info, _ = replay
    info["subtitles"] = {"en-US": _vtt("New captions")}
    edited = tmp_path / "Lecture.en-US.vtt"
    original = _vtt("User edits")[0]["data"]
    edited.write_text(original, encoding="utf-8")

    transcript = _caption_result(replay, monkeypatch)

    assert edited.read_text(encoding="utf-8") == original
    assert "New captions" in transcript


def test_caption_cleanup_follows_the_track_actually_converted(replay, monkeypatch):
    _, _, info, _ = replay
    info["subtitles"] = {"en-US": _vtt("Thank you.\n\n00:00:00.900 --> 00:00:02.000\nThank you.")}
    info["automatic_captions"] = {"en": _vtt("Automatic exact track")}

    transcript = _caption_result(replay, monkeypatch)

    # Either choose the exact track, or keep both speakers' words on the manual track.
    assert "Automatic exact track" in transcript or transcript.count("Thank you.") == 2
