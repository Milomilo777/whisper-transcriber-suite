import time
import tkinter as tk
from tkinter import font, ttk

import pytest

from app.dialogs import translate_subtitles as ui
from core import subtitle_translate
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


def test_picker_remembers_only_success_and_reports_reuse(editor, tmp_path, monkeypatch):
    monkeypatch.setattr(subtitle_translate, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(ui, "Editor", lambda *args: None)
    errors, notices = [], []
    monkeypatch.setattr(ui.messagebox, "showerror", lambda title, msg, **kw: errors.append(msg))
    monkeypatch.setattr(ui.messagebox, "showinfo", lambda title, msg, **kw: notices.append(msg))
    monkeypatch.setattr(ui, "_", lambda text, **kw: "translated " + text.format(**kw))
    source = editor.draft.source

    def picker():
        ui.open_translation(editor, str(source))
        top = editor.winfo_children()[-1]
        widgets = top.winfo_children()[0].winfo_children()
        choice = next(w for w in widgets if isinstance(w, ttk.Combobox))
        button = next(w for w in widgets if isinstance(w, ttk.Button))
        spin(lambda: not button.instate(["disabled"]))
        return choice, button

    def spin(ready):
        deadline = time.monotonic() + 5
        while not ready() and time.monotonic() < deadline:
            editor.update()
            time.sleep(.01)
        assert ready()

    choice, button = picker()
    choice.set("fa")
    button.invoke()
    spin(lambda: not choice.winfo_exists())
    assert not notices
    draft = Draft.open(source, "fa")
    draft.keep(1, "خداحافظ", 0)
    source.write_bytes(source.read_bytes().replace(b"First", b"Changed"))
    choice, button = picker()
    assert choice.get() == ui.subtitle_language_label("Persian")
    choice.set("invalid!")
    button.invoke()
    spin(lambda: bool(errors))
    assert errors[0].startswith("translated ") and "es" in errors[0]
    choice.winfo_toplevel().destroy()
    choice, button = picker()
    assert choice.get() == ui.subtitle_language_label("Persian")
    button.invoke()
    spin(lambda: not choice.winfo_exists())
    assert len(notices) == 1 and notices[0].count("1") == 2
    choice, button = picker()
    choice.set("pt-br")
    button.invoke()
    spin(lambda: not choice.winfo_exists())
    assert picker()[0].get() == "pt-br"


def test_stale_writer_message_is_localized(editor, monkeypatch):
    errors = []
    monkeypatch.setattr(ui.messagebox, "showerror", lambda title, msg, **kw: errors.append(msg))
    monkeypatch.setattr(ui, "_", lambda text, **kw: "translated " + text)
    other = Draft.open(editor.draft.source, "fa", folder=editor.draft.database.parent)
    other.keep(0, "درود", 0)
    editor.box.insert("1.0", "سلام")
    editor.advance()
    wait(editor)
    assert errors[0].startswith("translated ") and "copy" in errors[0].lower()
    assert editor.box.get("1.0", "end-1c") == "سلام"
