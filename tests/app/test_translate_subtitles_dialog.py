import time
import tkinter as tk
from tkinter import font, ttk

import pytest

from app import shortcuts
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


@pytest.mark.parametrize("mac,modifier,hint", [(True, "Command", "⌘Return"), (False, "Control", "Ctrl+Enter")])
def test_editor_shortcuts_match_platform(editor, monkeypatch, mac, modifier, hint):
    monkeypatch.setattr(shortcuts, "is_mac", lambda: mac)
    # Record the sequences before Tk maps Command to a different modifier on X11.
    bindings = {}
    bind = tk.Misc.bind

    def record(widget, sequence=None, func=None, add=None):
        if func and sequence in ("<Command-f>", "<Control-f>", "<Command-Return>", "<Control-Return>"):
            bindings[widget, sequence] = func
            return
        return bind(widget, sequence, func, add)

    monkeypatch.setattr(tk.Misc, "bind", record)
    child = ui.Editor(editor, editor.draft)
    child.update()
    assert (child, f"<{modifier}-f>") in bindings
    assert (child.box, f"<{modifier}-Return>") in bindings
    assert len(bindings) == 2
    labels = [button.cget("text") for frame in child.winfo_children()
              for row in frame.winfo_children() for button in row.winfo_children()
              if isinstance(button, ttk.Button)]
    assert any(hint in label for label in labels)
    child.box.insert("1.0", "می‌روم")
    event = tk.Event()
    event.state = 0
    assert bindings[child.box, f"<{modifier}-Return>"](event) == "break"
    wait(child)
    assert child.draft.position == 1
    assert child.draft.lines[0].translation == "می‌روم"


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


def test_long_preview_keeps_the_start_when_resized(editor, tmp_path):
    text = "این سند " + "می‌روم " * 34 + "پایان"
    source = tmp_path / "long.srt"
    source.write_text(f"1\n00:00:00,000 --> 00:00:01,000\n{text}\n", encoding="utf8")
    dialog = ui.Editor(editor, Draft.open(source, "en", folder=tmp_path))
    dialog.update()
    tree = dialog.tree
    first = tree.set("0", "source")
    assert "…" in first
    # Windows marks each word, other systems the whole cell.
    marks = {0x202b: None, 0x202c: None}
    assert ui._cell("این سند").translate(marks) in first.translate(marks)
    assert "پایان" not in first
    assert dialog.draft.lines[0].original == text
    assert editor.tree.set("0", "source") == "First"
    dialog.geometry("620x480")
    dialog.update()
    assert len(tree.set("0", "source")) < len(first)
    dialog.box.insert("1.0", "This document " + "is long " * 40)
    dialog.advance()
    wait(dialog)
    assert tree.set("0", "target").startswith("This document")
    assert tree.set("0", "target").endswith("…")
    assert dialog.draft.lines[0].translation.count("is long") == 40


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


def test_parent_close_waits_for_edit(editor):
    root, draft = editor.master, editor.draft
    editor.box.insert("1.0", "می‌روم")
    closed = []
    assert ui.defer_close(root, lambda: closed.append(True))
    assert not closed
    wait_for = time.monotonic() + 5
    while not closed and time.monotonic() < wait_for:
        root.update()
        time.sleep(.01)
    assert closed and not editor.winfo_exists()
    assert Draft.open(draft.source, "fa", folder=draft.database.parent).lines[0].translation == "می‌روم"
    assert not ui.defer_close(root, lambda: None)


def test_conflict_close_requires_consent(editor, monkeypatch):
    answers = iter([False, True])
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: next(answers))
    draft = editor.draft
    Draft.open(draft.source, "fa", folder=draft.database.parent).keep(0, "سلام", 0)
    editor.box.insert("1.0", "درود")
    editor.close()
    wait(editor)
    assert editor.box.get("1.0", "end-1c") == "درود"
    editor.close()
    wait(editor)
    assert not editor.winfo_exists()
    assert Draft.open(draft.source, "fa", folder=draft.database.parent).lines[0].translation == "سلام"


def test_change_requires_explicit_snapshot(editor, monkeypatch):
    draft = editor.draft
    draft.source.write_bytes(b"changed")
    answers = iter([True, False, True, True])
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: next(answers))
    out = draft.source.with_name("نسخه.srt")
    monkeypatch.setattr(ui.filedialog, "asksaveasfilename", lambda **kw: str(out))
    editor.save()
    wait(editor)
    assert not out.exists() and not draft.source.with_suffix(".fa.srt").exists()
    editor.save()
    wait(editor)
    assert "First" in out.read_text("utf8")
    assert draft.source.read_bytes() == b"changed"


def test_app_exit_closes_nested_editor_after_pending_keep(editor):
    root, draft = editor.master, editor.draft
    viewer = tk.Toplevel(root)
    child = ui.Editor(viewer, draft)
    editor.destroy()
    child.box.insert("1.0", "می‌روم")
    child.advance()
    assert ui.defer_close(root, viewer.destroy)
    deadline = time.monotonic() + 5
    while viewer.winfo_exists() and time.monotonic() < deadline:
        root.update()
        time.sleep(.01)
    assert not viewer.winfo_exists()
    assert Draft.open(draft.source, "fa", folder=draft.database.parent).position == 1


def test_copy_marks_follow_kept_edits(editor, tmp_path):
    source = tmp_path / "copies.srt"
    source.write_text("1\n00:00:00,000 --> 00:00:05,000\nThe first sentence.\n\n"
                      "2\n00:00:06,000 --> 00:00:11,000\nThe next sentence.\n")
    dialog = ui.Editor(editor.master, Draft.open(source, "fa", folder=tmp_path))
    dialog.update()
    for line in dialog.draft.lines:
        dialog.box.insert("1.0", line.original)
        dialog.advance()
        wait(dialog)
    assert "Check the translation" in dialog.status.get()
    assert all(dialog.tree.set(str(i), "time").startswith("⚠") for i in range(2))
    dialog.box.delete("1.0", "end")
    dialog.box.insert("1.0", "او می‌گوید")
    dialog._keep(0)
    wait(dialog)
    assert "Check the translation" not in dialog.status.get()
    assert not any(dialog.tree.set(str(i), "time").startswith("⚠") for i in range(2))


def test_source_warning_fits_above_actions_when_resized(editor):
    warning = "Diese Zeile entspricht dem Original. Prüfen Sie die Übersetzung. " * 2
    editor.status.set("1 / 6\n" + warning + "\nToo long to read in time")
    body = editor.tree.master
    label = next(widget for row in body.winfo_children() for widget in row.winfo_children()
                 if isinstance(widget, ttk.Label) and str(widget.cget("textvariable")) == str(editor.status))
    for width in (570, 900):
        editor.geometry(f"{width}x560")
        editor.update()
        probe = ttk.Label(editor, text=editor.status.get(), wraplength=label.winfo_width() - 2)
        assert label.winfo_height() >= probe.winfo_reqheight()
        if width == 570:
            assert probe.winfo_reqheight() > 3 * font.nametofont("TkDefaultFont").metrics("linespace")
        for button in label.master.winfo_children():
            if isinstance(button, ttk.Button):
                assert button.winfo_ismapped()
                assert button.winfo_y() >= label.winfo_y() + label.winfo_height()
        probe.destroy()


def test_search_field_shrinks_before_navigation_buttons(editor):
    body = editor.tree.master
    bar = next(row for row in body.winfo_children()
               if any(isinstance(w, ttk.Entry) for w in row.winfo_children()))
    search, *buttons = bar.winfo_children()
    buttons[-1].configure(text="Nächste unübersetzte Zeile")
    editor.update()
    width = sum(b.winfo_reqwidth() for b in buttons) + 110
    for size in (width, width + 350):
        editor.geometry(f"{size}x560")
        editor.update()
        assert search.winfo_ismapped() and search.winfo_width() >= 40
        for button in buttons:
            assert button.winfo_ismapped()
            assert button.winfo_width() >= button.winfo_reqwidth()


def test_machine_review(editor, monkeypatch):
    monkeypatch.setattr(ui.tt, "missing", lambda *a: [])
    monkeypatch.setattr(ui.tt, "install", lambda *a: None)
    monkeypatch.setattr(ui.tt, "run", lambda root, d, lang, stop, progress:
                        ui.tt.fill(d, lang, lambda _: "سلام", stop, progress))
    editor.box.insert("1.0", "می‌روم")
    editor.origin.set("English")
    editor.fill.invoke()
    wait(editor)
    assert editor.draft.lines[0].translation == "می‌روم"
    editor._keep(1)
    wait(editor)
    assert editor.draft.lines[1].machine == "en"
    editor._keep(0)
    wait(editor)
    assert editor.draft.lines[1].machine == "en"
    questions = []
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: questions.append(kw["default"]))
    editor.save()
    wait(editor)
    assert questions == ["no"]
    editor._keep(1)
    wait(editor)
    editor.advance()
    wait(editor)
    assert not editor.draft.lines[1].machine


def test_clear_machine_keeps_current_edit(editor, monkeypatch):
    editor.draft.suggest(0, "en", "First draft")
    editor.draft.suggest(1, "en", "Second draft")
    editor._show()
    editor.box.insert("end", " edited")
    questions = []
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: questions.append(kw["default"]) or True)
    editor.clear_machine.invoke()
    wait(editor)
    assert questions == ["no"]
    assert [line.translation for line in editor.draft.lines] == ["First draft edited", ""]
    assert not any(line.machine for line in editor.draft.lines)


def test_missing_deno_shows_its_button(editor, monkeypatch):
    from types import SimpleNamespace

    from app.app import App
    from core import js_runtime

    events = []
    button = ttk.Button(editor.master)
    page = SimpleNamespace(js_runtime_button=button)
    page.update_js_runtime_prompt = lambda url="": App.update_js_runtime_prompt(page, url)
    editor.app_root.offer_js_runtime = lambda: App.offer_js_runtime(page)
    found = [None]
    monkeypatch.setattr(js_runtime, "find_deno", lambda: found[0])
    monkeypatch.setattr(ui.tt, "find_deno", lambda: found[0])
    monkeypatch.setattr(ui.messagebox, "showerror",
                        lambda title, message, **kw: events.append((message, button.winfo_manager())))
    page.update_js_runtime_prompt()
    assert not button.winfo_manager()  # No link and no hint yet.
    editor.origin.set("English")
    editor.fill.invoke()
    wait(editor)
    assert events == [("TinyTranslate needs Deno. Install it on the Download tab.", "pack")]
    page.update_js_runtime_prompt("https://example.org/video")
    assert button.winfo_manager()  # Another link does not take it away.
    found[0] = "deno"
    page.update_js_runtime_prompt()
    assert not button.winfo_manager()


def test_offline_and_decline(editor, monkeypatch):
    monkeypatch.setattr(ui.tt, "missing", lambda *a: ["models/en.ttpack.gz"])
    monkeypatch.setattr(ui.tt, "install", lambda *a: pytest.fail("unexpected download"))
    errors, prompts = [], []
    monkeypatch.setattr(ui.messagebox, "showerror", lambda title, message, **kw: errors.append(message))
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda title, message, **kw: prompts.append(message))
    editor.origin.set("English")
    monkeypatch.setattr(ui.offline, "is_offline", lambda: True)
    editor.fill.invoke()
    wait(editor)
    assert "en.ttpack.gz" in errors[0] and not prompts
    monkeypatch.setattr(ui.offline, "is_offline", lambda: False)
    editor.fill.invoke()
    wait(editor)
    assert "3.4 MB" in prompts[0] and "Apache-2.0" in prompts[0]
    assert editor.draft.empty == 2
