"""Small dialogs: button order, focus, plurals and language names (needs a desktop)."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.dialogs import ask_text as ask_text_mod
from app.dialogs import search_dialog, statistics
from app.widgets import platform as platform_mod


@pytest.fixture
def root():
    window = tk.Tk()
    window.geometry("300x200+50+50")
    window.update()
    yield window
    if window.winfo_exists():
        window.destroy()


def _find(widget: tk.Misc, kind: type) -> list[Any]:
    found = [widget] if isinstance(widget, kind) else []
    for child in widget.winfo_children():
        found += _find(child, kind)
    return found


def _button(dialog: tk.Misc, text: str) -> Any:
    return next(b for b in _find(dialog, ttk.Button) if str(b.cget("text")) == text)


def _drive(root: tk.Tk, act: Any) -> None:
    """Run ``act(dialog)`` once the dialog opened by the next call is up."""
    def later() -> None:
        dialog = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
        act(dialog)
    root.after(300, later)


def test_ask_text_returns_the_typed_name(root):
    def act(dialog: tk.Toplevel) -> None:
        entry = _find(dialog, ttk.Entry)[0]
        assert entry.get() == "Speaker 1"
        assert entry.selection_present()  # typing replaces the old name
        entry.delete(0, "end")
        entry.insert(0, "\u0633\u0627\u0631\u0627")
        _button(dialog, "OK").invoke()

    _drive(root, act)
    answer = ask_text_mod.ask_text(root, "Rename speaker", "New name:", initial="Speaker 1")
    assert answer == "\u0633\u0627\u0631\u0627"


def test_ask_text_cancelled_is_none_not_empty(root):
    _drive(root, lambda dialog: _button(dialog, "Cancel").invoke())
    assert ask_text_mod.ask_text(root, "Rename speaker", "New name:", initial="x") is None


@pytest.mark.parametrize(("system", "expected"), [
    ("win32", ["OK", "Cancel"]), ("darwin", ["Cancel", "OK"]), ("linux", ["Cancel", "OK"])])
def test_ask_text_button_order_follows_the_platform(root, monkeypatch, system, expected):
    monkeypatch.setattr(platform_mod, "sys", SimpleNamespace(platform=system))
    seen: list[str] = []

    def act(dialog: tk.Toplevel) -> None:
        dialog.update_idletasks()
        buttons = sorted(_find(dialog, ttk.Button), key=lambda b: b.winfo_x())
        seen.extend(str(b.cget("text")) for b in buttons)
        dialog.destroy()

    _drive(root, act)
    assert ask_text_mod.ask_text(root, "Rename speaker", "New name:") is None
    assert seen == expected


def test_search_opens_only_a_selected_result(root, monkeypatch):
    monkeypatch.setattr(search_dialog.SearchDialog, "_reindex", lambda self: None)
    dialog = search_dialog.SearchDialog(cast(Any, root))
    try:
        assert dialog._open_btn.instate(["disabled"])
        dialog.tree.insert("", "end", iid="0", values=("a.mp3", "00:01", "hello"))
        dialog.tree.selection_set("0")
        dialog.update()
        assert dialog._open_btn.instate(["!disabled"])
        dialog.tree.delete("0")
        dialog.update()
        assert dialog._open_btn.instate(["disabled"])
    finally:
        dialog.destroy()


def test_a_match_far_into_the_line_is_shown():
    text = "word " * 40 + "treasure at the end"
    shown = search_dialog.text_from_match(text, "Treasure")
    assert shown.startswith("\u2026 ") and "treasure at the end" in shown and len(shown) < 80
    assert search_dialog.text_from_match("a short line", "line") == "a short line"
    assert search_dialog.text_from_match(text, "absent") == text
    assert search_dialog.text_from_match(text, "") == text


def test_statistics_name_the_languages(root):
    root.history = SimpleNamespace(stats=lambda: {
        "downloads_finished": 0, "downloads_total": 0, "transcriptions_finished": 4,
        "transcriptions_total": 4, "transcription_minutes": 1.5, "top_languages": [("en", 3), ("zz", 1)],
    })
    statistics.show_statistics(cast(Any, root))
    dialog = next(w for w in root.winfo_children() if isinstance(w, tk.Toplevel))
    texts = [str(label.cget("text")) for label in _find(dialog, ttk.Label)]
    assert "English (3), zz (1)" in texts
    assert "1.5 min" in texts
