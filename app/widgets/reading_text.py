"""Boxes that show and copy right-to-left text, and one that lets a person edit it.

Tk draws a row in pieces from left to right, cut at every mark (the caret, the place of the pointer,
the anchor of a selection) and at every border of a tag such as the selection. A right-to-left row
cut in its middle has its words in the wrong order. Tk also counts positions from the left, so a
click finds the mirrored word. :class:`ReadingText` keeps such rows whole, draws the selection
itself and finds the character under the pointer; :class:`EditView` does the same for a box that is
typed in.

A right-to-left line is drawn with direction marks and, between Latin words, no-break spaces
(:func:`app.i18n.embed_rtl`). On Linux Tk orders nothing: a :class:`ReadingText` holds shaped rows
there and :class:`app.widgets.shaped_rows.ShapedRows` knows the text behind them. What leaves such a
box (copy, cut, the X11 selection that a middle click pastes) must be the text itself.
"""
from __future__ import annotations

import re
import sys
import tkinter as tk
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Sequence
from itertools import groupby
from tkinter import font as tkfont
from typing import Any, NamedTuple

from app import rtl_shaping
from app.dpi import px
from app.i18n import (
    LRE, NBSP, PDF, RLE, RTL_PLATFORMS, display, embed_rtl, logical_part, longest_row, plain, rtl_shaped,
)
from app.theme import script_fonts
from app.widgets.shaped_rows import ShapedRows, tk_length as _tk_length, unit_at as _unit

Part = tuple[str, str]  # (as the box shows it, the text itself)
RTL_TAG = "right_to_left"
_RLM = chr(0x200F)  # RIGHT-TO-LEFT MARK, an invisible right-to-left letter
_ZWJ = chr(0x200D)  # ZERO WIDTH JOINER
_RTL_LETTER = re.compile("[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc\U00010800-\U00010fff\U0001e800-\U0001efff]")


def begins_rtl(text: str) -> bool:
    """True when the first letter of *text* is a right-to-left one."""
    for ch in text:
        kind = unicodedata.bidirectional(ch)
        if kind in {"L", "R", "AL"}:
            return kind != "L"
    return False


def _levels(row: str) -> list[int]:
    """The embedding level of each character of one drawn row; -1: a mark that is not drawn.

    The Unicode bidirectional algorithm without isolates, on a left-to-right row as Tk draws it."""
    levels: list[int] = []
    stack = [0]
    for ch in row:
        if ch == RLE or ch == LRE:
            stack.append(stack[-1] + (2 if (ch == RLE) == bool(stack[-1] % 2) else 1))
        elif ch == PDF and len(stack) > 1:
            stack.pop()
        levels.append(-1 if ch in (RLE, LRE, PDF) else stack[-1])
    drawn = [i for i, level in enumerate(levels) if level >= 0]
    runs = [list(run) for _level, run in groupby(drawn, key=levels.__getitem__)]
    base = [levels[run[0]] for run in runs]
    letter = ""  # the last strong character
    for n, run in enumerate(runs):
        level = base[n]
        before = "R" if max(level, base[n - 1] if n else 0) % 2 else "L"
        after = "R" if max(level, base[n + 1] if n + 1 < len(runs) else 0) % 2 else "L"
        if before == "R" and letter == "AL" and sys.platform == "win32":
            before = "AL"  # Windows reads a number after an Arabic letter so across a mark as well
        kinds = [unicodedata.bidirectional(row[i]) for i in run]
        letter = next((kind for kind in reversed(kinds) if kind in ("L", "R", "AL")), letter)
        for i, kind in zip(run, _resolved(kinds, before, after)):
            levels[i] = level + ({"L": 1, "R": 0, "": 0}.get(kind, 1) if level % 2 else
                                 {"L": 0, "R": 1, "": 0}.get(kind, 2))
    for i in reversed(drawn):  # the spaces at the end of the row
        if unicodedata.bidirectional(row[i]) not in ("WS", "S", "B"):
            break
        levels[i] = 0
    return levels


def _resolved(kinds: list[str], before: str, after: str) -> list[str]:
    """L, R, EN or AN for each character of one level run."""
    strong = last = before
    for i, kind in enumerate(kinds):  # W1-W3
        if kind == "NSM":
            kind = last
        if kind in ("L", "R", "AL"):
            strong = kind
        elif kind == "EN" and strong == "AL":
            kind = "AN"
        last = kinds[i] = kind
    kinds[:] = ["R" if kind == "AL" else kind for kind in kinds]
    for i in range(1, len(kinds) - 1):  # W4
        if kinds[i - 1] == kinds[i + 1] and (kinds[i], kinds[i - 1]) in (("ES", "EN"), ("CS", "EN"), ("CS", "AN")):
            kinds[i] = kinds[i - 1]
    at = 0
    for kind, group in groupby(kinds[:]):  # W5
        end = at + len(list(group))
        if kind == "ET" and "EN" in (kinds[at - 1] if at else "", kinds[end] if end < len(kinds) else ""):
            kinds[at:end] = ["EN"] * (end - at)
        at = end
    strong = before
    for i, kind in enumerate(kinds):  # W6, W7
        if kind in ("L", "R"):
            strong = kind
        elif kind == "EN" and strong == "L":
            kinds[i] = "L"
        elif kind not in ("EN", "AN"):
            kinds[i] = ""
    at = 0
    for kind, group in groupby(kinds[:]):  # N1, N2
        end = at + len(list(group))
        if not kind:
            sides = {"L" if side == "L" else "R" for side in (
                kinds[at - 1] if at else before, kinds[end] if end < len(kinds) else after)}
            kinds[at:end] = [sides.pop() if len(sides) == 1 else ""] * (end - at)
        at = end
    return kinds


def visual_runs(row: str) -> list[tuple[int, int, bool]]:
    """The parts of *row* from left to right on the screen: (first character, end, right to left).

    The marks that are not drawn belong to no part."""
    levels = _levels(row)
    order = [i for i, level in enumerate(levels) if level >= 0]
    for level in range(max(levels, default=0), 0, -1):
        at = 0
        for high, group in groupby(order[:], key=lambda i: levels[i] >= level):
            end = at + len(list(group))
            if high:
                order[at:end] = order[at:end][::-1]
            at = end
    runs: list[tuple[int, int, bool]] = []
    for i in order:
        rtl = levels[i] % 2 == 1
        if runs and runs[-1][2] == rtl:
            first, end, _rtl = runs[-1]
            if rtl and all(level < 0 for level in levels[i + 1:first]):
                runs[-1] = (i, end, rtl)
                continue
            if not rtl and i >= end and all(level < 0 for level in levels[end:i]):
                runs[-1] = (first, i + 1, rtl)
                continue
        runs.append((i, i + 1, rtl))
    return runs


def _interface_parts(widget: tk.Text) -> list[Part]:
    """The lines of a box filled with interface texts, whose own text is not kept."""
    lines = widget.get("1.0", "end-1c").split("\n")
    return [(line + "\n", plain(line) + "\n") for line in lines]


def select_all(widget: tk.Text) -> None:
    """The one way to select all of a box, whoever keeps its selection."""
    if isinstance(widget, ReadingText):
        widget.select_all()
    else:
        widget.tag_add("sel", "1.0", "end-1c")


def _selection(widget: tk.Text) -> tuple[Any, ...] | None:
    return widget.selected() if isinstance(widget, ReadingText) else widget.tag_ranges("sel")


def _selected(widget: tk.Text, parts: list[Part]) -> str:
    if isinstance(widget, ReadingText) and widget.shaped is not None:
        return widget.shaped.selected_text()
    selection = _selection(widget)
    if not selection:
        return ""
    # Lengths of the text, not Tk's indexes: Tk 8.6 counts an emoji as two characters.
    start = len(widget.get("1.0", selection[0]))
    end = start + len(widget.get(selection[0], selection[-1]))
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
            chosen = _selection(widget)
            if cut and chosen:  # takes nothing away from a disabled box
                widget.delete(chosen[0], chosen[-1])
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
        # Without the format X11 programs get the answer in Latin-1: "?" for every other letter.
        widget.selection_handle(primary, selection="PRIMARY", type=kind, format=kind)


class _Row(NamedTuple):
    """One drawn row of a box and where Tk draws it."""

    first: str  # index of its first character
    text: str
    wrapped: bool  # its line goes on in the next row
    x: int
    y: int
    height: int
    baseline: int
    font: tkfont.Font
    runs: list[tuple[int, int, bool, int, int]]  # visual_runs(), each with its left and right edge


_NOT_DRAWN = dict.fromkeys(map(ord, (RLE, LRE, PDF, _RLM)))
#: Left and Right follow the screen in a right-to-left line, not the order of the text.
_TURNED = {f"<<{select}{way}{unit}>>": f"<<{select}{back}{unit}>>" for select in ("", "Select")
           for unit in ("Char", "Word") for way, back in (("Prev", "Next"), ("Next", "Prev"))}
#: Keys that move by drawn rows.
_ROW_KEYS = (*(f"<<{select}{way}>>" for select in ("", "Select")
               for way in ("PrevLine", "NextLine", "LineStart", "LineEnd")),
             "<Prior>", "<Next>", "<Shift-Prior>", "<Shift-Next>")


def _time(event: "tk.Event[Any]") -> int:
    """The time of *event* for event_generate(): on a Mac it can be more than Tk takes back."""
    return event.time & 0x7FFFFFFF


def _edge(row: _Row, run: tuple[int, int, bool, int, int], at: int) -> int:
    """The x of the border before character *at* of *run* (its end: *at* = the end of the run)."""
    first, _end, rtl, left, right = run
    part = row.text[first:at].translate(_NOT_DRAWN)
    if part and at < len(row.text) and unicodedata.bidirectional(row.text[at]) == "AL" and row.text[at].isalpha():
        part += _ZWJ  # the last letter keeps the narrow form it has before another one
    width = row.font.measure(part)
    return right - width if rtl else left + width


class ReadingText(tk.Text):
    """A read-only box that remembers the text behind what it shows.

    In a box with right-to-left letters no mark and no selection of Tk stays inside a row: the
    selection is kept here, and the words of a row selected in part are covered by a small window
    that draws the same row in the colours of a selection."""

    def __init__(self, parent: tk.Misc, copy: Callable[[str], Any] | None = None, **options: Any) -> None:
        super().__init__(parent, **options)
        self._parts: list[Part] = []
        self._shaped = ShapedRows(self) if rtl_shaping.applies() else None  # Linux
        self._keeps_rows = False  # it holds a right-to-left letter, and Tk puts such text in order
        self._anchor = self._caret = "1.0"  # the selection is what is between them
        self._cut: list[tuple[str, str]] = []  # the selected parts of rows not selected as a whole
        self._covers: list[tk.Canvas] = []
        self._fonts: dict[str, tkfont.Font] = {}
        self._pointer = (0, 0)
        self._timer: str | None = None  # runs while the pointer drags above or below the box
        self._idle: str | None = None
        self._lent = False  # Tk has its marks for one key
        self.on_scroll: Callable[[float, float], object] | None = None
        self.configure(yscrollcommand=self._scrolled)
        self.tag_configure(RTL_TAG, justify="right", rmargin=px(8))  # Tk cuts a letter at the edge
        self.bind("<Configure>", self._limit_rows, add="+")
        copy_the_text(self, lambda: self._parts, copy)
        before, after = f"BeforeKeys{id(self)}", f"AfterKeys{id(self)}"
        self.tk.call("bind", before, "<Key>", self.register(self._before_key))
        self.tk.call("bind", after, "<Key>", self.register(self._after_key))
        # Only Tk's own bindings see the marks: a binding of this box may end the key before them.
        self.bindtags([name for tag in self.bindtags()
                       for name in ((before, tag, after) if tag == "Text" else (tag,))])
        self.bind("<<SelectAll>>", lambda _event: self._selects_all())
        self.bind("<<PasteSelection>>", self._middle_click)
        if sys.platform == "darwin":  # there it asks for the menu
            self.bind("<Control-Button-1>", lambda _event: self._free_later())
        for name, turned in _TURNED.items():
            self.bind(name, lambda _event, key=turned: self._turned_key(key))
        if self._shaped is not None:
            for name in _ROW_KEYS:
                self.bind(name, lambda _event, key=name: self._shaped_key(key))
            for name in ("<Control-Home>", "<Control-End>", "<Control-Shift-Home>", "<Control-Shift-End>"):
                self.bind(name, lambda _event, key=name: self._shaped_key(key))
        for step in ("<Enter>", "<Motion>"):
            self.bind(step, lambda _event: self._free_rows())
        self.bind("<Button-1>", lambda event: self._pressed(event))
        self.bind("<Shift-Button-1>", lambda event: self._pressed(event, extend=True))
        self.bind("<Double-Button-1>", lambda event: self._pressed(event, "word"))
        self.bind("<Triple-Button-1>", lambda event: self._pressed(event, "line"))
        self.bind("<B1-Motion>", lambda event: self._dragged(event.x, event.y))
        self.bind("<ButtonRelease-1>", lambda _event: self._released())

    def destroy(self) -> None:
        self._stop_timer()
        if self._shaped is not None:
            self._shaped.close()
        if self._idle is not None:
            self.after_cancel(self._idle)
            self._idle = None
        super().destroy()

    # -- the text ---------------------------------------------------------

    @property
    def shaped(self) -> ShapedRows | None:
        """The rows of a box with right-to-left letters where Tk cannot order them."""
        return self._shaped if self._shaped is not None and self._shaped.active else None

    def on_reflow(self, callback: Callable[[], None]) -> None:
        """Let a large reader replace shaped rows incrementally on resize."""
        if self._shaped is not None:
            self._shaped.reflow = callback

    def clear_text(self) -> None:
        self.delete("1.0", "end")
        self._parts.clear()
        if self._shaped is not None:
            self._shaped.clear()
        self.select("1.0", "1.0")
        self._keeps_rows = False

    def _limit_rows(self, event: "tk.Event[Any]") -> None:
        """Keep a right-to-left row so short that Tk draws it in one piece: the words of a longer
        one change places."""
        if self._shaped is not None:
            self._shaped.look_again()
        self._free_rows()
        font = tkfont.Font(root=self, font=self.cget("font"))
        limit = longest_row(font.measure)
        room = int(event.width) - 2 * self.winfo_pixels(self.cget("padx")) - px(8)
        margin = max(0, room - limit) if limit else 0
        self.tag_configure(RTL_TAG, lmargin1=margin, lmargin2=margin)
        self._rows_changed()

    def _rows_changed(self) -> None:
        if self._cut:
            self._draw_selection()

    def add_text(self, shown: str, text: str, tag: str = "", *, rtl: bool = False) -> None:
        """Append *shown*, the way *text* is drawn (:func:`app.i18n.logical_part`); *rtl*: at the right.
        Shaped rows are made from *text* alone, for the width of the box."""
        if self._shaped is not None:
            self._shaped.add(text, (tag, RTL_TAG) if rtl else (tag,) if tag else (), rtl)
            self._parts.append((text, text))
            return
        self.insert("end", shown, (tag, RTL_TAG) if rtl else tag)
        self._parts.append((shown, text))
        if not self._keeps_rows and sys.platform in RTL_PLATFORMS and _RTL_LETTER.search(text):
            self._keeps_rows = True

    # -- places -----------------------------------------------------------

    def _font_at(self, index: str) -> tkfont.Font:
        named = next((font for tag in reversed(self.tag_names(index))
                      if (font := str(self.tag_cget(tag, "font")))), str(self.cget("font")))
        if named not in self._fonts:
            self._fonts[named] = tkfont.Font(root=self, font=named)
        return self._fonts[named]

    def _row_ends(self, index: str) -> tuple[str, str]:
        """The first index of the drawn row of *index* and the first one after the row.

        For "display linestart" Tk lays out the whole paragraph up to there, every time; what is
        on the screen it remembers."""
        info = self.dlineinfo(index)
        if info is None:
            first = self.index(f"{index} display linestart")
            return first, self.index(f"{first} display lineend + 1 indices")
        return self.index(f"@0,{info[1]}"), self.index(f"@{info[0] + info[2] + 9999},{info[1]} + 1 indices")

    def _row(self, index: str) -> _Row | None:
        """The drawn row of the character at *index*; None when it is not on the screen."""
        info = self.dlineinfo(index)
        if info is None:
            return None
        x, y, width, height, baseline = info
        first, after = self._row_ends(index)
        text = self.get(first, after)
        font = self._font_at(first)
        row = text.rstrip("\n")
        parts = [(*run, font.measure(row[run[0]:run[1]].translate(_NOT_DRAWN))) for run in visual_runs(row)]
        left = x + width - sum(part[3] for part in parts) if RLE in row else x
        runs: list[tuple[int, int, bool, int, int]] = []
        for start, end, rtl, wide in parts:
            runs.append((start, end, rtl, left, left + wide))
            left += wide
        if len(runs) > 1 and RLE in row and runs[-1][1] == len(row) and row[runs[-1][0]:].isspace():
            del runs[-1]  # Windows draws the space at the end of a row at its beginning
        return _Row(first, row, row == text, x, y, height, baseline, font, runs)

    def _place(self, x: int, y: int) -> tuple[_Row, int, bool] | None:
        """The row at height *y*, its character at *x*, and whether *x* is in the later half of it."""
        row = self._row(f"@0,{min(max(y, 0), self.winfo_height() - 1)}")
        if row is None or not row.runs:
            return None if row is None else (row, 0, False)
        if x < row.runs[0][3] or x >= row.runs[-1][4]:  # beside the row: its end or its beginning
            drawn = sorted(run[:2] for run in row.runs)
            ends = (x < row.runs[0][3]) == (RLE in row.text)
            return (row, drawn[-1][1] - 1, True) if ends else (row, drawn[0][0], False)
        run = next(run for run in row.runs if x < run[4])
        start, end, rtl, _left, _right = run

        def passed(at: int) -> bool:
            edge = _edge(row, run, at)
            return x < edge if rtl else x >= edge

        at = max(start, bisect_left(range(start + 1, end + 1), True, key=lambda n: not passed(n)) + start)
        at = min(at, end - 1)
        middle = (_edge(row, run, at) + _edge(row, run, at + 1)) / 2
        return row, at, x < middle if rtl else x >= middle

    def _index(self, row: _Row, at: int) -> str:
        # Not "+ n indices": Tk 8.6 steps over an emoji at once but gives it two columns.
        line, column = row.first.split(".")
        return f"{line}.{int(column) + _tk_length(row.text[:at])}"

    def character_at(self, x: int, y: int) -> str:
        """The index of the character drawn at a point; Tk's own ``@x,y`` counts from the left."""
        place = self._place(x, y) if self._keeps_rows else None
        return self.index(f"@{x},{y}") if place is None else self._index(place[0], place[1])

    def characters_before(self, tag: str, x: int, y: int) -> int:
        """How many characters of the text with *tag* come before the one drawn at a point."""
        if self.shaped is not None:
            return self.shaped.characters_before(tag, x, y)
        return len(plain(self.get(f"{tag}.first", self.character_at(x, y))))

    def _gap_at(self, x: int, y: int) -> str:
        """The index of the border between two characters nearest to a point."""
        place = self._place(x, y)
        if place is None:
            return self.index(f"@{x},{y}")
        row, at, later = place
        at += later and bool(row.text)
        if row.wrapped and at >= len(row.text):
            at = len(row.text) - 1  # after it the next row begins
        return self._index(row, at)

    # -- the selection ----------------------------------------------------

    def selected(self) -> tuple[str, str] | None:
        """The beginning and the end of the selection."""
        if self.shaped is not None:
            first, last = self.shaped.selected()
            return (self.shaped.index(first), self.shaped.index(last)) if first < last else None
        if self._anchor != self._caret:
            turned = self.compare(self._anchor, ">", self._caret)
            return (self._caret, self._anchor) if turned else (self._anchor, self._caret)
        ranges = self.tag_ranges("sel")
        return (str(ranges[0]), str(ranges[-1])) if ranges else None

    @property
    def caret(self) -> str:
        """Where the next key goes on; the mark of Tk is not there in a box with right-to-left letters."""
        if self.shaped is not None:
            return self.shaped.index(self.shaped.caret)
        return self._caret if self._keeps_rows else self.index("insert")

    def select_all(self) -> None:
        if self.shaped is not None:
            self.shaped.select(0, len(self.shaped.text))
        elif self._keeps_rows:
            self.select("1.0", "end-1c")
        else:
            self.tag_add("sel", "1.0", "end-1c")

    def _selects_all(self) -> str | None:
        if not self._keeps_rows and self.shaped is None:
            return None
        self.select_all()
        return "break"

    def select(self, anchor: str, caret: str) -> None:
        """Select from *anchor* to *caret*, where the next key goes on; both the same: nothing."""
        self._anchor, self._caret = self.index(anchor), self.index(caret)
        self._free_rows()
        self._draw_selection()

    def _free_rows(self) -> None:
        """Take the marks of Tk out of the rows; the pointer moves one with every step."""
        if self._keeps_rows:
            for name in self.mark_names():
                if self.index(name) != "1.0":
                    self.mark_set(name, "1.0")

    def _free_later(self) -> None:
        """Drawing the text, Tk puts the mark of a resting pointer back into its row."""
        if self._idle is None:
            self._idle = self.after_idle(self._when_idle)

    def _when_idle(self) -> None:
        self._idle = None
        self._after_key()  # nothing left to do, unless a binding ended the key before
        self._free_rows()

    def _draw_selection(self) -> None:
        self.tag_remove("sel", "1.0", "end")
        self._cut = []
        if self._keeps_rows and self._anchor != self._caret:
            self.configure(inactiveselectbackground=self.cget("selectbackground"))
            begin, end = self.selected() or ("1.0", "1.0")
            first, rest = self._row_ends(begin)
            if begin != first:
                if self.compare(rest, ">", end):
                    rest = end
                self._cut.append((begin, rest))
                begin = rest
            row = self._row_ends(end)[0]
            if self.compare(begin, "<", end) and end != row:
                self._cut.append((row, end))
                end = row
            if self.compare(begin, "<", end):
                self.tag_add("sel", begin, end)
            self._free_later()
        self._place_covers()

    def _place_covers(self) -> None:
        used = 0
        for begin, end in self._cut:
            row = self._row(begin)
            if row is None:
                continue
            first, last = len(self.get(row.first, begin)), len(self.get(row.first, end))
            boxes: list[list[int]] = []
            for run in row.runs:
                low, high = max(first, run[0]), min(last, run[1])
                if low < high:
                    left, right = sorted((_edge(row, run, low), _edge(row, run, high)))
                    if boxes and boxes[-1][1] >= left:
                        boxes[-1][1] = right
                    else:
                        boxes.append([left, right])
            for left, right in boxes:
                if used == len(self._covers):
                    self._covers.append(self._new_cover())
                cover = self._covers[used]
                used += 1
                cover.configure(background=str(self.cget("selectbackground")), cursor=str(self.cget("cursor")))
                cover.itemconfigure("row", text=row.text, font=row.font, fill=str(self.cget("selectforeground"))
                                    or str(self.cget("foreground")))
                cover.coords("row", row.x - left, row.baseline - row.font.metrics("ascent"))
                cover.place(x=left, y=row.y, width=right - left, height=row.height, bordermode="outside")
        for cover in self._covers[used:]:
            cover.place_forget()

    def _new_cover(self) -> tk.Canvas:
        cover = tk.Canvas(self, highlightthickness=0, borderwidth=0)
        cover.create_text(0, 0, anchor="nw", tags="row")

        def pass_on(event: "tk.Event[Any]", name: str) -> None:
            given: dict[str, Any] = {
                "x": event.x_root - self.winfo_rootx(), "y": event.y_root - self.winfo_rooty(),
                "rootx": event.x_root, "rooty": event.y_root, "state": event.state, "time": _time(event)}
            if name == "<MouseWheel>":
                given["delta"] = event.delta
            self.event_generate(name, **given)

        for name in ("<Button-1>", "<ButtonRelease-1>", "<Button-2>", "<ButtonRelease-2>", "<Button-3>", "<Motion>",
                     "<MouseWheel>"):
            cover.bind(name, lambda event, passed=name: pass_on(event, passed))
        return cover

    def _scrolled(self, first: float, last: float) -> None:
        if self.on_scroll is not None:
            self.on_scroll(first, last)
        if self._shaped is not None:
            self._shaped.look_again()  # another font moves the rows too
        if self._keeps_rows:
            self._free_later()
            self._place_covers()

    # -- the mouse --------------------------------------------------------

    def _pressed(self, event: "tk.Event[Any]", unit: str = "", extend: bool = False) -> str | None:
        if self.shaped is not None:
            rows = self.shaped
            if unit:
                rows.select(*rows.around(rows.character_at(event.x, event.y), unit))
            else:
                place = rows.gap_at(event.x, event.y)
                rows.select(rows.anchor if extend else place, place)
            self._picked()
            return "break"
        if not self._keeps_rows:
            return None  # Tk's own way
        if unit:
            self.select(*self._around(self.character_at(event.x, event.y), unit))
        else:
            gap = self._gap_at(event.x, event.y)
            self.select(self._anchor if extend else gap, gap)
        self._picked()
        return "break"

    def _around(self, index: str, unit: str) -> tuple[str, str]:
        """The word or the line at *index*."""
        line = index.split(".")[0]
        text = self.get(f"{line}.0", f"{line}.end")
        first, last = _unit(text, len(self.get(f"{line}.0", index)), unit)
        return f"{line}.{_tk_length(text[:first])}", f"{line}.{_tk_length(text[:last])}"

    def _middle_click(self, _event: "tk.Event[Any]") -> str | None:
        """Tk would put its caret into the row, and cannot paste here."""
        return "break" if self._keeps_rows else None

    def _dragged(self, x: int, y: int) -> str | None:
        if not self._keeps_rows and self.shaped is None:
            return None
        self._pointer = (x, y)
        if self.shaped is not None:
            self.shaped.select(self.shaped.anchor, self.shaped.gap_at(x, y))
        else:
            self.select(self._anchor, self._gap_at(x, y))
        self._picked()
        if self._timer is None and not 0 <= y < self.winfo_height():
            self._timer = self.after(50, self._scroll_on)
        return "break"

    def _scroll_on(self) -> None:
        self._timer = None
        x, y = self._pointer
        if not 0 <= y < self.winfo_height():
            self.yview_scroll(-1 if y < 0 else 1, "units")
            self._dragged(x, y)

    def _released(self) -> None:
        self._stop_timer()
        self._free_rows()

    def _stop_timer(self) -> None:
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None

    def _picked(self) -> None:
        """The mouse chose a place or a selection."""
        self.focus_set()

    # -- the keys ---------------------------------------------------------

    def _before_key(self) -> None:
        """Give Tk its marks for the time of one key. They come back before the box is drawn: Tk draws
        when idle, as late as _free_later() works, and selecting with a key it does so at once."""
        if self._keeps_rows:
            self._lent = True
            self._free_later()
            self.mark_set("insert", self._caret)
            self.mark_set(str(self.tk.call("tk::TextAnchor", self)), self._anchor)
            chosen = self.selected()
            self.tag_remove("sel", "1.0", "end")
            if chosen:
                self.tag_add("sel", *chosen)

    def _after_key(self) -> None:
        if self._lent:
            self._lent = False
            caret, chosen = self.index("insert"), self.tag_ranges("sel")
            if chosen:
                first, last = str(chosen[0]), str(chosen[-1])
                self.select(*((last, first) if caret == first else (first, last)))
            else:
                self.select(caret, caret)

    def _shaped_key(self, name: str) -> str | None:
        if self.shaped is None:
            return None
        if name.startswith("<<"):
            self.shaped.key(name)
        elif "Control" in name:
            self.shaped.go(0 if "Home" in name else len(self.shaped.text), "Shift" in name)
        else:
            self.shaped.page("Next" in name, "Shift" in name)
        return "break"

    def _turned_key(self, name: str) -> str | None:
        if self.shaped is not None:
            return self._shaped_key(next(key for key, turned in _TURNED.items() if turned == name))
        if not self._keeps_rows or RLE not in self.get(f"{self._caret} linestart", f"{self._caret} lineend"):
            return None
        for _mark in range(8):  # a step over a mark that is not drawn is no step
            before = self._caret
            self._before_key()
            run_key(self, name)
            self._after_key()
            now = self._caret
            low, high = (before, now) if self.compare(before, "<", now) else (now, before)
            if low == high or self.get(low, high).translate(_NOT_DRAWN):
                break
        return "break"


def run_key(widget: tk.Text, name: str) -> None:
    """Do to *widget* what Tk does for the key or virtual event *name*."""
    widget.tk.eval(widget.bind_class("Text", name).replace("%W", str(widget)))


def _line_for_editing(line: str) -> str:
    """*line* as :func:`app.i18n.embed_rtl` marks it, the spaces at its ends inside the marks: a
    space just typed stands at the end of the text, not at its beginning."""
    core = line.strip()
    if not core:
        return RLE + line + _RLM + PDF
    marked = embed_rtl(core)
    if marked == core or core == line:
        return line if marked == core else marked
    at = line.index(core)
    closing = len(marked) - len(marked.rstrip(PDF))
    return marked[0] + line[:at] + marked[1:-closing] + line[at + len(core):] + _RLM + marked[-closing:]


def _shown_places(line: str, shown: str) -> list[int] | None:
    """Where each character of *line* stands in *shown*, and the end; None: not found."""
    places: list[int] = []
    for i, ch in enumerate(shown):
        if len(places) < len(line) and (ch == line[len(places)] or ch == NBSP and line[len(places)] == " "):
            places.append(i)
    if len(places) < len(line):
        return None
    return [*places, places[-1] + 1 if places else 0]


def _common(one: Sequence[str], other: Sequence[str]) -> int:
    """How many items both begin with."""
    return next((n for n, (a, b) in enumerate(zip(one, other)) if a != b), min(len(one), len(other)))


class _Paragraph(NamedTuple):
    """A line of the box in the view."""

    text: str
    shown: str
    places: list[int]  # _shown_places()
    rows: list[int]  # where in *shown* its drawn rows begin


_PIECE = 20  # characters, see EditView._divide_box()


class EditView(ReadingText):
    """Lies over a box a person types in and shows its text in reading order, with the caret and
    the selection, as long as there is a right-to-left letter in it.

    The box keeps the keyboard, the text, the undo steps and the clipboard. Nothing shown here
    gets into it: the text to save is the text of the box. On Linux, where Tk cannot order the text
    being typed, it is only shown once more, readable, below the box.

    Each drawn row is a line of its own here. To find the rows of a paragraph Tk measures all the
    rest of it for every row, and does so again after each letter: seconds in a long text."""

    _LOOK = ("font", "padx", "pady", "spacing1", "spacing2", "spacing3", "borderwidth", "relief", "background",
             "foreground", "selectbackground", "selectforeground", "highlightthickness", "wrap", "cursor")

    def __init__(self, box: tk.Text) -> None:
        look: dict[str, Any] = {name: str(box.cget(name)) for name in self._LOOK}
        super().__init__(box.master, width=1, height=1, takefocus=False, state="disabled",
                         highlightbackground=str(box.cget("highlightcolor")), **look)
        script_fonts.use_text_font(self)  # one with the letters: Tk reverses the words of any other
        self._box = box
        self._below = rtl_shaped() or self._shaped is not None
        if self._below:
            self.configure(height=3)
        self._held: str | None = None  # the text shown now
        self._rtl = False  # its lines are at the right
        self._behind = False  # the box has changed since then
        self._state: tuple[Any, ...] = ()  # what follow() has shown: the text, the caret, the selection
        self._paragraphs: list[_Paragraph] = []
        self._width = 0  # for which the rows were found
        self._row_size = 100  # a guess of the characters of a row
        self._divided = 0  # the length of the text _divide_box() divided
        self._bar = tk.Frame(self, width=max(2, px(1)), background=str(box.cget("insertbackground")))
        for name, turned in _TURNED.items():
            box.bind(name, lambda _event, key=turned: self._turned_in_box(key))
        for name in _ROW_KEYS:
            box.bind(name, lambda _event, key=name: self._row_key(key))
        box.bind("<<Modified>>", self._modified, add="+")
        # What comes to the view is meant for the box. The view stays open for writing (Tk lays out all
        # that is seen again when that is changed), so nothing else may reach Tk's own bindings.
        if not self._below:
            self.configure(state="normal", exportselection=False)
            self.bind("<FocusIn>", lambda _event: box.focus_set())
            for name in ("<<Copy>>", "<<Cut>>", "<<Paste>>", "<<Clear>>", "<<Undo>>", "<<Redo>>", "<<SelectAll>>",
                         "<<SelectNone>>"):
                self.bind(name, lambda _event, passed=name: self._ask_box(passed))
        # Not every selection comes from a key this window hears about: the menu, Ctrl+A on a Persian keyboard.
        box.bind("<<Selection>>", lambda _event: self._follow_later(), add="+")
        if not self._below:
            # (Tk itself moves the caret of the box at a Control-click, to a place counted from the left.)
            for name, passed in (("<Button-3>", "<Button-3>"), *(
                    (("<Button-2>", "<Button-2>"), ("<Control-Button-1>", "<Button-2>"))
                    if sys.platform == "darwin" else ())):
                self.bind(name, lambda event, passed=passed: self._ask_box(
                    passed, x=event.x, y=event.y, rootx=event.x_root, rooty=event.y_root, time=_time(event)))
        # Follow after Text handles the key. The viewer can outlive many correction boxes.
        self._follow_tag = f"FollowEdit{id(self)}"
        self.tk.call("bind", self._follow_tag, "<Key>", self.register(self.follow))
        box.bindtags([name for tag in box.bindtags()
                      for name in ((tag, self._follow_tag) if tag == "Text" else (tag,))])
        self.follow()

    def destroy(self) -> None:
        self.tk.call("bind", self._follow_tag, "<Key>", "")
        super().destroy()

    def _modified(self, _event: "tk.Event[Any]") -> None:
        if self._box.edit_modified():
            self._box.edit_modified(False)  # so that the next change is told too
            self._follow_later()

    def _follow_later(self) -> None:
        self._behind = True
        self._free_later()

    def _ask_box(self, name: str, **event: Any) -> str:
        self._box.event_generate(name, **event)
        return "break"

    def select_all(self) -> None:
        if self._below:
            super().select_all()
        else:
            self._box.tag_add("sel", "1.0", "end-1c")

    def _when_idle(self) -> None:
        super()._when_idle()
        if self._behind:
            self.follow()

    def follow(self) -> None:
        """Show what the box holds now."""
        if not self._box.winfo_exists():
            return
        self._behind = False
        text = self._box.get("1.0", "end-1c")
        ends = [str(end) for end in self._box.tag_ranges("sel")]
        state = (text, self._box.index("insert"), *ends)
        if state == self._state:
            return
        self._state = state
        if text != self._held:
            self._held = text
            self._fill(text)
        if self._below:
            if _RTL_LETTER.search(text):
                self.pack(fill="x", padx=8, pady=(0, 8), after=self._box)
            else:
                self.pack_forget()
            return
        if not self._keeps_rows:
            self.place_forget()
            self._divide_box("")
            return
        if not self.winfo_manager():
            self.place(in_=self._box, relwidth=1, relheight=1, bordermode="outside")
        if abs(len(text) - self._divided) > _PIECE:
            self._divide_box(text)
        if self.winfo_width() <= 1:  # it has no size yet; <Configure> will come
            self._held = None
            self._state = ()
            self._keeps_rows = False
            return
        caret = self._from_box("insert")
        anchor = caret
        within = False
        if ends:
            first, last = self._from_box(ends[0]), self._from_box(ends[-1])
            within = caret not in (first, last)  # "Select all" of the menu leaves the caret where it is
            anchor, caret = (last, first) if caret == first else (first, last)
        if not within:
            self.see(caret)
        self.select(anchor, caret)

    def _divide_box(self, text: str) -> None:
        """A mark in every piece of the text of the box, whose rows are not seen now: they are as slow
        as those of the view would be, and Tk measures only up to the next mark."""
        self._divided = len(text)
        self._box.mark_unset(*(name for name in self._box.mark_names() if name.startswith("piece")))
        for line, body in enumerate(text.split("\n"), 1):
            for at in range(_PIECE, len(body), _PIECE):
                # In the middle of an emoji a mark would part it: Tk 8.6 would then delete one half.
                self._box.mark_set(f"piece{line}.{at}", f"{line}.{_tk_length(body[:at])}")

    def _rows_changed(self) -> None:
        if self._keeps_rows and self._width != self.winfo_width():
            self._write(self._held or "", anew=True)
            self._state = ()
        self.follow()

    # -- the rows ---------------------------------------------------------

    def _fill(self, text: str) -> None:
        rtl = begins_rtl(text)
        if self._below:
            self.configure(state="normal")
            self.clear_text()
            self.add_text(display(text, logical=True), text, rtl=rtl)
            self.configure(state="disabled")
            return
        self._keeps_rows = sys.platform in RTL_PLATFORMS and bool(_RTL_LETTER.search(text))
        if self._keeps_rows and self.winfo_width() > 1:
            anew = rtl != self._rtl or self._width != self.winfo_width()
            self._rtl = rtl
            self._write(text, anew)

    def _write(self, text: str, anew: bool) -> None:
        """Show *text*; only rows that change are written, unless *anew*."""
        if anew:
            self.delete("1.0", "end")
            self._paragraphs = []
        self._width = self.winfo_width()
        between = self.winfo_pixels(self.cget("spacing2"))  # half of it on each side, as Tk does with a wrapped line
        self.tag_configure("continued", spacing1=between - between // 2)
        self.tag_configure("goes_on", spacing3=between // 2)
        lines = text.split("\n")
        held = [paragraph.text for paragraph in self._paragraphs]
        head = _common(held, lines)
        tail = _common(held[head:][::-1], lines[head:][::-1])
        old = self._paragraphs[head:len(held) - tail]
        now = lines[head:len(lines) - tail]
        if held:
            self.insert("end", "\n", self._tags())  # below the last row an empty line while rows are written
        row = 1 + sum(len(paragraph.rows) for paragraph in self._paragraphs[:head])
        if len(old) != len(now):
            self._drop(row, sum(len(paragraph.rows) for paragraph in old))
            old = []
        written = []
        for n, line in enumerate(now):
            written.append(self._lay(row, line, old[n] if old else None))
            row += len(written[-1].rows)
        self._paragraphs[head:len(held) - tail] = written
        self.delete(f"{sum(len(paragraph.rows) for paragraph in self._paragraphs)}.end", "end-1c")

    def _tags(self) -> tuple[str, ...]:
        return (RTL_TAG,) if self._rtl else ()

    def _drop(self, row: int, count: int) -> None:
        self.delete(f"{row}.0", f"{row + count}.0")

    def _lay(self, row: int, text: str, was: _Paragraph | None) -> _Paragraph:
        """Write the line *text* from row *row* on, over *was*, whose rows stand there."""
        shown = _line_for_editing(text) if self._rtl else text
        places = _shown_places(text, shown)
        if places is None:
            shown, places = text, list(range(len(text) + 1))
        elif shown.endswith(PDF):
            # Not the marks that close the others, one for each word: Tk draws each row by itself.
            shown = shown[:places[-1] or 1] + _RLM * (_RLM in shown[places[-1]:])
        if sys.platform == "darwin":  # a tab makes Tk wrap the row again there, and words vanish
            shown = shown.replace("\t", " ")
        rows: list[int] = []
        left: list[int] = []  # the old rows that still stand below the new ones
        at = shift = 0
        same = len(shown)  # from here on *shown* ends as it did
        if was is not None:
            begin = _common(was.shown, shown)
            same -= _common(was.shown[begin:][::-1], shown[begin:][::-1])
            shift = len(shown) - len(was.shown)
            kept = max(0, bisect_right(was.rows, begin) - 2)  # a shorter word may go up to the row before
            rows, left = was.rows[:kept], was.rows[kept:]
            at = left[0]
        while True:
            if at >= same and at - shift in left:
                stale = left.index(at - shift)
                self._drop(row + len(rows), stale)
                rows += [begin + shift for begin in left[stale:]]
                left = []
                break
            rows.append(at)
            at = self._write_row(row + len(rows) - 1, shown, at)
            if at >= len(shown):
                break
        self._drop(row + len(rows), len(left))
        last = row + len(rows) - 1
        for tag, bare, begin, end in (("continued", row, row + 1, last + 1), ("goes_on", last, row, last)):
            self.tag_remove(tag, f"{bare}.0", f"{bare + 1}.0")
            self.tag_add(tag, f"{begin}.0", f"{end}.0")
        return _Paragraph(text, shown, places, rows)

    def _write_row(self, row: int, shown: str, at: int) -> int:
        """Write the row that begins at *at* as line *row*; where the next one begins."""
        first = f"{row}.0"
        while True:
            part = shown[at:at + self._row_size]
            self.insert(first, part + "\n", self._tags())
            after = self.index(f"{first} display lineend + 1 indices")
            if self.compare(after, "<", f"{row}.end"):
                self.delete(after, f"{row}.end")
                length = len(self.get(first, after))
                self._row_size = 20 + length * 3 // 2
                return at + length
            if at + len(part) == len(shown):
                return len(shown)
            self.delete(first, f"{row + 1}.0")
            self._row_size *= 2

    def _paragraph_at(self, row: int) -> tuple[int, int]:
        """The line of the box shown in *row*, and how many of its rows are above."""
        for n, paragraph in enumerate(self._paragraphs):
            if row <= len(paragraph.rows):
                return n, row - 1
            row -= len(paragraph.rows)
        last = len(self._paragraphs) - 1
        return last, len(self._paragraphs[last].rows) - 1

    def _goes_on(self, row: int) -> bool:
        n, above = self._paragraph_at(row)
        return above + 1 < len(self._paragraphs[n].rows)

    def _row(self, index: str) -> _Row | None:
        row = super()._row(index)
        return row and row._replace(wrapped=self._goes_on(int(row.first.split(".")[0])))

    def _from_box(self, index: str) -> str:
        line, _column = self._box.index(index).split(".")
        n = int(line) - 1
        if n >= len(self._paragraphs):  # the end after the last line
            return self.index("end-1c")
        _text, shown, places, rows = self._paragraphs[n]
        at = places[min(len(self._box.get(f"{line}.0", index)), len(places) - 1)]
        above = bisect_right(rows, at) - 1
        row = 1 + sum(len(paragraph.rows) for paragraph in self._paragraphs[:n]) + above
        return f"{row}.{_tk_length(shown[rows[above]:at])}"

    def _to_box(self, index: str) -> str:
        row = index.split(".")[0]
        n, above = self._paragraph_at(int(row))
        text, _shown, places, rows = self._paragraphs[n]
        at = bisect_left(places, rows[above] + len(self.get(f"{row}.0", index)))
        return f"{n + 1}.{_tk_length(text[:min(at, len(places) - 1)])}"

    def _around(self, index: str, unit: str) -> tuple[str, str]:
        line, column = self._to_box(index).split(".")
        text = self._box.get(f"{line}.0", f"{line}.end")
        first, last = _unit(text, len(self._box.get(f"{line}.0", f"{line}.{column}")), unit)
        begin, end = (self._from_box(f"{line}.{_tk_length(text[:at])}") for at in (first, last))
        return begin, end

    def _picked(self) -> None:
        anchor, caret = self._to_box(self._anchor), self._to_box(self._caret)
        self._box.focus_set()
        self.tk.call("tk::TextSetCursor", self._box, anchor)
        if anchor != caret:
            self.tk.call("tk::TextKeySelect", self._box, caret)
        self._state = ()
        self.follow()

    def _middle_click(self, event: "tk.Event[Any]") -> str | None:
        """Paste what is selected in this program, where the pointer is."""
        if not self._keeps_rows:
            return None
        if self.tk.eval("expr {[info exists tk::Priv(mouseMoved)] && $tk::Priv(mouseMoved)}") != "1":
            try:
                text = str(self.tk.call("tk::GetSelection", self._box, "PRIMARY"))
            except tk.TclError:
                text = ""  # nothing is selected
            gap = self._gap_at(event.x, event.y)
            self.select(gap, gap)
            self._picked()
            self._box.edit_separator()
            self._box.insert("insert", text)
            self._box.edit_separator()
        return "break"

    def _turned_in_box(self, name: str) -> str | None:
        if not self._keeps_rows:
            return None
        if RLE not in self._paragraphs[self._paragraph_at(int(self._caret.split(".")[0]))[0]].shown:
            return None
        run_key(self._box, name)
        self.follow()
        return "break"

    def _row_key(self, name: str) -> str | None:
        """Up, Down, Home, End: the rows are those shown here."""
        self.follow()
        if not self._keeps_rows:
            return None
        self._before_key()
        run_key(self, name)
        self._after_key()
        row, column = self._caret.split(".")
        if column != "0" and self._caret == self.index(f"{row}.end") and self._goes_on(int(row)):
            self._caret = self.index(f"{self._caret} - 1 chars")  # after the last space the next row begins
        self._picked()
        return "break"

    def _place_covers(self) -> None:
        super()._place_covers()
        row = self._row(self._caret) if self._keeps_rows else None
        if row is None:
            self._bar.place_forget()
            return
        at = len(self.get(row.first, self._caret))
        x = _caret_x(row, at)
        if not row.text[at:].translate(_NOT_DRAWN) and any(rtl and left == x for _a, _b, rtl, left, _r in row.runs):
            x -= self._bar.winfo_reqwidth()  # beside the last sign, not on it: a full stop is as narrow
        self._bar.place(x=min(x, self.winfo_width() - 2), y=row.y, height=row.height, bordermode="outside")


def _caret_x(row: _Row, at: int) -> int:
    """Where the caret before character *at* stands: beside the letter just typed, except after a
    space, where the next letter goes."""
    runs = sorted(row.runs)
    before = next((run for run in reversed(runs) if run[0] < at), None)
    after = next((run for run in runs if run[1] > at), None)
    if before and (after is None or not row.text[:at].translate(_NOT_DRAWN).endswith((" ", NBSP))):
        return _edge(row, before, min(at, before[1]))
    return row.x if after is None else _edge(row, after, max(at, after[0]))
