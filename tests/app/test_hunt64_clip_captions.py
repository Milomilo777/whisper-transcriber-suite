"""A sixty-second seek should also move the origin of downloaded captions."""
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

from app.services import download_service as ds
from core.convert import parse_to_segments
from tests.core.test_downloads_keep_user_files import _task


def test_a_ten_second_slice_uses_only_its_own_shifted_cues(tmp_path, monkeypatch):
    task = _task(tmp_path, mode="Audio and video", output="mp4")
    task.subtitles_enabled = True
    task.subtitle_lang = "en"
    task.section_start, task.section_end = 60.0, 70.0
    app = SimpleNamespace(download_events=Queue())
    service = ds.DownloadService(app)
    monkeypatch.setattr(service, "_reserve_name", Mock())
    raw = tmp_path / "Talk.en.vtt"
    raw.write_text(
        "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nbefore\n\n"
        "00:01:02.000 --> 00:01:04.000\ninside\n\n"
        "00:01:14.000 --> 00:01:15.000\nafter\n", encoding="utf-8",
    )
    monkeypatch.setattr(service, "_fetch_subtitles", lambda *args: ([str(raw)], False, 0))
    exported = []

    def capture(path, **kwargs):
        exported.extend(parse_to_segments(path))
        return []

    monkeypatch.setattr(ds, "write_subtitle_extra_formats", capture)
    service._subtitle_phase(task)

    assert [(s["start"], s["end"], s["text"]) for s in exported] == [(2.0, 4.0, "inside")]
