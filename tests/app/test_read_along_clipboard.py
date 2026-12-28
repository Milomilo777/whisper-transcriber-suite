"""The draft already contains logical text, including marks written by the author."""
from types import SimpleNamespace
import tkinter as tk
from unittest.mock import Mock

import pytest

from app.widgets import read_along


@pytest.mark.parametrize("text", [
    "\u202bمی\u200cروم\u00a0خانه\u202c",
    "می\u200cروم خانه",
    "قبل \u202a12:30\u202c بعد",
    "翻译 ภาษาไทย Tiếng Việt",
    "ordinary text",
])
def test_copy_draft_keeps_authored_text(text, monkeypatch):
    window = Mock()
    window.job = SimpleNamespace(draft_cues=[(0, 1, text), (1, 2, "end")])
    window.clipboard_get.return_value = text + "\r\nend"
    warning = Mock()
    monkeypatch.setattr(read_along, "notify", warning, raising=False)
    read_along.ReadAlongWindow.copy_all(window)
    window.clipboard_append.assert_called_once_with(text + "\nend")
    warning.assert_not_called()


@pytest.mark.parametrize("locked", [False, True])
def test_failed_draft_copy_is_visible_and_keeps_the_lines(locked, monkeypatch):
    window = Mock()
    lines = [(0, 1, "one"), (1, 2, "two")]
    window.job = SimpleNamespace(draft_cues=lines.copy())
    if locked:
        window.clipboard_clear.side_effect = tk.TclError("busy")
    window.clipboard_get.return_value = "one"
    warning = Mock()
    monkeypatch.setattr(read_along, "notify", warning, raising=False)
    read_along.ReadAlongWindow.copy_all(window)
    warning.assert_called_once_with(window, read_along._("Could not copy the transcript."), "warning")
    assert window.job.draft_cues == lines


def test_busy_clipboard_notice_leaves_reader_actions_accessible(monkeypatch):
    from app.widgets.notice import host_for

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    try:
        job = SimpleNamespace(file_path="talk.mp3", status="finished", draft_cues=[(0, 1, "خبر")])
        window = read_along.ReadAlongWindow(root, job)
        window.geometry("480x260")
        root.update()
        monkeypatch.setattr(window, "clipboard_clear", Mock(side_effect=tk.TclError("busy")))
        window.copy_all()
        root.update()
        notice = host_for(window).frame
        actions = window.open_button.master
        assert notice.winfo_ismapped() and actions.winfo_ismapped()
        assert notice.winfo_rooty() + notice.winfo_height() <= actions.winfo_rooty()
    finally:
        root.destroy()
