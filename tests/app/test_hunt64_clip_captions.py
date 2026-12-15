"""A sixty-second seek should also move the origin of downloaded captions."""
from pathlib import Path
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
    def fetch(item, command, generation):
        # Supply the full track at the downloader boundary, before the
        # service publishes anything from its private staging directory.
        template = Path(command[command.index("-o") + 1])
        suffix = " (clip 0.01.00-0.01.10)"
        assert template.name.endswith(suffix + ".%(ext)s")
        staged = template.parent / ("Talk" + suffix + ".en.vtt")
        staged.write_bytes(raw.read_bytes())
        return [str(staged)], False, 0, ""

    monkeypatch.setattr(service, "_collect_subtitles", fetch)
    monkeypatch.setattr(service, "build_subtitle_command", lambda item, language, **kw:
                        ds.build_subtitle_command(item, language, yt_dlp_path="downloader", bin_path=""))
    exported = []

    def capture(path, **kwargs):
        exported.extend(parse_to_segments(path))
        return []

    monkeypatch.setattr(ds, "write_subtitle_extra_formats", capture)
    service._subtitle_phase(task)

    assert [(s["start"], s["end"], s["text"]) for s in exported] == [(2.0, 4.0, "inside")]
    assert len(parse_to_segments(str(raw))) == 3
    clip = tmp_path / "Talk (clip 0.01.00-0.01.10).en.vtt"
    assert parse_to_segments(str(clip)) == exported


def test_clip_captions_clamp_crossing_cues_and_skip_empty_windows(tmp_path):
    path = tmp_path / "track.en.srt"
    path.write_text("1\n00:00:04,000 --> 00:00:12,000\ncrossing\n", encoding="utf-8")
    clipped = ds._clip_caption(str(path), 5.0, 9.0)
    assert clipped
    cue, = parse_to_segments(clipped)
    assert (cue["start"], cue["end"]) == (0, 4)
    assert ds._clip_caption(str(path), 12.0, None) is None
    assert ds._clip_caption(str(path), None, 4.0) is None
