import time
import tkinter as tk
from tkinter import font, ttk

import pytest

from app.dialogs import translate_subtitles as ui
from core.subtitle_translate import Draft


def wait(window):
    end = time.monotonic() + 8
    while window.busy and time.monotonic() < end:
        window.update()
        time.sleep(.01)
    window.update()
    assert not window.busy


@pytest.fixture
def editor(tmp_path, monkeypatch):
    root = tk.Tk()
    root.withdraw()
    monkeypatch.setattr(ui.messagebox, "showerror", lambda *a, **k: pytest.fail(str(a)))
    source = tmp_path / "test.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:01,000\nFirst\n\n"
                      "2\n00:00:02,000 --> 00:00:03,000\nSecond\n")
    dialog = ui.Editor(root, Draft.open(source, "fa", folder=tmp_path))
    root.update()
    yield dialog
    root.destroy()


def test_keep_find_and_save(editor, monkeypatch):
    editor.box.insert("1.0", "می‌روم")
    editor.advance()
    wait(editor)
    assert editor.draft.position == 1
    assert editor.box.get("1.0", "end-1c") == ""
    questions = []
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **k: questions.append(a))
    editor.save()
    wait(editor)
    assert len(questions) == 1
    assert not editor.draft.source.with_suffix(".fa.srt").exists()
    editor.find("می‌روم")
    wait(editor)
    assert editor.box.get("1.0", "end-1c") == "می‌روم"
    editor.find("")
    wait(editor)
    assert editor.draft.position == 1
    editor.box.insert("1.0", "درود")
    editor.save()
    wait(editor)
    assert len(questions) == 1
    assert "درود" in editor.draft.source.with_suffix(".fa.srt").read_text("utf8")


def test_write_failure_keeps_editor(editor, monkeypatch):
    errors = []
    monkeypatch.setattr(ui.messagebox, "showerror", lambda *a, **k: errors.append(a))
    monkeypatch.setattr(editor.draft, "keep", lambda *a: (_ for _ in ()).throw(OSError("full")))
    editor.box.insert("1.0", "سلام")
    editor.advance()
    wait(editor)
    assert errors and editor.draft.position == 0
    assert editor.box.get("1.0", "end-1c") == "سلام"
    assert str(editor.box.cget("state")) == "normal"


def test_time_fits_with_warning(editor):
    face = font.Font(root=editor, font=ttk.Style(editor).lookup("Treeview", "font"))
    assert editor.tree.column("time", "width") >= face.measure("⚠ 00:00:00,000") + 12
