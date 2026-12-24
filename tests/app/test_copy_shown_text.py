"""What leaves a read-only box is the transcript's text, not what was added to draw it."""
from __future__ import annotations

import random
import tkinter as tk
from types import SimpleNamespace

import pytest

from app import i18n, rtl_shaping
from app.dialogs import transcript_viewer as tv
from app.i18n import NBSP, PDF, RLE, embed_rtl
from core import segment_ops

TEXTS = [
    "امروز با Anna Maria Smith درباره پروژه 3.5 GB صحبت کردیم و تمام شد",
    f"متن 25{NBSP}km و Google Cloud Speech to Text با 🙂 emoji 👩‍👩‍👧 و می\u200cشود",
    f"مرحبا بكم في New{NBSP}York City يوم 12 مارس ٢٠٢٤، شكرا",
    f"שלום לכולם, Tel Aviv University היא {NBSP} 7 fps 🎉 טוב מאוד",
    f"زبان {RLE}marked{PDF} words here در متن اصلی\nخط دوم with two words",
    f"Plain Latin 12{NBSP}000 🙂 only",
]


@pytest.fixture
def root(monkeypatch):
    # A system whose Tk orders right-to-left text itself (Linux: test_shaped_rows.py).
    for module in (i18n, rtl_shaping, tv):
        monkeypatch.setattr(module, "SHAPED_PLATFORMS", frozenset())
    try:
        window = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    window.withdraw()
    yield window
    window.destroy()


def _compare_box(root: tk.Tk, text: str) -> tk.Text:
    block = segment_ops.ComparisonBlock(0.0, text, "other")
    window = tv.TranscriptComparison(
        root, ("a.json", "b.json"), SimpleNamespace(), None, [block], ([], []), 0, ([], []))  # type: ignore[arg-type]
    return window.texts[0]


def _select(box: tk.Text, start: int, end: int) -> str:
    """Select the shown characters start..end as a drag would; what the box then draws."""
    before, body = box.get("1.0", "end-1c")[:start], box.get("1.0", "end-1c")[start:end]
    box.tag_remove("sel", "1.0", "end")

    def index(text: str) -> str:  # Tk may count an emoji as two characters
        line = text.count("\n") + 1
        rest = text.rsplit("\n", 1)[-1]
        column = 0
        while len(box.get(f"{line}.0", f"{line}.{column}")) < len(rest):
            column += 1
        while column and box.get(f"{line}.0", f"{line}.{column}") != rest:
            column += 1
        return f"{line}.{column}"

    box.tag_add("sel", index(before), index(before + body))
    return body


@pytest.mark.parametrize("event", ["<<Copy>>", "<<Cut>>"])
@pytest.mark.parametrize("text", TEXTS)
def test_the_compare_boxes_copy_the_transcript(root, text: str, event: str) -> None:
    box = _compare_box(root, text)
    shown = box.get("1.0", "end-1c")
    root.clipboard_clear()
    root.clipboard_append("before")
    box.event_generate(event)
    assert root.clipboard_get() == "before"  # nothing is selected
    _select(box, 0, len(shown))
    box.event_generate(event)
    assert root.clipboard_get() == text
    assert box.get("1.0", "end-1c") == shown  # read-only: Cut takes nothing away


def test_a_middle_click_pastes_the_transcript(root) -> None:
    text = "\n".join(TEXTS * 60)  # longer than one piece of a Tk selection transfer
    box = _compare_box(root, text)
    _select(box, 0, 5)
    box.tag_add("sel", "1.0", "end-1c")
    assert box.selection_get(selection="PRIMARY") == text


def test_some_latin_words_of_a_long_line_keep_their_spaces(root) -> None:
    box = _compare_box(root, TEXTS[0])
    at = box.get("1.0", "end-1c").index("Anna")
    assert NBSP in _select(box, at, at + len("Anna Maria Smith"))
    box.event_generate("<<Copy>>")
    assert root.clipboard_get() == "Anna Maria Smith"


def test_every_split_of_a_box_gives_the_whole_text(root) -> None:
    pick = random.Random(7)
    for text in TEXTS:
        box = _compare_box(root, text)
        size = len(box.get("1.0", "end-1c"))
        for _round in range(6):
            cut = pick.randrange(1, size)
            parts = []
            for start, end in ((0, cut), (cut, size)):
                _select(box, start, end)
                root.clipboard_clear()
                root.clipboard_append("")
                box.event_generate("<<Copy>>")
                parts.append(root.clipboard_get())
            assert "".join(parts) == text


def test_the_error_details_and_the_log_copy_without_marks(root, monkeypatch) -> None:
    from app.widgets import console, error_dialog

    line = "ذخیره فایل Final Report Version Two انجام نشد 3.5 GB"
    log = console.build_console(root)
    console.insert_log_line(log, embed_rtl(line))
    log.tag_add("sel", "1.0", "1.end")
    console._copy_selection(log)
    assert root.clipboard_get() == line

    monkeypatch.setattr(tk.Toplevel, "wait_window", lambda self, *a: found.append(self))
    monkeypatch.setattr(tk.Toplevel, "grab_set", lambda self: None)
    found: list[tk.Toplevel] = []
    error_dialog.show_error(root, "t", "m", detail=embed_rtl(line))

    def boxes(widget):
        for child in widget.winfo_children():
            if child.winfo_class() == "Text" and child is not log:
                yield child
            yield from boxes(child)

    detail = next(boxes(root))
    detail.tag_add("sel", "1.0", "end-1c")
    detail.event_generate("<<Copy>>")
    assert root.clipboard_get() == line
