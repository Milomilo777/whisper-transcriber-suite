"""A translation may finish opening while its owner is asking to close."""
from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv, translate_subtitles as ui
from tests.app.test_ai_app_exit_recovery import _exit_environment, _memory_viewer, _ExitReached
from tests.app.test_translate_subtitles_dialog import editor


@pytest.mark.parametrize("where", ["before", "load", "loaded", "warning", "notice", "open"])
def test_delayed_language_picker_cannot_open_on_closing_window(editor, monkeypatch, where):
    jobs = []
    opened = []
    monkeypatch.setattr(ui, "_worker", lambda parent, work, done: jobs.append(done))
    monkeypatch.setattr(ui, "Editor", lambda *args: opened.append(args))
    editor._closing = where == "before"
    before = editor.winfo_children()
    ui.open_translation(editor, str(editor.draft.source))
    if where == "before":
        assert editor.winfo_children() == before
        return
    picker = editor.winfo_children()[-1]
    widgets = picker.winfo_children()[0].winfo_children()
    choices = next(w for w in widgets if isinstance(w, ttk.Combobox))
    start = next(w for w in widgets if isinstance(w, ttk.Button))
    jobs.pop()("", None)
    choices.set("fa")
    editor._closing = where == "load"
    start.invoke()
    if where == "load":
        assert not jobs
        return

    def dismiss(*args, **kw):
        editor._closing = True

    monkeypatch.setattr(ui.messagebox, "showinfo", dismiss)
    monkeypatch.setattr(ui.messagebox, "showwarning", dismiss)
    draft = SimpleNamespace(damaged=where == "warning", carried=1 if where == "notice" else None, empty=0)
    editor._closing = where == "loaded"
    jobs.pop()(draft, None)
    assert opened == ([(editor, draft, None, None)] if where == "open" else [])


@pytest.mark.parametrize("late", [False, True])
def test_cancelled_editor_keep_resets_forced_exit(monkeypatch, late):
    from app import app as app_module

    state = _memory_viewer()
    state._ai_pending_result = None
    App, app = _exit_environment(monkeypatch, state)
    app.app_config["minimise_to_tray"] = True
    app.tray = SimpleNamespace(is_supported=lambda: True)
    app.on_exit = lambda: App.on_exit(app)
    app.log = Mock()
    app.withdraw = Mock()
    waiting = []
    children = []
    editor = SimpleNamespace(master=app, app_root=app, close=lambda cb, **kw: waiting.append(cb))
    monkeypatch.setattr(ui, "_editors", children)
    if late:
        monkeypatch.setattr(app_module, "_finish_viewer_exports", lambda _: children.append(editor))
    else:
        children.append(editor)
    App.on_exit(app)
    assert len(waiting) == 1 and not app._closing and not app._exit_from_tray
    # A failed keep never runs the continuation. X must still minimise.
    App.on_exit(app)
    app.withdraw.assert_called_once()
    # A successful continuation retains the explicit Exit command.
    children.clear()
    monkeypatch.setattr(app_module, "_finish_viewer_exports", lambda _: None)
    with pytest.raises(_ExitReached):
        waiting[0]()


def test_viewer_checks_for_translation_opened_during_prompt(monkeypatch):
    owner = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    owner._closing = owner._dirty = False
    owner._cue_drafts = set()
    owner._vlc_bind_id = owner.vlc_seek_after = owner._find_dialog = None
    owner.vlc_player = owner.vlc_instance = None
    owner.master = SimpleNamespace(after=Mock())
    owner.destroy = Mock()
    children = []
    pending = Mock()
    monkeypatch.setattr(ui, "_editors", children)

    def question(*args):
        if not children:
            children.append(SimpleNamespace(master=owner, app_root=owner.master, close=pending))
        return True

    monkeypatch.setattr(tv, "_confirm_completed_results", question)
    owner._on_close()
    assert pending.call_count == 1 and not owner._closing and not owner.destroy.called


def test_pending_picker_goes_away_before_slow_player_teardown(editor, monkeypatch):
    monkeypatch.setattr(ui, "_worker", lambda *args: None)
    ui.open_translation(editor, str(editor.draft.source))
    picker = editor.winfo_children()[-1]
    assert picker.winfo_exists()
    monkeypatch.setattr(ui, "_editors", [])
    monkeypatch.setattr(tv, "_confirm_completed_results", lambda *_: True)
    editor._dirty = False
    editor._keep_open_for_cue_draft = lambda: False
    editor._on_close = lambda: None
    editor._vlc_bind_id = editor.vlc_seek_after = editor._find_dialog = None
    editor.vlc_player = editor.vlc_instance = editor._speech_cancel = None
    editor._close_sound = lambda: None
    # The viewer can stay alive after the close command, e.g. while VLC stops.
    monkeypatch.setattr(editor, "destroy", Mock())
    tv.TranscriptViewer._on_close(editor)
    assert editor._closing and editor.winfo_exists() and not picker.winfo_exists()


@pytest.mark.parametrize("first", ["editor", "viewer", "app"])
@pytest.mark.parametrize("failed", [False, True])
def test_parent_exit_survives_pending_editor_close(editor, monkeypatch, first, failed):
    root, draft = editor.master, editor.draft
    viewer = tk.Toplevel(root)
    child = ui.Editor(viewer, draft)
    editor.destroy()
    jobs, finished = [], []
    monkeypatch.setattr(ui, "_worker", lambda parent, work, done: jobs.append((work, done)))
    monkeypatch.setattr(ui.messagebox, "askyesno", lambda *a, **kw: False)
    child.box.insert("1.0", "می‌روم")
    if first == "editor":
        child.close()
    elif first == "viewer":
        assert ui.defer_close(viewer, lambda: finished.append("viewer"))
    else:
        assert ui.defer_close(root, lambda: finished.append("app"))
    assert ui.defer_close(root, lambda: finished.append("app"))
    assert ui.defer_close(viewer, lambda: finished.append("viewer"))
    assert len(jobs) == 1 and not finished
    work, done = jobs.pop()
    if failed:
        done(None, OSError())
        assert not finished and child.winfo_exists() and not child._closing
        assert child.box.get("1.0", "end-1c") == "می‌روم"
        child.close()
        work, done = jobs.pop()
    done(work(), None)
    assert not child.winfo_exists()
    assert finished == ([] if failed else ["app"])


@pytest.mark.parametrize("phase", ["confirm", "save_as"])
def test_close_waits_through_the_whole_save_dialog(editor, monkeypatch, tmp_path, phase):
    jobs, callbacks, finished = [], [], []
    monkeypatch.setattr(ui, "_worker", lambda parent, work, done: jobs.append((work, done)))
    real_after = editor.after
    def schedule(delay, action, *args):
        if delay == 25:
            callbacks.append(action)
            return "queued"
        return real_after(delay, action, *args)
    monkeypatch.setattr(editor, "after", schedule)

    def pump(*args, **kwargs):
        if callbacks:
            callbacks.pop(0)()
        assert editor.winfo_exists() and not finished
        return True

    monkeypatch.setattr(ui.messagebox, "askyesno", pump)
    monkeypatch.setattr(ui.messagebox, "showerror", pump)
    monkeypatch.setattr(ui.filedialog, "asksaveasfilename",
                        lambda **kw: pump() and str(tmp_path / "bài nói.srt"))
    editor.box.insert("1.0", "سلام")
    editor.save()
    assert ui.defer_close(editor.master, lambda: finished.append(True))
    work, done = jobs.pop()
    done(work(), None)
    if phase == "save_as":
        work, done = jobs.pop()
        done(None, OSError())
    assert not finished and editor.winfo_exists()
    work, done = jobs.pop()
    saved = work()
    done(saved, None)
    for callback in callbacks[:]:
        callback()
    assert finished == [True] and not editor.winfo_exists()
    assert "سلام" in saved.read_text(encoding="utf-8-sig")


def test_editor_can_retry_when_the_keep_thread_cannot_start(editor, monkeypatch):
    editor.box.insert("1.0", "中文")
    finished = []
    questions = []
    with monkeypatch.context() as patch:
        patch.setattr(ui.messagebox, "askyesno", lambda title, body, **kw: questions.append(body) or False)
        patch.setattr(ui.threading.Thread, "start", Mock(side_effect=RuntimeError("no worker")))
        assert ui.defer_close(editor.master, lambda: finished.append(True))
        assert not finished and not editor._closing and not editor.busy
        assert editor.box.get("1.0", "end-1c") == "中文"
        assert questions[0].startswith(ui._("Something went wrong."))
    editor.close()
    from tests.app.test_translate_subtitles_dialog import wait
    wait(editor)
    assert not editor.winfo_exists() and not finished
