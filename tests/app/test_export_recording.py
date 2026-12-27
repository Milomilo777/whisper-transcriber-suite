"""Exports must belong to the selected recording and track."""
import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.dialogs import share_page
from app.dialogs.transcript_viewer import TranscriptViewer
from core import burn_subs, clip_export, page_audio
from core.media_audio import repair_identity, sample_recordings
from core.task import TranscriptionTask


@pytest.fixture
def recording(tmp_path):
    path = tmp_path / "درس‌اول 中文.mkv"
    path.write_bytes(b"take1")
    task = TranscriptionTask(str(path))
    task.source_identity = repair_identity(path)
    sample_recordings([task])
    return path, task


@pytest.mark.parametrize("when", ["before", "during", "plain"])
def test_page_source(recording, monkeypatch, when):
    path, task = recording
    out = path.with_suffix(".html")
    viewer = SimpleNamespace(media_path=str(path), _export_source=task, language="fa",
                             json_path=str(path.with_suffix(".json")),
                             segments=[dict(start=0, end=1, text="درس‌اول")])
    calls = []

    def encode(*args):
        calls.append(True)
        path.write_bytes(b"take2")
        args[-1]("unused")

    def attempt(master, save):
        if when == "plain":
            return False
        with pytest.raises(OSError, match="changed"):
            save(audio="embedded")
        save(audio="none")
        return False

    monkeypatch.setattr(share_page, "ask_options", lambda *a, **kw: ("save", True, when != "plain"))
    monkeypatch.setattr(share_page, "_save_with_sound", attempt)
    monkeypatch.setattr(page_audio, "write", encode)
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **kw: str(out))
    if when != "during":
        path.write_bytes(b"take2")
    TranscriptViewer._save_shareable_page(viewer)
    assert calls == ([True] if when == "during" else [])
    assert "درس‌اول" in out.read_text("utf8")


@pytest.mark.parametrize("mode", ["copy", "restore", "middle", "edit"])
def test_large_copy(recording, monkeypatch, mode):
    from core import media_audio

    path, _ = recording
    path.write_bytes(b"x" * (8 * 1024 * 1024))
    monkeypatch.setattr(media_audio, "start_recording_samples", media_audio._observe_recordings)
    task = share_page.export_source(str(path))
    if mode == "copy":
        other = path.with_suffix(".new")
        other.write_bytes(path.read_bytes())
        other.replace(path)
        share_page.verify_source(task, str(path))
    with path.open("r+b") as stream:
        stream.seek(2 * 1024 * 1024 - 1024 if mode == "middle" else 8192)
        stream.write(b"y")
    if mode == "restore":
        os.utime(path, ns=(task.source_identity[1], task.source_identity[1]))
    with pytest.raises(OSError):
        share_page.verify_source(task, str(path))


def test_missing_at_open_cannot_be_substituted(tmp_path):
    path = tmp_path / "ไทย.mp3"
    task = share_page.export_source(str(path))
    path.write_bytes(b"late")
    with pytest.raises(OSError):
        share_page.verify_source(task, str(path))


def test_live_marks_keep_their_original_stamp(recording):
    from core.media_audio import content_sample

    path, task = recording
    task.source_sample = content_sample(path)
    task.live_marks = [1.0]
    share_page.verify_source(task, str(path))
    other = path.with_suffix(".new")
    other.write_bytes(path.read_bytes())
    other.replace(path)
    with pytest.raises(OSError):
        share_page.verify_source(task, str(path))


def test_repair_source(recording, monkeypatch):
    path, task = recording
    task.repair_identity, task.repair_digest = task.source_identity, task.source_digest
    monkeypatch.setattr("app.app.task_repair_path", lambda t: str(path))
    monkeypatch.setattr(share_page, "load_transcript", lambda p: [{"audio_repaired": True}])
    save = Mock()
    monkeypatch.setattr(share_page, "save_shareable_page", save)
    App._save_shareable_page_for(Mock(), "original", str(path.with_suffix(".json")), task=task)
    path.write_bytes(b"take2")
    with pytest.raises(OSError):
        share_page.verify_source(save.call_args.kwargs.get("recording"), str(path))


@pytest.mark.parametrize("when", ["probe", "before", "during", "touch"])
def test_clip_source(recording, monkeypatch, when):
    path, task = recording
    out = path.with_suffix(".mp3")
    calls, results = [], []

    @contextmanager
    def stage(*args):
        calls.append(True)
        if when == "during":
            path.write_bytes(b"take2")
        yield "unused", lambda: None

    def run(work, name, done, *args):
        work()
        done()

    viewer = SimpleNamespace(_export_source=task, _closing=False, _clip_cancel=None, _clip_row=Mock(),
                             json_path=str(path), _chosen_audio_track=lambda: None, _show_clip_progress=Mock(),
                             _run_file_job=run, _clip_done=results.append)
    monkeypatch.setattr("tkinter.StringVar", Mock())
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **kw: str(out))
    monkeypatch.setattr(clip_export, "staged_encoding", stage)
    monkeypatch.setattr(burn_subs, "_publish_burn", lambda *a, **kw: str(out))
    viewer.media_path = str(path)
    viewer._choose_clip_file = lambda *args: TranscriptViewer._choose_clip_file(viewer, *args)

    def probe(*args, **kwargs):
        assert when != "probe"
        viewer._export_source = None
        path.write_bytes(b"take2" if when == "before" else b"take1")
        return ["mp3"]

    monkeypatch.setattr(clip_export, "formats_for", probe)
    if when == "probe":
        path.write_bytes(b"take2")
    TranscriptViewer._save_clip(viewer, 0, 1)
    assert calls == ([] if when in ("probe", "before") else [True])
    if when == "touch":
        assert results == [str(out)]
    else:
        assert isinstance(results[0], OSError) and "changed" in str(results[0])


@pytest.mark.parametrize("when", ["before", "during", "copy"])
def test_burn_source(recording, monkeypatch, when):
    path, task = recording
    srt = path.with_suffix(".srt")
    srt.write_text("1\n00:00:00,000 --> 00:00:01,000\nدرس‌اول\n", encoding="utf8")
    task.output_paths = [str(srt)]
    out = path.with_suffix(".mp4")
    calls, errors = [], []

    def encode(cmd, **kw):
        calls.append(True)
        Path(cmd[-1]).write_bytes(b"encoded")
        if when == "during":
            path.write_bytes(b"take2")

    app = SimpleNamespace(log=Mock(), post_to_main=lambda fn: fn(), _burn_subs_done=Mock(),
                          _burn_subs_failed=errors.append)
    monkeypatch.setattr("core._threads.safe_thread", lambda fn, **kw: fn())
    monkeypatch.setattr("tkinter.filedialog.asksaveasfilename", lambda **kw: str(out))
    probe = Mock(return_value=burn_subs.MediaInfo(1, True, "aac"))
    monkeypatch.setattr(burn_subs, "probe_media", probe)
    monkeypatch.setattr(burn_subs, "_run_ffmpeg", encode)
    other = path.with_suffix(".new")
    other.write_bytes(b"take2" if when == "before" else b"take1")
    other.replace(path)
    App._burn_subs_for(app, task)
    assert calls == ([] if when == "before" else [True])
    assert probe.called == (when != "before")
    assert out.exists() == (when == "copy")
    assert srt.exists() and bool(errors) == (when != "copy")


def test_rerun_track(recording):
    path, task = recording
    other = TranscriptionTask(str(path))
    task.audio_track = 1
    app = SimpleNamespace(queue=[task])
    for track in (0, 1):
        other.audio_track = track
        assert App._active_dup_in_queue(app, str(path), rerun=other) == (track == 1)


def test_edit_between_samples(recording, monkeypatch):
    from core import media_audio

    path, _ = recording
    with path.open("wb") as stream:
        stream.truncate(32 * 1024 * 1024)
    monkeypatch.setattr(media_audio, "start_recording_samples", media_audio._observe_recordings)
    task = share_page.export_source(str(path))
    share_page.verify_source(task, str(path))
    with path.open("r+b") as stream:
        stream.seek(1200000)
        stream.write(b"x")
    os.utime(path, ns=(0, task.source_identity[1] + 2000000000))
    with pytest.raises(OSError):
        share_page.verify_source(task, str(path))
