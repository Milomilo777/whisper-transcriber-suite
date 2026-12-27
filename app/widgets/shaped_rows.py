"""The rows of a read-only box with right-to-left text where Tk cannot order it (Linux).

There the box holds what is drawn: joined letters in visual order, one line of the box for each
drawn row (:func:`app.rtl_shaping.rows`). Such a line says nothing about the text any more, so
:class:`ShapedRows` keeps the text itself and, for every drawn character, its place in it. The
selection and the caret are places in the text; what is selected is marked wherever it is drawn,
and what is copied is cut from the text, never read back from the box.
"""
from __future__ import annotations

import re
import tkinter as tk
from bisect import bisect_right
from collections.abc import Callable
from functools import lru_cache
from tkinter import ttk

from app import rtl_shaping
from app.dpi import px
from app.i18n import reading_order

_SAMPLE = "Wi " + chr(0xFEB3) + chr(0xFEE2)  # a change of its width tells of another font or size
_REMEMBERED = 20000  # lines
_WAIT_MS = 60  # a window dragged wider is laid out when it rests
#: A word for a double-click: letters and digits with their vowel marks and joiners.
WORD = re.compile("[\\w\u200c\u200d\u0300-\u036f\u0591-\u05c7\u0610-\u061a\u064b-\u065f\u0670]+")


def tk_length(text: str) -> int:
    """Tk 8.6 counts an emoji as two characters."""
    return len(text) + (sum(ch > "\uffff" for ch in text) if tk.TkVersion < 9 else 0)


def unit_at(text: str, at: int, unit: str) -> tuple[int, int]:
    """The beginning and the end of the word or the line at character *at*."""
    if unit == "line":
        return 0, len(text)
    word = next((found for found in WORD.finditer(text) if found.start() <= at < found.end()), None)
    return word.span() if word else (at, min(at + 1, len(text)))


def for_label(label: ttk.Label, text: str, rtl: bool) -> str:
    """A person's own text for a label that wraps (:func:`app.i18n.reading_order`): where Tk cannot
    order it, its rows for the width and the font the label has now."""
    wraps = rtl_shaping.applies() and rtl_shaping.has_rtl_letter(text)
    room = int(str(label.cget("wraplength")) or 0) if wraps else 0
    if room <= 0:
        return reading_order(text, rtl)
    font = str(label.cget("font") or ttk.Style(label).lookup(str(label.cget("style")) or "TLabel", "font")
               or "TkDefaultFont")

    @lru_cache(None)
    def measure(part: str) -> int:
        return int(label.tk.call("font", "measure", font, "-displayof", str(label), part))

    return rtl_shaping.wrapped(text, "R" if rtl else "L", measure, room)


class _Line:
    """One line of the box."""

    __slots__ = ("places", "turned", "start", "end", "rtl")

    def __init__(self, start: int) -> None:
        self.places: list[int] = []  # for each drawn character its place in the text
        self.turned: list[bool] = []  # it is part of a right-to-left run
        self.start = self.end = start  # the part of the text on this line, without a line break
        self.rtl = False


class ShapedRows:
    def __init__(self, box: tk.Text) -> None:
        self._box = box
        self.reflow: Callable[[], None] | None = None
        self._timer: str | None = None
        self._look = (0, 0)  # the size and the font the rows were made for
        self._at_end = False  # the end was in sight when the rows still fitted the box
        self._widths: dict[str, int] = {}
        # Rows made before: a box filled again after an edit has most of its lines unchanged.
        self._wrapped = False
        self._known: dict[tuple[str, bool, int], list[rtl_shaping.Row]] = {}
        self.clear()

    def clear(self) -> None:
        self.text = ""
        self.active = False  # it holds a right-to-left letter; else the box is left to Tk
        self._marked = False
        self._anchor = self.caret = 0  # the selection is what is between them
        self._parts: list[tuple[str, tuple[str, ...], bool]] = []
        self._highlights: list[tuple[str, int, int]] = []
        self._begins: dict[str, int] = {}  # where the text of each tag begins
        self._empty()

    def _empty(self) -> None:
        self._lines = [_Line(0)]
        self._starts = [0]

    def close(self) -> None:
        if self._timer is not None:
            self._box.after_cancel(self._timer)
            self._timer = None

    # -- the rows ---------------------------------------------------------

    def _measure(self, text: str) -> int:
        width = self._widths.get(text)
        if width is None:
            box = self._box
            width = self._widths[text] = int(box.tk.call(
                "font", "measure", box.cget("font"), "-displayof", str(box), text))
        return width

    def _now(self) -> tuple[int, int]:
        """What the rows depend on: the width of the box and its font."""
        box = self._box
        return box.winfo_width(), int(box.tk.call(
            "font", "measure", box.cget("font"), "-displayof", str(box), _SAMPLE))

    def _rows(self, line: str, rtl: bool) -> list[rtl_shaping.Row]:
        if self._look[0] <= 1:  # no size yet: <Configure> will come
            return [rtl_shaping.Row(line, range(len(line)), [False] * len(line), 0, len(line))]
        # A separately tagged clock already takes space on the first row.
        # If Tk wraps a shaped row again, it puts the opening words last.
        occupied = 0
        if self._lines[-1].places and rtl_shaping.has_rtl_letter(line):
            occupied = self._measure(self._box.get("end-1c linestart", "end-1c"))
        key = line, rtl, occupied
        found = self._known.get(key)
        if found is None:
            box = self._box
            edge = sum(box.winfo_pixels(box.cget(name)) for name in ("padx", "borderwidth", "highlightthickness"))
            room = self._look[0] - 2 * edge - px(8) - 2
            found = self._known[key] = rtl_shaping.rows(
                line, "R" if rtl else "L", self._measure, room, occupied=occupied)
        return found

    def add(self, text: str, tags: tuple[str, ...], rtl: bool) -> None:
        """Append *text*; *rtl*: it is read from right to left."""
        if not self.active:  # until now a change of the width was left to Tk
            self._renew(self._now())
            self.active = rtl_shaping.has_rtl_letter(text)
            if self.active and (selection := self._box.tag_nextrange("sel", "1.0")):
                # Until this append Tk indices refer directly to the original text.
                first = len(self._box.get("1.0", selection[0]))
                last = min(len(self.text), first + len(self._box.get(selection[0], selection[-1])))
                backwards = self._box.compare("insert", "==", selection[0])
                self._marked = True
                self._anchor, self.caret = (last, first) if backwards else (first, last)
            elif self.active:
                self._anchor = self.caret = len(self._box.get("1.0", "insert"))
        self._parts.append((text, tags, rtl))
        for tag in tags:
            self._begins.setdefault(tag, len(self.text))
        self._write(text, tags, rtl, len(self.text))
        self.text += text

    def _renew(self, look: tuple[int, int]) -> None:
        if look != self._look or len(self._known) > _REMEMBERED:
            self._look = look
            self._widths.clear()
            self._known.clear()
            self._wrapped = False

    def _write(self, text: str, tags: tuple[str, ...], rtl: bool, at: int) -> None:
        drawn: list[str] = []
        for n, body in enumerate(text.split("\n")):
            if n:
                at += 1
                self._next_line(at, drawn)
            for k, row in enumerate(self._rows(body, rtl) if body else ()):
                if k:
                    self._wrapped = True
                    self._next_line(at + row.start, drawn)
                line = self._lines[-1]
                line.places += [at + place for place in row.places]
                line.turned += row.turned
                line.end = at + row.end
                line.rtl = line.rtl or rtl and any(row.turned)
                drawn.append(row.shown)
            at += len(body)
        self._box.insert("end", "".join(drawn), tags)

    def _next_line(self, start: int, drawn: list[str]) -> None:
        drawn.append("\n")
        self._lines.append(_Line(start))
        self._starts.append(start)

    def look_again(self) -> None:
        """The box was scrolled, or its size or font may have changed."""
        if not self.active:
            return
        if self.reflow is not None:
            self.reflow()
            return
        if self._now() == self._look:
            self._at_end = self._box.yview()[1] >= 0.999
            return
        self.close()
        if self._look[0] <= 1:
            self._lay_out()
        else:
            self._timer = self._box.after(_WAIT_MS, self._lay_out)

    def fits(self) -> bool:
        now = self._now()
        # A wider draft cannot change a single unbroken row. Keep its
        # character mapping, including the reader's live selection.
        if not self._wrapped and 1 < self._look[0] < now[0] and now[1] == self._look[1]:
            self._look = now
        return now == self._look

    def top(self) -> int:
        line = int(self._box.index("@0,0").split(".")[0])
        return self._starts[min(line, len(self._starts)) - 1]

    def _lay_out(self) -> None:
        self._timer = None
        box = self._box
        look = self._now()
        if look == self._look:
            return
        self._renew(look)
        top = self.top()
        state = str(box.cget("state"))
        box.configure(state="normal")
        anchor = self.anchor  # Check for selection loss before removing the tags.
        box.delete("1.0", "end")
        self._empty()
        at = 0
        for text, tags, rtl in self._parts:
            self._write(text, tags, rtl, at)
            at += len(text)
        for highlight in self._highlights:
            self._tag_range(*highlight)
        box.configure(state=state)  # type: ignore[call-overload]
        if self._at_end:
            box.tk.call(str(box), "sync")  # else the place of the end is a guess until Tk is idle
            box.yview_moveto(1.0)  # see() can leave the last row only partly visible.
        else:
            box.yview(f"{self._line_of(top) + 1}.0")
        self.select(anchor, self.caret)

    # -- places -----------------------------------------------------------

    def _line_of(self, place: int) -> int:
        return bisect_right(self._starts, place) - 1

    def index(self, place: int) -> str:
        """Where the box draws the character at *place* of the text."""
        n = self._line_of(place)
        line = self._lines[n]
        before = [at for at in line.places if at <= place]
        if not before or place >= line.end:
            return f"{n + 1}.end"
        return self._column(n, line.places.index(max(before)))

    def _column(self, n: int, column: int) -> str:
        shown = self._box.get(f"{n + 1}.0", f"{n + 1}.end")
        return f"{n + 1}.{tk_length(shown[:column])}"

    def _after(self, line: _Line, place: int) -> int:
        """The place after the character drawn for *place*, which may stand for several letters."""
        return min((at for at in line.places if at > place), default=line.end)

    def _drawn_at(self, x: int, y: int) -> tuple[_Line, int, bool]:
        """The line at height *y*, the drawn character at *x* (-1: beside the words) and whether *x*
        is in the right half of it or at the right of the words."""
        box = self._box
        index = box.index(f"@{x},{y}")
        n = int(index.split(".")[0]) - 1
        line = self._lines[min(n, len(self._lines) - 1)]
        column = len(box.get(f"{n + 1}.0", index))
        bounds = box.bbox(index)
        if column >= len(line.places) or bounds is None:
            return line, -1, True
        left, _top, width, _height = bounds
        if x < left or x >= left + width:
            return line, -1, x >= left
        return line, column, x >= left + width / 2

    def gap_at(self, x: int, y: int) -> int:
        """The place of the border between two characters nearest to a point."""
        line, column, right = self._drawn_at(x, y)
        if column < 0:
            return line.start if right == line.rtl else line.end
        place = line.places[column]
        return place if right == line.turned[column] else self._after(line, place)

    def character_at(self, x: int, y: int) -> int:
        """The place of the character at a point; beside the words the nearest one."""
        line, column, right = self._drawn_at(x, y)
        if column >= 0:
            return line.places[column]
        if not line.places:
            return line.start
        return min(line.places) if right == line.rtl else max(line.places)

    def characters_before(self, tag: str, x: int, y: int) -> int:
        """How many characters of the text with *tag* come before the one at a point."""
        return self.character_at(x, y) - self._begins.get(tag, 0)

    def around(self, place: int, unit: str) -> tuple[int, int]:
        """The word or the line of the text at *place*."""
        begin = self.text.rfind("\n", 0, place) + 1
        end = self.text.find("\n", place)
        first, last = unit_at(self.text[begin:len(self.text) if end < 0 else end], place - begin, unit)
        return begin + first, begin + last

    # -- the selection ----------------------------------------------------

    @property
    def anchor(self) -> int:
        # X11 clears sel when another widget takes PRIMARY. Some logical
        # ranges (e.g. invisible joiners) never had a visible tag to lose.
        if self._marked and not self._box.tag_nextrange("sel", "1.0"):
            self._anchor = self.caret
            self._marked = False
        return self._anchor

    def selected(self) -> tuple[int, int]:
        anchor = self.anchor
        return min(anchor, self.caret), max(anchor, self.caret)

    def selected_text(self) -> str:
        first, last = self.selected()
        return self.text[first:last]

    def select(self, anchor: int, caret: int) -> None:
        self._anchor, self.caret = anchor, caret
        self._marked = False
        self.draw()

    def draw(self) -> None:
        """Mark what is selected: in a row with two directions this can be several pieces."""
        box = self._box
        low, high = self.selected()
        box.tag_remove("sel", "1.0", "end")
        if low == high:
            return
        box.configure(inactiveselectbackground=box.cget("selectbackground"))
        self._tag_range("sel", low, high)
        self._marked = bool(box.tag_nextrange("sel", "1.0"))

    def highlight(self, tag: str, low: int, high: int) -> None:
        """Keep a tag on the same logical text across changes of width and font."""
        self._highlights.append((tag, low, high))
        self._tag_range(tag, low, high)

    def _tag_range(self, tag: str, low: int, high: int) -> None:
        box = self._box
        first, last = self._line_of(low), self._line_of(high)
        for n in {first, last}:
            line = self._lines[n]
            if n < last and low <= line.start:
                box.tag_add(tag, f"{n + 1}.0", f"{n + 2}.0")
                continue
            begin = -1
            for column, place in enumerate([*line.places, -1]):
                chosen = low <= place < high
                if chosen and begin < 0:
                    begin = column
                elif not chosen and begin >= 0:
                    box.tag_add(tag, self._column(n, begin), self._column(n, column))
                    begin = -1
        if last > first + 1:
            box.tag_add(tag, f"{first + 2}.0", f"{last + 1}.0")

    # -- the keys ---------------------------------------------------------

    def key(self, name: str) -> None:
        """Do what the virtual event *name* asks for: "<<NextChar>>", "<<SelectPrevLine>>"."""
        select = name.startswith("<<Select")
        unit = name[len("<<Select" if select else "<<"):-2]
        self.go(self._step(unit), select)

    def go(self, place: int, select: bool) -> None:
        self.select(self.anchor if select else place, place)
        self._box.see(self.index(place))

    def _step(self, unit: str) -> int:
        n = self._line_of(self.caret)
        line, last = self._lines[n], len(self.text)
        # Left and Right follow the screen: in a right-to-left line Left goes on in the text.
        onward = unit.startswith("Next") != (line.rtl and unit[4:] in ("Char", "Word"))
        if unit.endswith("Char"):
            if onward:
                return self._after(line, self.caret) if self.caret < line.end else min(self.caret + 1, last)
            return max((at for at in line.places if at < self.caret), default=max(0, self.caret - 1))
        if unit.endswith("Word"):
            if onward:
                return next((word.start() for word in WORD.finditer(self.text, self.caret)
                             if word.start() > self.caret), last)
            return max((word.start() for word in WORD.finditer(self.text, 0, self.caret)
                        if word.start() < self.caret), default=0)
        if unit == "LineStart":
            return line.start
        if unit == "LineEnd":
            # After the last space of a row the next one begins.
            goes_on = n + 1 < len(self._lines) and self._lines[n + 1].start == line.end
            return self._after(line, max(line.places)) - 1 if goes_on and line.places else line.end
        other = self._lines[min(max(n + (1 if onward else -1), 0), len(self._lines) - 1)]
        return min(other.start + self.caret - line.start, other.end)

    def page(self, down: bool, select: bool) -> None:
        box = self._box
        box.yview_scroll(1 if down else -1, "pages")
        n = min(int(box.index("@0,0").split(".")[0]), len(self._lines)) - 1
        self.select(self.anchor if select else self._starts[n], self._starts[n])
