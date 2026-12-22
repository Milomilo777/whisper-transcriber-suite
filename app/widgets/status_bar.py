"""The line under the tabs that says what happened, in plain words, and the details behind it.

One quiet line: the last message worth telling (``say``), and a small "Show details" toggle that
opens the full log (``body`` holds the console). A problem gets rows of its own above that line,
marked with a sign and the danger colour, and stays until the person closes it: a routine message
never replaces it, and the details open with it until then. A batch of failures shows the newest
``MAX_PROBLEMS`` and how many came before; every one of them is in the details.

Which log messages come here is decided by ``app.domain.log_line``.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable

from app import rtl_layout, rtl_shaping
from app.i18n import _, display
from app.theme import fonts, tokens
from app.widgets.tooltip import bind_tooltip

MAX_PROBLEMS = 3
PROBLEM_MARK = "⚠"


def clip_to_width(text: str, width: int, measure: Callable[[str], int]) -> str:
    """``text`` cut at its end with an ellipsis so that it fits ``width`` pixels. No Tk."""
    if width <= 0 or measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if measure(text[:middle].rstrip() + "…") <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + "…"


class StatusBar(ttk.Frame):
    """``StatusBar(parent, details_open=..., on_details=save)``: pack it with ``side="bottom"``
    before the notebook, so a short window takes the room from the tab, not from this line."""

    def __init__(self, parent: tk.Misc, *, details_open: bool = False,
                 on_details: Callable[[bool], None] | None = None) -> None:
        super().__init__(parent)
        self._on_details = on_details
        self._open = bool(details_open)
        self._problems: list[str] = []
        self._text = ""
        self._opened_for_problem = False

        ttk.Separator(self, orient="horizontal").pack(fill="x")
        # A problem: rows above the line, only while there is one.
        self._problem_slot = ttk.Frame(self)
        self._problem_slot.pack(fill="x")
        self.problem_row = ttk.Frame(self._problem_slot)
        self.dismiss_button = ttk.Button(self.problem_row, text="×", width=3, command=self.dismiss)
        self.dismiss_button.pack(side="right", anchor="n")
        bind_tooltip(self.dismiss_button, lambda: _("Dismiss"))
        # One row per problem, newest first; the sign says "problem" without relying on the colour.
        self._rows: list[tuple[ttk.Frame, ttk.Label]] = []
        for _index in range(MAX_PROBLEMS):
            row = ttk.Frame(self.problem_row)
            ttk.Label(row, text=PROBLEM_MARK, foreground=tokens.themed(tokens.DANGER_TEXT)).pack(
                side="left", anchor="n", padx=(0, tokens.SPACE_SM))
            label = ttk.Label(row, foreground=tokens.themed(tokens.DANGER_TEXT), justify="left", anchor="w")
            label.pack(side="left", fill="x", expand=True)
            label.bind("<Configure>", self._rewrap, add="+")
            self._rows.append((row, label))

        line = ttk.Frame(self)
        line.pack(fill="x", padx=tokens.SPACE_LG, pady=tokens.SPACE_XS)
        self.toggle_link = ttk.Label(
            line, cursor="hand2", takefocus=True,
            foreground=tokens.themed(tokens.LINK), padding=(tokens.SPACE_SM, 2, 0, 2))
        self.toggle_link.pack(side="right")
        for sequence in ("<Button-1>", "<Return>", "<KP_Enter>", "<space>"):
            self.toggle_link.bind(sequence, self._on_toggle)
        fonts.link_font(self.toggle_link, "body")
        self._font = fonts.font(self, "body")
        # width=1: a long message is cut here; it must never widen the window or push the toggle out.
        self.message_label = ttk.Label(
            line, width=1, anchor="w", font=self._font, foreground=tokens.themed(tokens.TEXT_MUTED))
        self.message_label.pack(side="left", fill="x", expand=True)
        self.message_label.bind("<Configure>", lambda _e: self._fit(), add="+")
        self._clipped = False
        bind_tooltip(self.message_label, lambda: self._text if self._clipped else "")

        self.body = ttk.Frame(self)
        self._render_details()

    # ------------------------------------------------------------- messages
    @property
    def message(self) -> str:
        """The routine message on the line."""
        return self._text

    @property
    def problems(self) -> tuple[str, ...]:
        """The problems the person has not closed yet, oldest first."""
        return tuple(self._problems)

    def say(self, text: str, *, problem: bool = False) -> None:
        """Show ``text`` (one line; line breaks become spaces)."""
        if "\n" in text:
            text = " ".join(text.split())
        if not text.strip():
            return
        if not problem:
            if text != self._text:
                self._text = text
                self._fit()
            return
        if text in self._problems:
            self._problems.remove(text)  # the same one again: the newest place, not a second row
        self._problems.append(text)
        self._render_problems()
        if not self._open:
            # What led to it stands in the details. For now only: the choice stays as it was.
            self._opened_for_problem = True
            self._open = True
            self._render_details()

    def clear(self) -> None:
        """Empty the routine line; problems stay until they are closed."""
        if self._text:
            self._text = ""
            self._fit()

    def dismiss(self) -> None:
        """The × of the problem rows: the person has read them."""
        self._problems.clear()
        if self._opened_for_problem:
            self._opened_for_problem = self._open = False
            self._render_details()
        # Unmapping leaves the keyboard focus on the hidden button: hand it on.
        if str(self.tk.call("focus")) == str(self.dismiss_button):
            self.toggle_link.focus_set()
        self._render_problems()

    def _render_problems(self) -> None:
        if not self._problems:
            self.problem_row.pack_forget()
            self._problem_slot.configure(height=1)  # a frame keeps its height when its last child goes
            return
        shown = self._problems[-MAX_PROBLEMS:][::-1]
        earlier = len(self._problems) - len(shown)
        for index, (row, label) in enumerate(self._rows):
            if index >= len(shown):
                row.pack_forget()
                continue
            more = f"  (+{earlier})" if earlier and index == len(shown) - 1 else ""
            label.configure(text=display(shown[index] + more))
            if not row.winfo_manager():
                row.pack(fill="x")
        if not self.problem_row.winfo_manager():
            self.problem_row.pack(fill="x", padx=tokens.SPACE_LG, pady=(tokens.SPACE_XS, 0))

    def _rewrap(self, event: "tk.Event[tk.Misc]") -> None:
        width = int(event.width)
        if width > 1 and str(event.widget.cget("wraplength")) != str(width):
            event.widget.configure({"wraplength": width})

    def _fit(self) -> None:
        width = self.message_label.winfo_width()
        text = self._text
        self._clipped = False
        if width > 1:
            measure = tkfont.nametofont(self._font, root=self).measure
            if measure(text) > width:
                self._clipped = True
                # Cut the logical text: a shaped right-to-left line keeps its beginning.
                text = display(clip_to_width(rtl_shaping.logical(text), width - 4, measure), logical=True)
        if str(self.message_label.cget("text")) != text:
            self.message_label.configure(text=text)

    # -------------------------------------------------------------- details
    @property
    def details_open(self) -> bool:
        return self._open

    def _on_toggle(self, _event: object = None) -> str:
        self.set_details(not self._open)
        return "break"

    def set_details(self, open_: bool) -> None:
        if bool(open_) == self._open:
            return
        opened_for_problem, self._opened_for_problem = self._opened_for_problem, False
        self._open = bool(open_)
        self._render_details()
        if opened_for_problem:
            return  # closing what a problem opened: the remembered choice was "closed" already
        if self._on_details is not None:
            self._on_details(self._open)

    def _render_details(self) -> None:
        self.toggle_link.configure(text=_("Hide details ▾") if self._open else _("Show details ▸"))
        if self._open:
            self.body.pack(fill="x")
        else:
            self.body.pack_forget()


def build_status_bar(parent: tk.Misc, *, details_open: bool,
                     on_details: Callable[[bool], None]) -> StatusBar:
    """The bar, mirrored for a right-to-left interface (the console inside keeps its layout)."""
    bar = StatusBar(parent, details_open=details_open, on_details=on_details)
    rtl_layout.mirror_tree(bar)
    return bar


__all__ = ["MAX_PROBLEMS", "StatusBar", "build_status_bar", "clip_to_width"]
