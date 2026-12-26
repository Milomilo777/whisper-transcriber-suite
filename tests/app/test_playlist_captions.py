"""Only successful creator subtitles can take the place of a playlist transcript."""
import json
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import download_service as ds, format_service as fs
from tests.app.test_playlist_queue import queue, add


def exercise(monkeypatch, tmp_path, payload, *, enabled=True, mode="ok", language="fa"):
    app, service = queue(monkeypatch)
    app.download_events = Queue()
    app.app_config = {"output_formats": ["txt"]}
    add(service, 1, captions_first=enabled, caption_formats=("txt",))
    task = app.download_queue[0]
    task.transcribe_language = language
    task._run_generation = 1
    task.folder = str(tmp_path)
    probe = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(payload)))
    monkeypatch.setattr(fs, "probe_video", probe)
    for method in ("maybe_update_yt_dlp", "_media_phase"):
        monkeypatch.setattr(service, method, Mock())
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    monkeypatch.setattr(ds.yt_dlp_update, "begin_download", Mock())
    monkeypatch.setattr(ds.yt_dlp_update, "end_download", Mock())
    commands = []

    def fetch(row, code, *args, **kwargs):
        commands.append(ds.build_subtitle_command(row, code, yt_dlp_path="yt-dlp", bin_path=""))
        if mode == "missing":
            return [], True, 0
        if mode == "pause":
            row.paused = True
            return [], False, 1
        path = tmp_path / ("فیلم." + code + ".vtt")
        path.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nفیلم‌نامه\n" if mode == "ok" else "", encoding="utf8")
        return [str(path)], False, 0

    monkeypatch.setattr(service, "_fetch_subtitles", fetch)
    service._run_claimed_task(task, 1)
    return task, probe, commands, service._media_phase, list(app.download_events.queue)


MANUAL = {"id": "0", "subtitles": {"fa": [{}]}, "automatic_captions": {"fa": [{}]}}


def test_default_off(monkeypatch, tmp_path):
    task, probe, commands, media, _ = exercise(monkeypatch, tmp_path, MANUAL, enabled=False)
    assert not task.captions_first and not commands
    probe.assert_not_called()
    media.assert_called_once()


def test_human_only(monkeypatch, tmp_path):
    task, probe, commands, media, events = exercise(monkeypatch, tmp_path, MANUAL)
    assert task.caption_only and task.caption_kind == "manual"
    command, = commands
    assert "--write-subs" in command and "--write-auto-subs" not in command
    assert "--no-playlist" in command
    assert any(e[0] == "done_full" for e in events)
    assert "فیلم‌نامه" in next(tmp_path.glob("*.txt")).read_text(encoding="utf8")
    media.assert_not_called()


@pytest.mark.parametrize("payload", [
    {"id":"0", "automatic_captions":{"fa":[{}]}},
    {"id":"0", "subtitles":{"live_chat":[{}]}},
    {"id":"0", "subtitles":{"zh":[{}]}},
    dict(MANUAL, id="different"), dict(MANUAL, entries=[{}]),
])
def test_unsuitable_tracks_fall_back(monkeypatch, tmp_path, payload):
    task, _, commands, media, events = exercise(monkeypatch, tmp_path, payload)
    assert not commands and not task.caption_only
    media.assert_called_once()
    assert not any(e[0] in ("error", "done_full") for e in events)


@pytest.mark.parametrize("mode", ["missing", "empty", "pause"])
def test_failed_track_never_claims_success(monkeypatch, tmp_path, mode):
    task, _, commands, media, events = exercise(monkeypatch, tmp_path, MANUAL, mode=mode)
    assert commands and not task.caption_only
    assert media.call_count == int(mode != "pause")
    assert not any(e[0] in ("error", "done_full") for e in events)


def test_language_and_translation():
    from app.services.playlist_service import manual_track
    assert manual_track({"en": "auto", "fa": "manual"}, "fa", True) == ""
    assert manual_track({"pt-BR": "manual"}, "pt", False) == "pt-BR"
    assert manual_track({"vi": "manual", "en": "manual"}, None, False) == ""
    assert manual_track({"en": "manual", "zh": "manual"}, "zh", True) == "en"
    assert manual_track({"th": "manual"}, None, False) == "th"
