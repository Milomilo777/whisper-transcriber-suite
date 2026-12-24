"""Ctrl+A selects everything in a field on Linux, and a paste takes its place; on a real Tk window."""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk

import pytest

from app import shortcuts

EMACS = ("<Control-Key-a>", "<Control-Lock-Key-A>")


@pytest.fixture
def x11(monkeypatch):
    """A window whose Tk has the keys and the paste of X11 (from tk.tcl, entry.tcl and text.tcl of Tk 8.6)."""
    try:
        root = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    root.event_delete("<<SelectAll>>", *EMACS)
    root.event_add("<<LineStart>>", *EMACS)
    root.tk.call("bind", "Text", "<<Paste>>", "%W insert insert [::tk::GetSelection %W CLIPBOARD]")
    root.tk.call("bind", "Entry", "<<Paste>>", "%W insert insert [::tk::GetSelection %W CLIPBOARD]")
    monkeypatch.setattr(sys, "platform", "linux")
    yield root
    root.destroy()


def _fields(root: tk.Tk):
    for make in (ttk.Entry, ttk.Combobox, ttk.Spinbox, tk.Entry, tk.Text):
        field = make(root)
        field.pack()
        field.insert("end" if make is not tk.Text else "1.0", "https://example.org/one")
        yield field


def _content(field) -> str:
    return field.get("1.0", "end-1c") if isinstance(field, tk.Text) else field.get()


def _clipboard(root: tk.Tk, answer: str) -> None:
    """What Tk finds on the clipboard: the real one belongs to every program that runs."""
    root.tk.call("proc", "::tk::GetSelection", "w {selection PRIMARY}", answer)


def _paste_over(root: tk.Tk, field) -> str:
    _clipboard(root, "return https://example.org/two")
    field.focus_force()
    root.update()
    field.event_generate("<Control-a>")
    field.event_generate("<<Paste>>")
    root.update()
    return _content(field)


def test_select_all_and_paste_leave_one_link(x11) -> None:
    shortcuts.select_all_with_ctrl_a(x11)
    for field in _fields(x11):
        assert _paste_over(x11, field) == "https://example.org/two", field.winfo_class()
    home = x11.event_info("<<LineStart>>")
    assert "<Key-Home>" in home and not any("a" in key.lower().split("-")[-1] for key in home)
    assert "<Control-Key-slash>" in x11.event_info("<<SelectAll>>")


def test_without_the_change_the_old_link_stays(x11) -> None:
    text = tk.Text(x11)
    text.pack()
    text.insert("1.0", "https://example.org/one")
    assert _paste_over(x11, text) == "https://example.org/twohttps://example.org/one"


def test_an_empty_clipboard_takes_nothing_away(x11) -> None:
    shortcuts.select_all_with_ctrl_a(x11)
    text = tk.Text(x11)
    text.pack()
    text.insert("1.0", "kept")
    text.tag_add("sel", "1.0", "end-1c")
    _clipboard(x11, "error {nothing there}")
    x11.report_callback_exception = lambda *_a: None  # type: ignore[method-assign]
    try:
        text.event_generate("<<Paste>>")
    except tk.TclError:
        pass
    assert text.get("1.0", "end-1c") == "kept"


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_the_keys_of_windows_and_macos_stay(x11, monkeypatch, platform) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    before = (x11.event_info(), x11.event_info("<<LineStart>>"), x11.event_info("<<SelectAll>>"),
              x11.tk.call("bind", "Text", "<<Paste>>"))
    shortcuts.select_all_with_ctrl_a(x11)
    assert before == (x11.event_info(), x11.event_info("<<LineStart>>"), x11.event_info("<<SelectAll>>"),
                      x11.tk.call("bind", "Text", "<<Paste>>"))
