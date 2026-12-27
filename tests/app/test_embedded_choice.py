from unittest.mock import Mock
import tkinter as tk

import pytest

from app.dialogs.media_audio import offer_subtitles
from core import embedded_subtitles as sub
from core.task import TranscriptionTask


@pytest.mark.parametrize("action", ["Cancel", "Transcribe", "Save subtitles", "miss", "clip", "stale"])
def test_offer(tmp_path, monkeypatch, action):
    root = tk.Tk()
    try:
        path = tmp_path / "a.mp4"
        path.touch()
        task = TranscriptionTask(str(path))
        task.source_identity = sub.repair_identity(path)
        if action == "clip":
            task.clip_start = 1
        root._closing = False
        root.post_to_main = lambda f: f()
        monkeypatch.setattr("core._threads.safe_thread", lambda f, **kw: f())
        streams = [{"codec_type": "video"}, {"codec_type": "subtitle", "index": 3, "codec_name": "ass"}]
        probe = Mock(return_value={"streams": [] if action == "miss" else streams})
        monkeypatch.setattr(sub, "probe", probe)
        save = Mock(return_value="saved.srt")
        monkeypatch.setattr(sub, "save", save)
        monkeypatch.setattr("tkinter.messagebox.showinfo", Mock())
        submit = Mock()
        offer_subtitles(root, task, submit, lambda: action != "stale")
        if action in ("Transcribe", "Cancel", "Save subtitles"):
            frame, = root.winfo_children()[0].winfo_children()
            next(w for w in frame.winfo_children() if isinstance(w, tk.ttk.Button)
                 and w.cget("text") == action).invoke()
        assert probe.call_count == int(action != "clip")
        assert submit.call_count == int(action in ("Transcribe", "miss", "clip"))
        assert save.call_count == int(action == "Save subtitles")
    finally:
        root.destroy()


def test_clip_supersedes_whole_file(tmp_path):
    from threading import Event
    from types import SimpleNamespace
    app = SimpleNamespace(_subtitle_probe=Event())
    task = TranscriptionTask(str(tmp_path / "a.mp4"))
    task.clip_start = 1
    submit = Mock()
    offer_subtitles(app, task, submit, lambda: True)
    submit.assert_called_once()
    assert app._subtitle_probe.is_set()
