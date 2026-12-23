"""The line under the tabs that says what happened, in plain words, and the details behind it.

One quiet line: the last message worth telling (``say``), and a small "Show details" toggle that
opens the full log (``body`` holds the console). A problem gets rows of its own above that line,
marked with a sign and the danger colour, and stays until the person closes it or a later job for
the same file ends well (``settle``): a routine message never replaces it. The older routine message goes when a problem comes: "Saved 4 files" under a
failure read as its result. The details open only when the person opens them. A batch of failures shows the newest
``MAX_PROBLEMS`` (one in a low window: the tab above needs the room) and how many came before. A
row has at most ``PROBLEM_LINES`` lines; the whole text is in the details and on hover.

Which log messages come here is decided by ``app.domain.log_line``.
"""
from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable

from app import rtl_layout
from app.i18n import PDF, _, closed_mark, display, display_part, one_row, plain
from app.dpi import px
from app.theme import fonts, tokens
from app.widgets.disclosure import make_link
from app.widgets.tooltip import bind_tooltip

MAX_PROBLEMS = 3
PROBLEM_LINES = 2
#: Client height at 96 dpi under which one problem is shown (1366x768 at 150 % has about 450).
_LOW_WINDOW = 600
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


def line_count(text: str, width: int, measure: Callable[[str], int]) -> int:
    """How many lines a label with ``wraplength=width`` needs for ``text``: a break at a space, or
    inside a word (a path) that is longer than a line. No Tk."""
    lines, start = 1, 0
    while start < len(text):
        end = start + len(clip_end(text[start:], width, measure))
        if end >= len(text):
            break
        space = text.rfind(" ", start + 1, end + 1)
        start = space + 1 if space > start else end
        lines += start < len(text)
    return lines


def clip_end(text: str, width: int, measure: Callable[[str], int]) -> str:
    """The longest beginning of ``text``, one character at least, that fits ``width``. No Tk."""
    low, high = 1, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if measure(text[:middle]) <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def clip_to_lines(text: str, suffix: str, width: int, lines: int, measure: Callable[[str], int]) -> str:
    """``text + suffix``, the text cut with an ellipsis so that both fit ``lines`` lines. No Tk."""
    if width <= 1 or line_count(text + suffix, width, measure) <= lines:
        return text + suffix
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if line_count(text[:middle].rstrip() + "…" + suffix, width, measure) <= lines:
            low = middle
        else:
            high = middle - 1
    return text[:low].rstrip() + "…" + suffix


def _same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


class StatusBar(ttk.Frame):
    """``StatusBar(parent, details_open=..., on_details=save)``: pack it with ``side="bottom"``
    before the notebook, so a short window takes the room from the tab, not from this line."""

    def __init__(self, parent: tk.Misc, *, details_open: bool = False,
                 on_details: Callable[[bool], None] | None = None) -> None:
        super().__init__(parent)
        self._on_details = on_details
        self._open = bool(details_open)
        self._problems: list[str] = []
        self._about: dict[str, tuple[str, float]] = {}  # a problem -> its file, when it was told
        self._text = ""

        self._font = fonts.font(self, "body")
        self._row_limit = MAX_PROBLEMS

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
            # width=1: the text never widens the window; it wraps in the width there is.
            label = ttk.Label(row, foreground=tokens.themed(tokens.DANGER_TEXT), justify="left", anchor="w",
                              font=self._font, width=1)
            label.pack(side="left", fill="x", expand=True)
            label.bind("<Configure>", lambda _e: self._render_problems(), add="+")
            bind_tooltip(label, lambda place=_index: self._hidden_text(place))
            self._rows.append((row, label))

        line = ttk.Frame(self)
        line.pack(fill="x", padx=tokens.SPACE_LG, pady=tokens.SPACE_XS)
        self.toggle_link = ttk.Label(
            line, foreground=tokens.themed(tokens.LINK), padding=(tokens.SPACE_SM, 2, 0, 2))
        self.toggle_link.pack(side="right")
        make_link(self.toggle_link, lambda: self.set_details(not self._open))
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

    def say(self, text: str, *, problem: bool = False, path: str = "") -> None:
        """Show ``text`` (one line; line breaks become spaces). ``path``: the file a problem is about."""
        if "\n" in text:
            text = display_part(" ".join(plain(text).split()), text)
        if not text.strip():
            return
        if not problem:
            if text != self._text:
                self._text = text
                self._fit()
            return
        if self._about.get(text, (path, 0.0))[0] != path:
            path = ""  # two files of one name in different folders: neither may take the row away
        if text in self._problems:
            self._problems.remove(text)  # the same one again: the newest place, not a second row
        self._problems.append(text)
        self._about[text] = path, time.time()
        self.clear()
        self._render_problems()

    def clear(self) -> None:
        """Empty the routine line; problems stay until they are closed."""
        if self._text:
            self._text = ""
            self._fit()

    def settle(self, path: str, before: float | None) -> None:
        """A job for ``path`` that started at ``before`` ended well: what was told about that file
        earlier is over. What this job itself told stays."""
        over = [text for text, (about, told) in self._about.items()
                if about and before is not None and told <= before and _same_path(about, path)]
        for text in over:
            self._problems.remove(text)
            del self._about[text]
        if over:
            self._problems_changed()

    def withdraw(self, text: str) -> None:
        """Take back ``text``: what it said is no longer so."""
        if self._text == text:
            self.clear()
        if text in self._problems:
            self._problems.remove(text)
            self._about.pop(text, None)
            self._problems_changed()

    def dismiss(self) -> None:
        """The × of the problem rows: the person has read them."""
        self._problems.clear()
        self._about.clear()
        self._problems_changed()

    def _problems_changed(self) -> None:
        # Unmapping leaves the keyboard focus on the hidden button: hand it on.
        if not self._problems and str(self.tk.call("focus")) == str(self.dismiss_button):
            self.toggle_link.focus_set()
        self._render_problems()

    def _shown_problems(self) -> list[str]:
        return self._problems[-self._row_limit:][::-1]

    def _hidden_text(self, place: int) -> str:
        """The whole text of a row that shows only its beginning, for the hover."""
        shown = self._shown_problems()
        if place >= len(shown) or "…" not in str(self._rows[place][1].cget("text")):
            return ""
        return shown[place]

    def _render_problems(self) -> None:
        if not self._problems:
            self.problem_row.pack_forget()
            self._problem_slot.configure(height=1)  # a frame keeps its height when its last child goes
            return
        height = self.winfo_toplevel().winfo_height()
        self._row_limit = 1 if 1 < height < px(_LOW_WINDOW) else MAX_PROBLEMS
        shown = self._shown_problems()
        earlier = len(self._problems) - len(shown)
        measure = tkfont.nametofont(self._font, root=self).measure
        for index, (row, label) in enumerate(self._rows):
            if index >= len(shown):
                row.pack_forget()
                continue
            whole = shown[index]
            more = f"  (+{earlier})" if earlier and index == len(shown) - 1 else ""
            width = rtl_layout.wrap_width(label.winfo_width())
            # A little narrower than the label: Windows lays a line out some pixels wider than the
            # sum it reports for its parts, and the last word then went to a third line.
            text = clip_to_lines(plain(whole), more, width - px(8) if width > px(8) else width,
                                 PROBLEM_LINES, measure)
            text = display(whole + more) if text == plain(whole) + more else display_part(text, whole)
            options: dict[str, object] = {"text": text}
            if width > 1:
                options["wraplength"] = width
            if any(str(label.cget(name)) != str(value) for name, value in options.items()):
                label.configure(**options)  # type: ignore[arg-type]
            if not row.winfo_manager():
                row.pack(fill="x")
        if not self.problem_row.winfo_manager():
            self.problem_row.pack(fill="x", padx=tokens.SPACE_LG, pady=(tokens.SPACE_XS, 0))

    def _fit(self) -> None:
        width = self.message_label.winfo_width()
        text = one_row(self._text)
        self._clipped = text.rstrip(PDF).endswith("…") and not self._text.rstrip(PDF).endswith("…")
        if width > 1:
            measure = tkfont.nametofont(self._font, root=self).measure
            if measure(text) > width:
                self._clipped = True
                # Cut the plain text: a right-to-left line keeps its beginning and its marks.
                text = one_row(display_part(clip_to_width(plain(text), width - 4, measure), text))
        if str(self.message_label.cget("text")) != text:
            self.message_label.configure(text=text)

    # -------------------------------------------------------------- details
    @property
    def details_open(self) -> bool:
        return self._open

    def set_details(self, open_: bool) -> None:
        if bool(open_) == self._open:
            return
        self._open = bool(open_)
        self._render_details()
        if self._on_details is not None:
            self._on_details(self._open)

    def _render_details(self) -> None:
        self.toggle_link.configure(text=_("Hide details ▾") if self._open else closed_mark(_("Show details ▸")))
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


__all__ = ["MAX_PROBLEMS", "StatusBar", "build_status_bar", "clip_to_lines", "clip_to_width", "line_count"]
