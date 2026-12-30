"""Exercise the actual rough-cut controls in the viewer without starting a player."""
import json
import os
import threading
import tkinter as tk
from types import SimpleNamespace

from app.dialogs import viewer_cut
from app.dialogs.viewer_exports import file_stamp


def test_select_and_restore(tmp_path, monkeypatch):
    root = tk.Tk()
    root.geometry("960x640")
    root.update()
    root.media_path = str(tmp_path / "Interview.wav")
    (tmp_path / "Interview.wav").write_bytes(b"media")
    root.json_path = str(tmp_path / "Interview.json")
    root.segments = []
    for i, text in enumerate(["Let's start with the recording.", "Um, how did that sound?",
                              "I could hear both of you.", "من امروز به خانه می‌روم",
                              "Ähm, hast du das auch gehört?", "我们今天出发"]):
        words = [dict(word=w, start=i*6+j*.5, end=i*6+j*.5+.5) for j, w in enumerate(text.split())]
        root.segments.append(dict(text=text, start=words[0]["start"], end=words[-1]["end"], words=words))
    (tmp_path / "Interview.json").write_text(json.dumps(root.segments), encoding="utf8")
    root._disk_stamp = file_stamp(root.json_path)
    root._export_source = None
    root.language = "en"
    root._chosen_audio_track = lambda: 0
    root._run_file_job = lambda work, name, done, path: (work(), done())
    monkeypatch.setattr(viewer_cut.rough_files.rough_render, "probe",
                        lambda *args: SimpleNamespace(duration=31, tracks=2))
    try:
        cut = viewer_cut.CutView(root)
        root.update()
        assert cut.job and not cut.job.omitted
        assert "um" in cut.words.get() and "ähm" not in cut.words.get()
        cut._fillers()
        assert len(cut.job.omitted) == 1
        cut.words.insert("end", ", ähm")
        cut._fillers()
        assert len(cut.job.omitted) == 2
        cut._pauses()
        assert len(cut.job.omitted) == 7
        root.update()
        if os.environ.get("ROUGH_SCREEN"):
            from PIL import ImageGrab
            ImageGrab.grab().save(os.environ["ROUGH_SCREEN"])
        cut._undo()
        assert len(cut.job.omitted) == 2
        word = next(i for i, item in enumerate(cut.job.script.items) if item.text == "می‌روم")
        a, b = cut.spans[word]
        if cut.box.shaped:
            cut.box.shaped.select(a, b)
        else:
            cut.box.select(f"1.0+{a}c", f"1.0+{b}c")
        assert cut._ids() == {word}
        cut._leave()
        assert word in cut.job.omitted
        assert cut.box.tag_ranges(f"omit{word}")
        cut._back()
        again = viewer_cut.CutView(root)
        assert again.job and word in again.job.omitted
        again._change({word}, True)
        assert word not in again.job.omitted

        # Cancelling after the encoder exits but before Tk sees the result must stay silent.
        callbacks = []
        root._run_file_job = lambda work, name, done, path: (work(), callbacks.append(done))
        released = threading.Event()
        monkeypatch.setattr(again.job, "make", lambda *args: (tmp_path, lambda t: t, released.set))
        monkeypatch.setattr(viewer_cut.viewer_sound, "Playback", lambda: (_ for _ in ()).throw(AssertionError()))
        again._make(True)
        again._cancel()
        callbacks.pop()()
        assert released.wait(3)
        assert not again.busy
    finally:
        root.destroy()
