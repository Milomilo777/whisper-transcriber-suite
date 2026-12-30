"""Windowed checks run only on the virtual test display."""
import json
import os
import pytest

from app import i18n
import time
import tkinter as tk
from types import SimpleNamespace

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
        dict(text="می‌روم", start=i*4, end=i*4+4, speaker="S") for i in range(2)]
    viewer._dirty = viewer._closing = False
    path = tmp_path / "字幕.json"
    path.write_text(json.dumps(viewer.segments), encoding="utf8")
    viewer.json_path = str(path)
    viewer._disk_stamp = ui.viewer_exports.file_stamp(str(path))
    viewer.media_path = str(tmp_path / "گفت‌وگو.wav")
    (tmp_path / "گفت‌وگو.wav").write_bytes(b"voice")
    root.history = SimpleNamespace(original_recording=lambda *args: 1)
    monkeypatch.setattr(ui.voices, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(ui, "ask_text", lambda *a: "می‌نا")
    jobs = []
    def file_job(work, name, done, path):
        jobs.append(path)
        work()
        done()
    viewer._run_file_job = file_job
    target = tmp_path / "สำเนา.json"
    monkeypatch.setattr(ui.filedialog, "asksaveasfilename", lambda **kw: str(target))
    monkeypatch.setattr(ui, "notify", lambda *args: None)
    a, b = [1., 0.] + [0.]*510, [0., 1.] + [0.]*510
    monkeypatch.setattr(ui, "prepare", lambda src, *a_: ([0,1], src.check(), [(a,a),(b,b)]))

    def wait_for(test):
        end = time.monotonic() + 6
        while not test() and time.monotonic() < end and not errors:
            root.update()
            time.sleep(.01)
        assert not errors and test()

    def open_dialog():
        dlg = ui.Review(viewer, [0,1])
        wait_for(lambda: not dlg.busy)
        dlg.project.set("جلسه‌ی ۱")
        root.update()
        print("geometry", dlg.winfo_width(), dlg.winfo_height())
        assert dlg.winfo_width() <= 960 and dlg.winfo_height() <= 640
        return dlg

    try:
        dlg = open_dialog()
        assert not ui.voices.catalog()
        dlg.remember.invoke()
        wait_for(lambda: not dlg.busy)
        assert dlg.suggestion == "می‌نا" and not dlg.accepted
        dlg.use.invoke()
        dlg.next.invoke()
        assert not dlg.suggestion and dlg.use.instate(["disabled"])
        assert dlg.accepted == {0:"می‌نا"}
        dlg.cancel()
        assert not target.exists()
        dlg = open_dialog()
        assert not dlg.accepted
        dlg.use.invoke()
        dlg.save.invoke()
        wait_for(lambda: not dlg.winfo_exists())
        assert jobs == [str(target)]
        assert [r["speaker"] for r in json.loads(target.read_bytes())] == ["می‌نا","S"]
        assert viewer.segments == json.loads(path.read_bytes())
        dlg = open_dialog()
        dlg.saved.current(0)
        dlg.refresh()
        dlg.forget.invoke()
        wait_for(lambda: not dlg.busy)
        assert not ui.voices.catalog() and not dlg.suggestion
        dlg.cancel()
        dlg = open_dialog()
        assert not dlg.suggestion
        dlg.cancel()
    finally:
        root.destroy()
        i18n.set_language(previous)
