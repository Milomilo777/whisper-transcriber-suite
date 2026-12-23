"""Copying out of read-only boxes whose text carries characters that only serve the drawing.

A right-to-left line is drawn with direction marks and, between Latin words, no-break spaces
(:func:`app.i18n.embed_rtl`); on Linux its letters are shaped. What leaves such a box (copy, cut,
the X11 selection that a middle click pastes) must be the text itself.
"""
from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from tkinter import font as tkfont
from typing import Any

from app.i18n import logical_part, longest_row, plain

Part = tuple[str, str]  # (as the box shows it, the text itself)
RTL_TAG = "right_to_left"


def _interface_parts(widget: tk.Text) -> list[Part]:
    """The lines of a box filled with interface texts, whose own text is not kept."""
    lines = widget.get("1.0", "end-1c").split("\n")
    return [(line + "\n", plain(line) + "\n") for line in lines]


def _selected(widget: tk.Text, parts: list[Part]) -> str:
    if not widget.tag_ranges("sel"):
        return ""
    # Lengths of the text, not Tk's indexes: Tk 8.6 counts an emoji as two characters.
    start = len(widget.get("1.0", "sel.first"))
    end = start + len(widget.get("sel.first", "sel.last"))
    out: list[str] = []
    at = 0
    for shown, text in parts:
        if at >= end:
            break
        if at + len(shown) > start:
            out.append(logical_part(shown, text, max(0, start - at), min(len(shown), end - at)))
        at += len(shown)
    return "".join(out)


def copy_the_text(widget: tk.Text, parts: Callable[[], list[Part]] | None = None,
                  copy: Callable[[str], Any] | None = None) -> None:
    """Make copy, cut and a middle click give the text itself. *parts*: what the box holds now
    (default: interface texts); *copy* puts a text on the clipboard."""
    read = parts or (lambda: _interface_parts(widget))
    held = ""

    def to_clipboard(text: str) -> None:
        widget.clipboard_clear()
        widget.clipboard_append(text)

    def on_copy(event: "tk.Event[Any]", cut: bool = False) -> str:
        text = _selected(widget, read())
        if text:
            (copy or to_clipboard)(text)
            if cut:  # takes nothing away from a disabled box
                widget.delete("sel.first", "sel.last")
        return "break"

    def primary(offset: str, length: str) -> str:
        # Tk asks for a long text piece by piece. Tcl cuts it: Tk 8.6 counts an emoji as two
        # characters, Tk 9 as one.
        nonlocal held
        if int(offset) == 0:
            held = _selected(widget, read())
        return str(widget.tk.call("string", "range", held, offset, int(offset) + int(length) - 1))

    widget.bind("<<Copy>>", on_copy)
    widget.bind("<<Cut>>", lambda event: on_copy(event, cut=True))
    for kind in ("STRING", "UTF8_STRING"):
        widget.selection_handle(primary, selection="PRIMARY", type=kind)


class ReadingText(tk.Text):
    """A read-only box that remembers the text behind what it shows."""

    def __init__(self, parent: tk.Misc, copy: Callable[[str], Any] | None = None, **options: Any) -> None:
        super().__init__(parent, **options)
        self._parts: list[Part] = []
        self.tag_configure(RTL_TAG, justify="right")
        self.bind("<Configure>", self._limit_rows, add="+")
        copy_the_text(self, lambda: self._parts, copy)

    def clear_text(self) -> None:
        self.delete("1.0", "end")
        self._parts.clear()

    def _limit_rows(self, event: "tk.Event[Any]") -> None:
        """Keep a right-to-left row so short that Tk draws it in one piece: the words of a longer
        one change places."""
        font = tkfont.Font(root=self, font=self.cget("font"))
        limit = longest_row(font.measure)
        room = int(event.width) - 2 * self.winfo_pixels(self.cget("padx"))
        margin = max(0, room - limit) if limit else 0
        self.tag_configure(RTL_TAG, lmargin1=margin, lmargin2=margin)

    def add_text(self, shown: str, text: str, tag: str = "", *, rtl: bool = False) -> None:
        """Append *shown*, the way *text* is drawn (:func:`app.i18n.logical_part`); *rtl*: at the right."""
        self.insert("end", shown, (tag, RTL_TAG) if rtl else tag)
        self._parts.append((shown, text))
