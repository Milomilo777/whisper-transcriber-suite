"""A right-to-left row stays in one piece, a click finds the word it is on, and what is typed is saved."""
from __future__ import annotations

import json
import random
import sys
import tkinter as tk
from tkinter import font as tkfont

import pytest

from app.dialogs import transcript_viewer as tv
from app.i18n import RTL_PLATFORMS, embed_rtl, plain
from app.widgets import reading_text as rt

pytestmark = pytest.mark.skipif(sys.platform not in RTL_PLATFORMS, reason="Tk orders no right-to-left text here")

PERSIAN = [
    "امروز با خانم رضایی گفتگو می‌کنیم که بیست سال معلم بوده است.",
    "ایشان کتاب تازه‌ای نوشته‌اند و دربارهٔ آن حرف می‌زنند.",
    "خیلی خوشحالیم که اینجا هستیم و از شنوندگان هم تشکر می‌کنیم.",
    "در پایان به پرسش‌های شما جواب خواهیم داد.",
]
MIXED = "ما از Microsoft Word استفاده می‌کنیم و در سال 2024 حدود 3.5 GB داده جمع شد."
PIECES = ["سلام", "می\u200cشود", " ", "  ", "؟", "،", ".", "«نقل»", "(", ")", "مرحبا", "٢٠٢٤", "שלום", "ירושלים", "Word", "New York City",
          "25", "3.5 GB", "%", "🙂", "👩\u200d👩\u200d👧", "\n", "\u00a0", "ي\u064e", "\t", "e\u0301", "http://a.b/c?d=1", "\u200f", "\u202b", "\u202c"]


@pytest.fixture
def root():
    try:
        window = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    window._cue_drafts = set()  # type: ignore[attr-defined]
    yield window
    window.destroy()


def _box(root: tk.Tk, *bodies: str, width: int = 460, height: int = 400) -> rt.ReadingText:
    root.geometry(f"{width}x{height}")
    box = rt.ReadingText(root, wrap="word", width=1, height=1, font=("Segoe UI", 11), padx=10, pady=8)
    box.pack(fill="both", expand=True)
    for n, body in enumerate(bodies):
        tv.TranscriptViewer._insert_reading_text(box, body + "\n\n", f"paragraph_{n}", body)
    box.mark_set("insert", "1.0")
    box.configure(state="disabled")
    root.update()
    return box


def _cuts(box: tk.Text) -> list[tuple[str, str, str]]:
    """The marks and borders of the selection that stand inside a drawn row: Tk cuts the row there."""
    return [found for found in box.dump("1.0", "end", mark=True, tag=True)
            if (found[0] == "mark" or found[1] == "sel")
            and box.index(found[2]) != box.index(f"{found[2]} display linestart")]


def _press(box: tk.Text, x: int, y: int) -> None:
    box.event_generate("<Motion>", x=x, y=y)
    box.event_generate("<Button-1>", x=x, y=y)
    box.event_generate("<ButtonRelease-1>", x=x, y=y)


@pytest.mark.parametrize("row, runs", [
    ("abc", [(0, 3, False)]),
    ("سلام", [(0, 4, True)]),
    ("\u202bسلام ab 12\u202c", [(6, 11, False), (1, 6, True)]),
    ("\u202bسلام 12 34 دنیا\u202c", [(11, 16, True), (9, 11, False), (8, 9, True), (6, 8, False), (1, 6, True)]),
    ("\u202bسلام 3.5 ab\u202c", [(10, 12, False), (9, 10, True), (6, 9, False), (1, 6, True)]),
    ("ab سلام cd", [(0, 3, False), (3, 7, True), (7, 10, False)]),
    ("\u202bسلام \u202bدنیا \u202c\u202c", [(7, 11, True), (1, 6, True), (11, 12, False)]),
    ("", []),
])
def test_the_parts_of_a_row_as_they_stand_on_the_screen(row, runs) -> None:
    drawn = rt.visual_runs(row)
    seen = [i for first, end, rtl in drawn for i in (range(end - 1, first - 1, -1) if rtl else range(first, end))
            if row[i] not in "\u202a\u202b\u202c"]
    wanted = [i for first, end, rtl in runs for i in (range(end - 1, first - 1, -1) if rtl else range(first, end))
              if row[i] not in "\u202a\u202b\u202c"]
    assert seen == wanted


def test_nothing_the_mouse_or_a_key_does_cuts_a_row(root) -> None:
    box = _box(root, " ".join(PERSIAN), MIXED, " ".join(PERSIAN), height=120)
    box.focus_force()
    pick = random.Random(2)
    actions = ["<Right>", "<Left>", "<Down>", "<Up>", "<End>", "<Home>", "<Next>", "<Prior>", "<Shift-Left>",
               "<Shift-Down>", "<Control-Shift-Right>", "<Control-End>", "<Control-a>"]
    for step in range(120):
        x, y = pick.randrange(460), pick.randrange(120)
        kind = step % 4
        if kind == 0:
            _press(box, x, y)
        elif kind == 1:
            box.event_generate(pick.choice(actions))
        elif kind == 2:
            box.event_generate("<Button-1>", x=x, y=y)
            box.event_generate("<B1-Motion>", x=pick.randrange(460), y=pick.randrange(-20, 140), state=0x100)
            box.event_generate("<ButtonRelease-1>", x=x, y=y)
        else:
            box.event_generate("<Motion>", x=x, y=y)
            box.yview_scroll(-3 if box.yview()[0] else 3, "units")  # rows come into view under the pointer
        root.update()
        assert _cuts(box) == [], step


def test_a_left_to_right_box_is_left_to_tk(root) -> None:
    box = _box(root, "Plain English text that is long enough for more than one row of this small box, surely.")
    _press(box, 200, 15)
    assert box.index("insert") != "1.0" and box._covers == []
    assert box._pressed(None) is None and box._dragged(0, 0) is None  # type: ignore[arg-type]


def test_a_click_finds_the_letter_it_is_on(root) -> None:
    text = " ".join(PERSIAN)
    box = _box(root, text)
    font = tkfont.Font(root=root, font=box.cget("font"))
    shown = box.get("1.0", "1.end")
    for sentence in PERSIAN:
        for word in (word for word in sentence.split() if len(word) > 2):
            at = shown.index(word, shown.index(plain(sentence).split()[0]))
            first = box.index(f"1.{at} display linestart")
            x, y, width, height, _baseline = box.dlineinfo(first) or pytest.fail("not on the screen")
            before = plain(box.get(first, f"1.{at}"))
            if box.get(f"{first} display lineend").isspace():
                width -= font.measure(" ")  # Windows draws the space at the end of a row at the right
            point = x + width - font.measure(before) - font.measure(word) // 2
            found = box.character_at(point, y + height // 2)
            assert at <= int(found.split(".")[1]) < at + len(word), word


def test_a_latin_word_in_the_sentence_is_found_too(root) -> None:
    box = _box(root, MIXED, width=900)
    shown = box.get("1.0", "1.end")
    row = box._row("1.0")
    assert row is not None
    for n in range(len(shown)):
        for run in row.runs:
            if run[0] <= n < run[1] and shown[n] not in "\u202a\u202b\u202c\u200f":
                left, right = sorted((rt._edge(row, run, n), rt._edge(row, run, n + 1)))
                if right - left > 2:
                    assert box.character_at((left + right) // 2, row.y + 5) == f"1.{n}"
    word = next(run for run in row.runs if "Microsoft" in shown[run[0]:run[1]])
    before = next(run for run in row.runs if "ما" in shown[run[0]:run[1]])
    assert word[4] <= before[3]  # to the left of the words before it


@pytest.mark.parametrize("body", [" ".join(PERSIAN), MIXED + " " + PERSIAN[0]])
def test_a_drag_copies_the_words_it_marks(root, body) -> None:
    box = _box(root, body)
    pick = random.Random(4)
    copied = 0
    for _round in range(25):
        points = [(pick.randrange(20, 440), pick.randrange(10, 90)) for _ in range(2)]
        ends = [len(plain(box.get("1.0", box._gap_at(*point)))) for point in points]
        box.event_generate("<Button-1>", x=points[0][0], y=points[0][1])
        box.event_generate("<B1-Motion>", x=points[1][0], y=points[1][1], state=0x100)
        box.event_generate("<ButtonRelease-1>", x=points[1][0], y=points[1][1])
        root.clipboard_clear()
        root.clipboard_append("")
        box.event_generate("<<Copy>>")
        assert root.clipboard_get() == (body + "\n\n")[min(ends):max(ends)]
        copied += ends[0] != ends[1]
        assert (box.selected() is not None) == (ends[0] != ends[1])
        seen = [part for cut in box._cut if (part := plain(box.get(*cut)).strip())]
        assert any(cover.winfo_manager() for cover in box._covers) or not seen
    assert copied > 10


def test_a_click_on_marked_words_reaches_the_text(root) -> None:
    box = _box(root, PERSIAN[0])
    clicked = []
    box.tag_bind("paragraph_0", "<Button-1>", lambda event: clicked.append((event.x, event.y)))
    box.select("1.10", "1.30")
    root.update()
    cover = next(cover for cover in box._covers if cover.winfo_manager())
    cover.event_generate("<Motion>", x=4, y=6)
    cover.event_generate("<Button-1>", x=4, y=6)
    assert clicked == [(cover.winfo_x() + 4, cover.winfo_y() + 6)]
    assert box.selected() is None and not cover.winfo_manager()


def test_a_full_row_keeps_room_at_the_right(root) -> None:
    assert int(str(_box(root, MIXED).tag_cget(rt.RTL_TAG, "rmargin"))) > 0


# -- the editor of one line ---------------------------------------------------


def _editor(root: tk.Tk, monkeypatch, text: str) -> tv.EditCueDialog:
    monkeypatch.setattr(tv.EditCueDialog, "wait_window", lambda *_a: None)
    dialog = tv.EditCueDialog(root, text)  # type: ignore[arg-type]
    root.update()
    return dialog


def test_the_editor_shows_a_right_to_left_text_in_order(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, MIXED)
    view = dialog.view
    assert view.winfo_manager() == "place" and view.get("1.0", "end-1c") == embed_rtl(MIXED)
    for at in (0, 9, 20, 50, len(MIXED)):
        dialog.text.mark_set("insert", f"1.{at}")
        view.follow()
        root.update()
        assert _cuts(view) == [] and view._bar.winfo_ismapped()
    dialog.text.delete("1.0", "end")
    dialog.text.insert("1.0", "Now in English")
    root.update()
    assert view.winfo_manager() == ""  # the box itself, as before
    dialog.text.insert("1.0", "سلام ")
    root.update()
    assert view.winfo_manager() == "place"
    dialog.cancel()


def test_a_left_to_right_line_is_edited_as_before(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, "Hello world")
    assert dialog.view.winfo_manager() == "" and dialog.text.bbox("1.0") is not None
    dialog.cancel()


def test_the_keys_reach_the_text_and_the_view_follows(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, "سلام دنیا")
    box, view = dialog.text, dialog.view
    box.focus_force()
    root.update()
    steps = [("<BackSpace>", "سلام دنی", "1.8"), ("<Right>", "سلام دنی", "1.7"), ("<Left>", "سلام دنی", "1.8"),
             ("<Home>", "سلام دنی", "1.0"), ("<Delete>", "لام دنی", "1.0"), ("<End>", "لام دنی", "1.7"),
             ("<Shift-Home>", "لام دنی", "1.0"), ("<BackSpace>", "", "1.0")]
    box.mark_set("insert", "end-1c")
    for key, text, caret in steps:
        box.event_generate(key)
        root.update()
        assert (box.get("1.0", "end-1c"), box.index("insert")) == (text, caret), key
        assert "".join(part for _shown, part in view._parts) == text and _cuts(view) == []
        assert not text or view._to_box(view._caret) == caret
    dialog._draft_history(box.edit_undo)
    root.update()
    assert box.get("1.0", "end-1c") and view.winfo_manager() == "place"
    dialog.cancel()


def test_where_the_letters_are_shaped_the_text_is_shown_below_the_box(root, monkeypatch) -> None:
    monkeypatch.setattr(rt, "rtl_shaped", lambda: True)
    monkeypatch.setattr(rt, "display", lambda text, logical=False: text[::-1])
    dialog = _editor(root, monkeypatch, "سلام")
    assert dialog.view.winfo_manager() == "pack" and dialog.view.get("1.0", "end-1c") == "مالس"
    dialog.text.insert("end", "!")
    root.update()
    assert dialog.view.get("1.0", "end-1c") == "!مالس"
    dialog.ok()
    assert dialog.result == "سلام!"


@pytest.mark.parametrize("text", [*PERSIAN, MIXED, "سلام 🙂 خوب\nخط دوم  \n\n  Word", "  שלום Tel Aviv 12  ", "مرحبا\t٢٠٢٤ \u202bx\u202c y"])
def test_each_place_of_the_text_has_its_place_on_the_screen(root, monkeypatch, text) -> None:
    dialog = _editor(root, monkeypatch, text)
    for line, body in enumerate(text.split("\n"), 1):
        for at in range(len(body) + 1):
            index = f"{line}.{rt._tk_length(body[:at])}"
            shown = dialog.view._from_box(index)
            assert dialog.view._to_box(shown) == index
            assert plain(dialog.view.get(f"{line}.0", shown)).rstrip("\u200f").replace("\u00a0", " ") \
                == plain(body[:at]).rstrip("\u200f").replace("\u00a0", " ")
    dialog.cancel()


def test_left_goes_on_in_a_right_to_left_line(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, PERSIAN[0])
    dialog.text.mark_set("insert", "1.5")
    dialog.text.event_generate("<<PrevChar>>")  # what the Left key asks for
    assert dialog.text.index("insert") == "1.6"
    dialog.text.event_generate("<<SelectNextWord>>")
    assert dialog.text.get("sel.first", "sel.last") == PERSIAN[0][5:6] or dialog.text.index("sel.last") == "1.6"
    dialog.cancel()


@pytest.mark.parametrize("seed", range(6))
def test_the_saved_text_is_the_typed_text(root, monkeypatch, seed) -> None:
    pick = random.Random(seed)

    def some() -> str:
        return "".join(pick.choice(PIECES) for _ in range(pick.randint(1, 6)))

    wanted = "سلام " + some() * 3
    dialog = _editor(root, monkeypatch, wanted)
    box, view = dialog.text, dialog.view
    root.update()
    history = [wanted]
    for _step in range(60):
        kind = pick.randrange(8)
        if kind <= 2 and view.winfo_manager():
            x, y = pick.randrange(1, view.winfo_width()), pick.randrange(1, 120)
            view.event_generate("<Button-1>", x=x, y=y)
            if kind == 2:
                view.event_generate("<B1-Motion>", x=pick.randrange(1, view.winfo_width()), y=y, state=0x100)
            view.event_generate("<ButtonRelease-1>", x=x, y=y)
        elif kind == 3:
            box.event_generate(pick.choice(("<<PrevChar>>", "<<NextWord>>", "<<SelectPrevChar>>", "<<PrevLine>>",
                                            "<<SelectNextLine>>", "<<LineEnd>>", "<<SelectAll>>")))
        ends = [str(end) for end in box.tag_ranges("sel")] or [box.index("insert")] * 2
        first, last = (len(box.get("1.0", end)) for end in ends)
        if ends[1] == box.index("end"):
            last = len(wanted)
        if kind in (4, 5):
            typed = some()
            root.tk.call("tk::TextInsert", box, typed)
            wanted = wanted[:first] + typed + wanted[last:]
        elif kind == 6 and first < last:
            box.event_generate("<<Cut>>")
            assert root.clipboard_get() == wanted[first:last]
            wanted = wanted[:first] + wanted[last:]
            box.mark_set("insert", "1.0")
            box.event_generate("<<Paste>>")
            wanted = history[-1][first:last] + wanted
        elif kind == 7 and first == last:
            box.edit_separator()
            box.insert("insert", "خ")
            box.edit_separator()
            dialog._draft_history(box.edit_undo)
        root.update()
        assert box.get("1.0", "end-1c") == wanted
        assert "".join(text for _shown, text in view._parts) == wanted
        assert not view.winfo_manager() or _cuts(view) == []
        history.append(wanted)
    dialog.ok()
    assert dialog.result == wanted


def test_the_split_dialog_puts_the_break_where_the_click_was(root, monkeypatch) -> None:
    monkeypatch.setattr(tv.SplitCueDialog, "wait_window", lambda *_a: None)
    text = PERSIAN[0] + " " + PERSIAN[1]
    dialog = tv.SplitCueDialog(root, {"start": 0.0, "end": 8.0, "text": text})  # type: ignore[arg-type]
    root.update()
    view = next(child for child in dialog.fields[0].master.winfo_children() if isinstance(child, rt.EditView))
    if sys.platform == "win32":  # Courier New has no such letters: the words came out reversed
        assert tkfont.Font(root=root, font=view.cget("font")).actual("family") == "Segoe UI"
    at = text.index(PERSIAN[1])
    for x in range(1, view.winfo_width(), 3):
        for y in range(5, 80, 8):
            if view._to_box(view._gap_at(x, y)) == f"1.{at}":
                _press(view, x, y)
                assert dialog.validate() and dialog.result == (at, None)
                dialog.cancel()
                return
    pytest.fail("the place between the two sentences was not found")


# -- in the viewer --------------------------------------------------------------


def test_a_click_plays_and_a_double_click_corrects_the_sentence_under_it(root, tmp_path, monkeypatch) -> None:
    root.app_config = {}  # type: ignore[attr-defined]
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, "no player in this test"))
    path = tmp_path / "talk.json"
    path.write_text(json.dumps([{"start": n * 5, "end": n * 5 + 5, "text": text} for n, text in enumerate(PERSIAN)]),
                    encoding="utf-8")
    viewer = tv.TranscriptViewer(root, str(path))
    viewer.update()
    box = viewer._reading_text
    assert len(viewer._reading_paragraphs) == 1 and viewer._reading_enabled.get()
    seeks: list[float] = []
    edited: list[int] = []
    monkeypatch.setattr(viewer, "_seek_to", seeks.append)
    monkeypatch.setattr(viewer, "_correct_line_at", edited.append)
    shown = box.get("1.0", "1.end")
    for n, sentence in enumerate(PERSIAN):
        for word in (sentence.split()[0], sentence.split()[-1]):
            at = " ".join(PERSIAN).index(sentence) + sentence.rindex(word)
            place = f"1.{(rt._shown_places(' '.join(PERSIAN), shown) or [])[at] + 1}"
            row = box._row(place)
            assert row is not None
            at = len(box.get(row.first, place))
            run = next(run for run in row.runs if run[0] <= at < run[1])
            x, y = (rt._edge(row, run, at) + rt._edge(row, run, at + 1)) // 2, row.y + 5
            del seeks[:], edited[:]
            box.event_generate("<Motion>", x=x, y=y)
            for when in (1000, 1100):
                box.event_generate("<Button-1>", x=x, y=y, time=when + n * 5000 + 2000 * (word == sentence.split()[0]))
            assert seeks[0] == n * 5 and edited == [n]
    viewer._on_close()
