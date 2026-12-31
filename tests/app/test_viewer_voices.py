"""Windowed checks run only on the virtual test display."""
import json
import os
import time
import tkinter as tk
from types import SimpleNamespace

import pytest

from app import i18n
from app.dialogs import viewer_voices as ui


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="Needs a test display")
def test_dialog(tmp_path, monkeypatch):
    previous = i18n.current_language()
    i18n.set_language(os.environ.get("WTS_UI_LANGUAGE", "en"))
    root = tk.Tk()
    if i18n.current_language() == "de":
        root.tk.call("tk", "scaling", 2.0)
    errors = []
    root.report_callback_exception = lambda *args: errors.append(args)
    viewer = tk.Toplevel(root)
    viewer.segments = viewer._saved_segments = [
        dict(text="می‌روم", start=i*4, end=i*4+4, speaker=f"Speaker {i//3+1}") for i in range(12)]
    viewer._dirty = viewer._closing = False
    path = tmp_path / "字幕.json"
    path.write_text(json.dumps(viewer.segments), encoding="utf8")
    viewer.json_path = str(path)
    viewer._disk_stamp = ui.viewer_exports.file_stamp(str(path))
    viewer.media_path = str(tmp_path / "گفت‌وگو.wav")
    (tmp_path / "گفت‌وگو.wav").write_bytes(b"voice")
    root.history = SimpleNamespace(original_recording=lambda *args: 1)
    monkeypatch.setattr(ui.voices, "user_data_dir", lambda: tmp_path)
    edits = []
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **k: True)
    viewer._apply_speaker_names = lambda names, **kw: edits.append(names) or True
    a, b = [1., 0.] + [0.]*510, [0., 1.] + [0.]*510
    c, d = [.99,.1] + [0.]*510, [.1,.99] + [0.]*510
    pairs = [(a,a),(a,c),(c,a),(b,b),(b,d),(d,b),(a,a),(b,b),None,(a,a),None,(a,c)]
    monkeypatch.setattr(ui, "prepare", lambda src, saved, cues, stop: (*ui.voices.plan(cues), src.check(), pairs))

    def wait_for(test):
        end = time.monotonic() + 6
        while not test() and time.monotonic() < end and not errors:
            root.update()
            time.sleep(.01)
        assert not errors and test(), errors

    def open_dialog():
        dlg = ui.Review(viewer)
        wait_for(lambda: not dlg.busy)
        root.update()
        assert dlg.winfo_width() <= 960 and dlg.winfo_height() <= 640
        return dlg

    try:
        viewer.segments = [dict(c, speaker="می‌نا") if i < 3 else c for i,c in enumerate(viewer.segments)]
        dlg = open_dialog()
        assert not ui.voices.catalog()
        monkeypatch.setattr(ui, "ask_text", lambda *args: "Speaker 2")
        dlg.actions[3].invoke()
        assert not ui.voices.catalog()
        dlg.actions[1].invoke()
        wait_for(lambda: not dlg.busy)
        assert not any(t.get() for t in dlg.ticks.values()) and ui.voices.catalog()["Default"][0].name == "می‌نا"
        dlg.cancel()
        viewer.segments = viewer._saved_segments
        ui.voices.remember("Default", "Lina", b)
        dlg = open_dialog()
        assert set(dlg.ticks) == {"Speaker 1","Speaker 2","Speaker 4"}
        assert dlg.results["Speaker 4"].mixed and dlg.results["Speaker 4"].lines == {9, 11}
        assert dlg.results["Speaker 3"].mixed
        dlg.ticks["Speaker 1"].set(True)
        dlg.refresh()
        dlg.cancel()
        assert not edits
        dlg = open_dialog()
        assert not any(t.get() for t in dlg.ticks.values())
        for tick in dlg.ticks.values():
            tick.set(True)
        dlg.refresh()
        dlg.save.invoke()
        wait_for(lambda: not dlg.winfo_exists())
        assert edits == [{0:"می‌نا",1:"می‌نا",2:"می‌نا",3:"Lina",4:"Lina",5:"Lina",9:"می‌نا",11:"می‌نا"}]
        assert viewer.segments == json.loads(path.read_bytes())
        dlg = open_dialog()
        assert dlg.forget.instate(["disabled"])
        for _i in range(2):
            dlg.saved.current(1)
            dlg.refresh()
            dlg.forget.invoke()
            wait_for(lambda: not dlg.busy)
        assert not ui.voices.catalog() and not dlg.ticks
        dlg.cancel()
        dlg = open_dialog()
        assert not dlg.ticks
        dlg.cancel()
    finally:
        root.destroy()
        i18n.set_language(previous)


def test_interleaved_guest():
    def pair(x, y):
        return ([x, y] + [0.] * 510,) * 2

    host = pair(1., 0.)
    profile = SimpleNamespace(id=1, vector=host[0])
    rows = [dict(start=i*4, end=i*4+4, speaker="S") for i in range(11)]
    review = SimpleNamespace(project="P", catalog={"P": [profile]}, draw=lambda _: None,
                             run=lambda work, done: results.update(work()))
    for guest in [pair(0., 1.), pair(.6, -.8), None, host]:
        results = {}
        review.labels, _ = ui.voices.plan(rows)
        review.pairs = [pair(.6, .8)] + [pair(1., i/100) for i in range(1, 10)]
        review.pairs.insert(4, guest)
        ui.Review.score(review)
        result = results["S"]
        if guest == host:
            assert result.key == 1 and result.lines == set(range(11))
        else:
            # The third guest contradicts row 0 only, so neither of them is proven.
            left_out = {0, 4} if guest and guest[0][0] else {4}
            assert result.key == 1 and result.mixed and result.lines == set(range(11)) - left_out
