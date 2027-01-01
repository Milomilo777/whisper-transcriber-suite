"""Exercise the real, modeless viewer dialog under a virtual display."""
import time
import tkinter as tk
from types import SimpleNamespace

import pytest

from app import i18n
from app.dialogs import script_timing as ui
from app.theme import tokens
from core import media_audio


@pytest.fixture
def _isolate_transcriber_globals():
    pass


@pytest.mark.parametrize("locale,scale,theme", [("en", 1.33, "light"), ("fa", 2, "dark"), ("de", 2, "light")])
def test_script_dialog(tmp_path, monkeypatch, locale, scale, theme):
    root = tk.Tk()
    before = i18n.current_language(), tokens.current_theme()
    scaling = root.tk.call("tk", "scaling")  # X11 keeps it for the next root
    errors = []
    root.report_callback_exception = lambda *a: errors.append(a)
    try:
        i18n.set_language(locale)
        tokens.set_theme(theme)
        root.tk.call("tk", "scaling", scale)
        root.geometry("960x640")
        viewer = tk.Toplevel(root)
        viewer._closing = viewer._dirty = False
        viewer._chosen_audio_track = lambda: None
        viewer._app_config = lambda: {}
        viewer._export_source = viewer._ear = None
        viewer.segments = []
        viewer.vlc_player = SimpleNamespace(is_playing=lambda: False)
        viewer.media_path = str(tmp_path / "talk.wav")
        viewer.json_path = str(tmp_path / "talk.json")
        script = tmp_path / "سخن.txt"
        script.write_text("یادداشت‌های امروز\n这是第二行", encoding="utf8")
        for path in (viewer.media_path, viewer.json_path):
            with open(path, "wb") as stream:
                stream.write(b"[]")
        viewer._disk_stamp = ui.viewer_exports.file_stamp(viewer.json_path)
        monkeypatch.setattr(ui, "user_config_dir", lambda: tmp_path)
        monkeypatch.setattr(ui, "notify", lambda *a: None)
        monkeypatch.setattr(ui.filedialog, "askopenfilename", lambda **kw: str(script))
        monkeypatch.setattr(media_audio, "_probe", lambda *a: {"streams": [{}], "format": {"duration": 8}})
        root.update()

        def wait(dialog):
            deadline = time.monotonic()+8
            while dialog.winfo_exists() and dialog.busy and time.monotonic() < deadline and not errors:
                root.update()
                time.sleep(.01)
            root.update()
            assert not errors
            assert not dialog.winfo_exists() or not dialog.busy

        viewer._dirty = True
        ui.run(viewer)
        assert not getattr(viewer, "_script_dialog", None)
        viewer._dirty = False
        ui.run(viewer)
        dialog = viewer._script_dialog
        wait(dialog)
        print(locale, dialog.winfo_reqwidth(), dialog.winfo_reqheight())
        assert dialog.winfo_reqwidth() <= 960 and dialog.winfo_reqheight() <= 640
        assert dialog.pending == [0, 1]
        viewer._playhead_ms = lambda: 125
        dialog.mark(0)
        wait(dialog)
        dialog.close()
        ui.run(viewer)
        dialog = viewer._script_dialog
        wait(dialog)
        assert dialog.batch.marks[0] == (125, None)
        viewer._playhead_ms = lambda: 1234
        dialog.mark(1)
        wait(dialog)
        dialog.flag.invoke()
        dialog.skip.invoke()
        wait(dialog)
        assert not dialog.pending
        target = tmp_path / "new.srt"
        monkeypatch.setattr(ui.filedialog, "asksaveasfilename", lambda **kw: str(target))
        dialog.save.invoke()
        wait(dialog)
        assert target.read_text(encoding="utf8").splitlines() == [
            "1", "00:00:00,125 --> 00:00:01,234", "یادداشت‌های امروز"]

        # Unchecked suggestions: refused by default, taken only after a yes, and the next open line follows.
        target.unlink()
        script.write_text("one line\ntwo line\nthree line", encoding="utf8")
        viewer._script_dialog = None
        ui.run(viewer)
        dialog = viewer._script_dialog
        wait(dialog)
        assert "disabled" in dialog.save.state()
        dialog.batch.proposals.update({0: (100, 900), 1: (1000, 1900), 2: (2000, 2900)})
        dialog.show(0)
        dialog.accept.invoke()
        wait(dialog)
        assert dialog.index == 1 and dialog.pending == [1, 2]
        assert "disabled" not in dialog.save.state()
        answers = []
        monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: bool(answers.append(a) or len(answers) > 1))
        dialog.save.invoke()
        wait(dialog)
        assert not target.exists() and dialog.pending == [1, 2]
        dialog.save.invoke()
        for _i in range(3):
            wait(dialog)
        assert "00:00:02,000 --> 00:00:02,900" in target.read_text(encoding="utf8")
    finally:
        i18n.set_language(before[0])
        tokens.set_theme(before[1])
        root.tk.call("tk", "scaling", scaling)
        root.destroy()
