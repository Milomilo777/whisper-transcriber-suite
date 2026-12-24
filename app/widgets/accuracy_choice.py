"""The Transcribe tab's Accuracy choice: radio buttons side by side, each with a short line under
it that says what it means here (fastest, most accurate) and whether it downloads something first.

A drop-down hid the three levels, and what each costs stood only in a hover text.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable, Sequence

from app import rtl_layout
from app.dpi import px
from app.theme import fonts, tokens

#: Fast, Balanced, Best, and the model picked in Advanced settings that is none of them.
SLOTS = 4
_CAPTION_WIDTH = 190  # px at 100 %: three of them fit the smallest window
_NARROW_CAPTION_WIDTH = 145  # with the fourth


class AccuracyChoice(ttk.Frame):
    """``show([(label, caption), ...])``; ``variable`` holds the picked label."""

    def __init__(self, parent: tk.Misc, variable: tk.StringVar, command: Callable[[], object]) -> None:
        super().__init__(parent)
        self.options: tuple[tuple[str, str], ...] = ()
        self._slots: list[tuple[ttk.Frame, ttk.Radiobutton, ttk.Label]] = []
        for _index in range(SLOTS):
            column = ttk.Frame(self)
            radio = ttk.Radiobutton(column, variable=variable, command=command)
            radio.pack(anchor="w")
            caption = ttk.Label(column, font=fonts.font(self, "caption"), justify="left",
                                foreground=tokens.themed(tokens.TEXT_MUTED))
            caption.pack(anchor="w", padx=(px(28), 0))  # under the text, not under the circle
            caption.bind("<Button-1>", lambda _e, button=radio: button.invoke())
            self._slots.append((column, radio, caption))

    def show(self, options: Sequence[tuple[str, str]]) -> None:
        """Show these choices; writes only what changed."""
        wanted = tuple(options)
        if wanted == self.options:
            return
        self.options = wanted
        wrap = px(_CAPTION_WIDTH if len(wanted) < SLOTS else _NARROW_CAPTION_WIDTH)
        for index, (column, radio, caption) in enumerate(self._slots):
            if index >= len(wanted):
                column.pack_forget()
                continue
            label, text = wanted[index]
            radio.configure(text=label, value=label)
            caption.configure(text=text, wraplength=wrap)
            if not column.winfo_manager():
                column.pack(**rtl_layout.pack_kw(column, side="left", anchor="n", padx=(0, tokens.SPACE_LG)))


__all__ = ["AccuracyChoice", "SLOTS"]
