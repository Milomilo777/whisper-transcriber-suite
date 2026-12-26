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

@pytest.mark.parametrize("case", ["normal", "gap", "mixed", "convert", "cancel", "publish"])
def test_playlist_caption_transaction(tmp_path, monkeypatch, case):
    from pathlib import Path
    from core import convert

    app, service = queue(monkeypatch)
    app.download_events = Queue()
    app.entry_file = __file__
    app.app_config = {}
    add(service, 1, captions_first=True, caption_formats=("txt", "docx" if case == "mixed" else "srt"))
    task = app.download_queue[0]
    task.folder, task._run_generation = str(tmp_path), 1
    probe = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(MANUAL)))
    monkeypatch.setattr(fs, "probe_video", probe)
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    for method in ("maybe_update_yt_dlp", "_media_phase"):
        monkeypatch.setattr(service, method, Mock())
    for method in ("begin_download", "end_download"):
        monkeypatch.setattr(ds.yt_dlp_update, method, Mock())
    monkeypatch.setattr(service, "build_subtitle_command", lambda *a, **k: ["tool", "-o", "clip.vtt"])
    original = tmp_path / "影片.fa.txt"
    original.write_bytes(b"earlier")
    real_convert = convert.convert_file
    real_publish = convert._publish_staged_output

    def convert_one(path, fmt, *a, **k):
        if fmt == "srt" and case == "convert":
            raise OSError("disk full")
        return real_convert(path, fmt, *a, **k)

    def publish(stage, path, **k):
        if case == "publish" and Path(path).parent == tmp_path and path.endswith(".srt"):
            raise PermissionError("busy")
        return real_publish(stage, path, **k)

    def spawn(cmd, **kwargs):
        path = Path(cmd[cmd.index("-o") + 1]).with_name("影片.fa.vtt")
        path.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nمی‌روم 中文 ไทย عربي Việt\n", encoding="utf8")
        lines = ['wts-caption-id:"0"', f"Writing video subtitles to: {path}"]
        if case == "gap":
            lines.append("[download] fragment not found; Skipping fragment 4 ...")

        def wait():
            task.cancelled = case == "cancel"
            return 0

        return SimpleNamespace(stdout=lines, wait=wait)

    monkeypatch.setattr(convert, "convert_file", convert_one)
    monkeypatch.setattr(convert, "_publish_staged_output", publish)
    monkeypatch.setattr(ds.subprocess, "Popen", spawn)
    service._run_claimed_task(task, 1)
    terminal = [e[0] for e in app.download_events.queue if e[0] in ("done", "done_full", "error")]
    assert original.read_bytes() == b"earlier"
    assert task.missing_parts == 0
    assert task.caption_only == (case == "normal")
    if case == "normal":
        assert terminal == ["done_full"]
        assert len(list(tmp_path.glob("*.txt"))) == 2 and len(list(tmp_path.glob("*.srt"))) == 1
    else:
        assert terminal == (["done"] if case == "cancel" else [])
        assert list(tmp_path.iterdir()) == [original]
    if case == "mixed":
        probe.assert_not_called()
    assert service._media_phase.call_count == int(case not in ("normal", "cancel"))


@pytest.mark.parametrize("case", [
    "ok", "collection", "offline", "cancelled", "paused", "app_closing", "superseded",
    "during_spawn", "during_resume", "during_wait", "wait_error",
])
def test_playlist_probe_lifetime(monkeypatch, case):
    app, service = queue(monkeypatch)
    add(service, 1, captions_first=True)
    task = app.download_queue[0]
    task._run_generation = 1
    app.entry_file = __file__
    app.yt_dlp_path = lambda: "yt-dlp"
    app.bin_path = lambda: ""
    app.download_events = Queue()
    monkeypatch.setattr(ds.offline, "is_offline", lambda: False)
    monkeypatch.setattr(ds.yt_dlp_update, "wait_while_updating", Mock())
    killed = Mock()
    monkeypatch.setattr(ds, "kill_download_tree", killed)
    newer = object()
    calls = []

    def resolve(*args):
        if case in ("offline", "collection"):
            monkeypatch.setattr(ds.offline, "is_offline", lambda: True)
        if case in ("cancelled", "paused", "app_closing"):
            setattr(task, case, True)
        if case == "superseded":
            task._run_generation += 1
        return []

    class Process:
        returncode = 0

        def __init__(self, *a, **k):
            calls.append(self)
            if case == "during_spawn":
                task.paused = True
            if case == "during_resume":
                task._run_generation += 1
                task.process = newer

        def communicate(self, timeout):
            self.registered = task.process is self
            if case == "during_wait":
                task._run_generation += 1
                task.process = newer
            if case == "wait_error":
                raise OSError("lost pipe")
            return "{}", ""

        def poll(self):
            return 0

    monkeypatch.setattr(fs, "yt_dlp_js_args", resolve)
    monkeypatch.setattr(fs.subprocess, "Popen", Process)
    if case == "collection":
        with pytest.raises(ds.offline.OfflineModeError):
            fs.probe_video(app, "https://youtube.com/playlist?list=PLabc", [], collection=True)
    else:
        assert not service._try_playlist_captions(task, 1)
    if case in ("ok", "during_spawn", "during_resume", "during_wait", "wait_error"):
        proc, = calls
        assert proc.registered == (case != "during_resume")
        assert task.process is (newer if case in ("during_resume", "during_wait") else None)
        assert killed.call_count == int(case in ("during_spawn", "during_resume"))
    else:
        assert not calls


@pytest.mark.parametrize("duration,complete", [(904, False), (3, True), (None, True), (30, False)])
def test_creator_track_ends_far_too_early(monkeypatch, tmp_path, duration, complete):
    payload = dict(MANUAL, duration=duration)
    task, _, _, media, events = exercise(monkeypatch, tmp_path, payload)
    assert task.caption_only == complete
    assert media.call_count == int(not complete)
    assert any(e[0] == "done_full" for e in events) == complete
