import os
from threading import Event

import pytest

from core import embedded_subtitles as sub

CUE = "1\n00:00:01,000 --> 00:00:02,000\nمی‌گوید العربية 中文 ไทย Việt English\n\n"


@pytest.mark.parametrize("title", ["Film", "Film.en", "می‌گوید", "العربية", "中文", "ไทย", "Việt"])
def test_names(tmp_path, title):
    video = tmp_path / (title + ".mp4")
    video.touch()
    for tail in [".srt", ".en.cc.srt", ".en-US.sdh.srt", ".fa.srt", "2.srt", ".sample.srt",
                 ".forced.srt", ".cc.srt", ".en.cc.sdh.srt", ".th.sdh.cc.srt", ".srt.srt",
                 ".en.forced.srt", ".en-part.srt", " part 2.srt", ".en.srt.zip"]:
        (tmp_path / (title + tail)).write_text(CUE, encoding="utf8")
    assert [x.path.name for x in sub.siblings(video, "en", Event())] == [
        title + tail for tail in (".en.cc.srt", ".en-US.sdh.srt", ".srt")]
    assert len(sub.siblings(video, None, Event())) == 4


def test_changes(tmp_path):
    video = tmp_path / "Film.mp4"
    video.touch()
    file = video.with_suffix(".srt")
    file.write_text(CUE, encoding="utf8")
    item, = sub.siblings(video, None, Event())
    os.utime(file, ns=(item.info.st_atime_ns - 1000000000, item.info.st_mtime_ns))
    assert item.current()
    file.write_text(CUE * 2, encoding="utf8")
    assert not item.current()


def test_limits(tmp_path, monkeypatch):
    video = tmp_path / "Film.mp4"
    video.touch()
    file = video.with_suffix(".srt")
    for text in ("", "bad", CUE.replace("02,000", "01,000"), CUE + CUE.replace("01,000", "00,000")):
        file.write_text(text, encoding="utf8")
        assert not sub.siblings(video, None, Event())
    file.write_text(CUE, encoding="utf8")
    with file.open("ab") as f:
        f.truncate(8 * 1024 * 1024 + 1)
    with monkeypatch.context() as m:
        def unexpected_read(*args, **kwargs):
            raise AssertionError('Oversized files must never be opened')
        m.setattr(type(file), 'open', unexpected_read)
        assert not sub.siblings(video, None, Event())
    file.write_text(CUE, encoding='utf8')
    alias = tmp_path / "alias"
    os.link(file, alias)
    assert not sub.siblings(video, None, Event())
    alias.unlink()
    assert sub.siblings(video, None, Event())
    with monkeypatch.context() as m:
        m.setattr(sub, "local_video_or_subtitle", lambda path: False)
        assert not sub.siblings(video, None, Event())
    with monkeypatch.context() as m:
        clock = iter([0, 1])
        m.setattr(sub.time, "monotonic", lambda: next(clock))
        assert not sub.siblings(video, None, Event())
    stop = Event()
    stop.set()
    assert not sub.siblings(video, None, stop)


@pytest.mark.skipif(os.name == "nt", reason="Needs a case-sensitive directory")
def test_alias(tmp_path):
    video = tmp_path / "Film.mp4"
    video.touch()
    file = video.with_suffix(".srt")
    file.write_text(CUE, encoding="utf8")
    lower = tmp_path / "film.srt"
    if lower.exists():
        pytest.skip("Case-insensitive volume")
    lower.write_text(CUE, encoding="utf8")
    assert not sub.siblings(video, None, Event())
    file.unlink()
    assert not sub.siblings(video, None, Event())
    lower.unlink()
    file.symlink_to(video)
    assert not sub.siblings(video, None, Event())


@pytest.mark.parametrize("action", ["Cancel", "Transcribe", "Translate subtitles…", "changed", "resume", "late", "remote"])
def test_dialog(tmp_path, monkeypatch, action):
    import tkinter as tk
    from tkinter import ttk
    from unittest.mock import Mock
    from app.dialogs.media_audio import offer_subtitles
    from core.task import TranscriptionTask

    root = tk.Tk()
    try:
        root._closing = False
        root.post_to_main = lambda f: f()
        path = tmp_path / "می‌گوید.mp4"
        path.touch()
        task = TranscriptionTask(str(path))
        task.source_identity = sub.repair_identity(path)
        task.language = "fa"
        task.whisper_task = "translate"
        task.resume = action == "resume"
        for tail in [".en.srt", ".srt", ".fa.srt"]:
            path.with_suffix(tail).write_text(CUE, encoding="utf8")
        submit, translate = Mock(), Mock()
        monkeypatch.setattr("app.dialogs.translate_subtitles.open_translation", translate)
        monkeypatch.setattr(sub, "probe", lambda *a: {"streams": [{"codec_type": "video"}]})
        if action == "remote":
            monkeypatch.setattr(sub, "local_video_or_subtitle", lambda p: False)
            monkeypatch.setattr(sub, "probe", Mock())
        jobs = []
        monkeypatch.setattr("core._threads.safe_thread", lambda f, **kw: jobs.append(f))
        timers = []
        monkeypatch.setattr(root, "after", lambda ms, f: timers.append(f))
        offer_subtitles(root, task, submit, lambda: True)
        if action == "late":
            timers[0]()
        if jobs:
            jobs[0]()
        if action == "remote":
            sub.probe.assert_not_called()
        if action not in ("resume", "late", "remote"):
            dlg, = root.winfo_children()
            frame, = dlg.winfo_children()
            box, = [w for w in frame.winfo_children() if isinstance(w, ttk.Combobox)]
            assert box.current() == -1
            assert tuple(box["values"]) == (path.with_suffix(".en.srt").name, path.with_suffix(".srt").name)
            box.current(0)
            box.event_generate("<<ComboboxSelected>>")
            button = action
            if action == "changed":
                path.with_suffix(".en.srt").write_bytes(b"changed")
                button = "Translate subtitles…"
            next(w for w in frame.winfo_children() if isinstance(w, ttk.Button) and w["text"] == button).invoke()
        assert submit.call_count == int(action in ("Transcribe", "resume", "late", "remote"))
        assert translate.call_count == int(action == "Translate subtitles…")
        if translate.called:
            assert translate.call_args.args == (root, str(path.with_suffix(".en.srt")))
    finally:
        root.destroy()


def test_missing_text(tmp_path):
    video = tmp_path / "Film.mp4"
    video.touch()
    file = video.with_suffix(".srt")
    for body in ["", "\u200f"]:
        file.write_text(CUE + "2\n00:00:03,000 --> 00:00:04,000\n" + body, encoding="utf8")
        assert not sub.siblings(video, None, Event())


def test_other_language(tmp_path):
    video = tmp_path / "Film.mp4"
    video.touch()
    file = tmp_path / "Film.ceb.srt"
    file.write_text(CUE, encoding="utf8")
    assert sub.siblings(video, None, Event())
    assert not sub.siblings(video, "en", Event())


def test_entry_limit(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from itertools import repeat
    video = tmp_path / "Film.mp4"
    video.touch()
    file = video.with_suffix(".srt")
    file.write_text(CUE, encoding="utf8")
    entries = repeat(file, 2001)
    monkeypatch.setattr(sub.os, "scandir", lambda folder: nullcontext(entries))
    assert not sub.siblings(video, None, Event())
    assert len(list(entries)) == 1
