"""A right-to-left row stays in one piece, a click finds the word it is on, and what is typed is saved."""
from __future__ import annotations

import json
import random
import sys
import tkinter as tk
from tkinter import font as tkfont
from types import SimpleNamespace

import pytest

from app.app import App
from app.dialogs import transcript_viewer as tv
from app.i18n import RTL_PLATFORMS, embed_rtl, plain
from app.theme import script_fonts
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


OTHER_LAYOUT = {"F9": 65, "F5": 67, "F6": 88, "F7": 86}  # select all, copy, cut, paste


@pytest.fixture
def menus(root, monkeypatch):
    """The menu and the Ctrl keys every text field of the program gets. Ctrl+F9, F5, F6 and F7 stand for
    Ctrl+A, C, X and V typed on a keyboard with no Latin letters."""
    root._clipboard_action = lambda keysym, _code: App._clipboard_action("", OTHER_LAYOUT.get(keysym, 0))
    monkeypatch.setattr(sys, "platform", "win32") if sys.platform == "darwin" else None
    App._install_clipboard_keys(root)
    App._install_text_context_menu(root)
    opened: list[tuple[tk.Menu, int, int]] = []
    monkeypatch.setattr(tk.Menu, "tk_popup", lambda menu, x, y, *_a: opened.append((menu, x, y)))
    return opened


def _choose(menus: list, item: str) -> None:
    menu = menus[-1][0]
    menu.invoke(next(n for n in range(menu.index("end") + 1)
                     if menu.type(n) == "command" and menu.entrycget(n, "label") == item))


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
    carets = []
    box.bind("<Return>", lambda _event: (carets.append(box.caret), "break")[1])  # as in the viewer
    root.bind_class("Text", "<F8>", lambda _event: "break")  # a binding of the program ends the key
    actions = ["<Right>", "<Left>", "<Down>", "<Up>", "<End>", "<Home>", "<Next>", "<Prior>", "<Shift-Left>",
               "<Shift-Down>", "<Control-Shift-Right>", "<Control-End>", "<Control-a>", "<Control-c>", "<Return>",
               "<F8>", "<ButtonRelease-2>"]
    for step in range(200):
        x, y = pick.randrange(460), pick.randrange(120)
        kind = step % 4
        if kind == 0:
            _press(box, x, y)
        elif kind == 1:
            if box._caret == "1.0":
                _press(box, x, y)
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
    assert len(set(carets)) > 1


def test_a_key_that_ends_early_leaves_the_selection_whole(root) -> None:
    box = _box(root, " ".join(PERSIAN), MIXED)
    box.focus_force()
    seeks: list[float] = []
    viewer = SimpleNamespace(_reading_text=box, _seek_to=seeks.append, _reading_paragraphs=[
        SimpleNamespace(start=0.0), SimpleNamespace(start=9.0)])
    box.bind("<Return>", lambda event: tv.TranscriptViewer._seek_reading_caret(viewer, event))  # type: ignore[arg-type]
    root.bind_class("Text", "<F8>", lambda _event: "break")
    row = box._row("3.0")
    assert row is not None
    box.event_generate("<Button-1>", x=300, y=row.y + 5)
    box.event_generate("<B1-Motion>", x=200, y=row.y + 5, state=0x100)
    box.event_generate("<ButtonRelease-1>", x=200, y=row.y + 5)
    chosen = box.selected()
    assert chosen and chosen[0].startswith("3.")
    for key in ("<Command-c>" if sys.platform == "darwin" else "<Control-c>", "<F8>", "<Return>"):
        box.event_generate(key)
        root.update()
        assert _cuts(box) == [] and box.selected() == chosen, key
    assert root.clipboard_get() == plain(box.get(*chosen)).replace("\u00a0", " ") and seeks == [9.0]


@pytest.mark.parametrize("way", ["menu", "key", "event"])
def test_all_is_selected_whatever_was_selected_before(root, menus, way) -> None:
    box = _box(root, " ".join(PERSIAN), MIXED)
    box.focus_force()
    box.event_generate("<Button-1>", x=300, y=15)
    box.event_generate("<B1-Motion>", x=200, y=15, state=0x100)
    box.event_generate("<ButtonRelease-1>", x=200, y=15)
    root.update()
    assert box.selected() and any(cover.winfo_manager() for cover in box._covers)
    if way == "menu":  # over the marked words too
        cover = next(cover for cover in box._covers if cover.winfo_manager())
        cover.event_generate("<Button-3>", x=3, y=3, rootx=700, rooty=500)
        assert menus[-1][1:] == (700, 500)
        _choose(menus, "Select all")
        _choose(menus, "Copy")
    elif way == "key":
        box.event_generate("<Control-F9>")
        box.event_generate("<Control-F5>")
    else:
        box.event_generate("<<SelectAll>>")
        box.event_generate("<<Cut>>")
    root.update()
    assert root.clipboard_get().strip() == " ".join(PERSIAN) + "\n\n" + MIXED
    assert _cuts(box) == []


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


def test_the_long_time_of_a_mac_event_is_taken_back(root) -> None:
    assert rt._time(SimpleNamespace(time=5)) == 5  # type: ignore[arg-type]
    late = rt._time(SimpleNamespace(time=0x1_2345_6789))  # type: ignore[arg-type]
    box = _box(root, PERSIAN[0])
    box.event_generate("<Button-1>", x=5, y=5, time=late)


def test_a_full_row_keeps_room_at_the_right(root) -> None:
    assert int(str(_box(root, MIXED).tag_cget(rt.RTL_TAG, "rmargin"))) > 0


# -- the editor of one line ---------------------------------------------------


def _editor(root: tk.Tk, monkeypatch, text: str) -> tv.EditCueDialog:
    monkeypatch.setattr(tv.EditCueDialog, "wait_window", lambda *_a: None)
    dialog = tv.EditCueDialog(root, text)  # type: ignore[arg-type]
    root.update()
    return dialog


def _seen(view: rt.EditView) -> str:
    """The text in the view, its rows put together again."""
    return "\n".join("".join(rows) for rows in _rows(view))


def _rows(view: rt.EditView) -> list[list[str]]:
    """The rows of each line of the text; each is one row on the screen as well."""
    lines = view.get("1.0", "end-1c").split("\n")
    root = view.winfo_toplevel()
    root.update_idletasks()
    for row in range(1, len(lines) + 1):
        # (A tab that does not fit takes a row for itself.)
        assert view.index(f"{row}.0 display lineend") == view.index(f"{row}.end") or lines[row - 1][-1] == "\t"
    rows = iter(lines)
    found = [[next(rows) for _row in paragraph.rows] for paragraph in view._paragraphs]
    assert not list(rows)
    return found


def test_the_editor_shows_a_right_to_left_text_in_order(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, MIXED)
    view = dialog.view
    assert view.winfo_manager() == "place"
    assert _seen(view) == embed_rtl(MIXED).rstrip("\u202c")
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


def test_the_caret_does_not_cover_a_full_stop(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, "در پایان جواب خواهیم داد.")
    view = dialog.view
    dialog.text.mark_set("insert", "end-1c")
    view.follow()
    root.update()
    row = view._row(view._caret)
    assert row is not None
    assert view._bar.winfo_x() + view._bar.winfo_width() == min(left for _a, _b, _rtl, left, _r in row.runs)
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
        assert not text or "\n".join(line.text for line in view._paragraphs) == text
        assert _cuts(view) == []
        assert not text or view._to_box(view._caret) == caret
    dialog._draft_history(box.edit_undo)
    root.update()
    assert box.get("1.0", "end-1c") and view.winfo_manager() == "place"
    box.mark_set("insert", "end-1c")
    root.tk.call("tk::TextInsert", box, " ".join(PERSIAN))
    box.event_generate("<Shift-Home>")  # before the view has heard of the text
    assert len(view._paragraphs[0].rows) > 1
    assert box.get("sel.first", "sel.last") == plain(view.get("end-1c linestart", "end-1c"))
    dialog.cancel()


@pytest.mark.parametrize("before", [18, 19, 20, 39])
def test_an_emoji_is_deleted_and_passed_as_a_whole(root, monkeypatch, before) -> None:
    head = ("سلام دنیا " * 8)[:before]
    dialog = _editor(root, monkeypatch, head + "🙂" + " ممنون")
    box = dialog.text
    box.focus_force()
    after = f"1.{before + rt._tk_length('🙂')}"
    box.mark_set("insert", f"1.{before}")
    root.update()
    box.event_generate("<Left>")  # on, in a right-to-left line
    root.update()
    assert box.index("insert") == after
    box.event_generate("<BackSpace>")
    root.update()
    assert box.get("1.0", "end-1c") == head + " ممنون"
    dialog._draft_history(box.edit_undo)
    box.mark_set("insert", f"1.{before}")
    root.update()
    box.event_generate("<Delete>")
    root.update()
    dialog.ok()
    assert dialog.result == (head + " ممنون").strip()


def test_select_all_of_the_menu_leaves_the_view_where_it_is(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, " ".join(PERSIAN) * 6)
    dialog.text.mark_set("insert", "1.4")
    dialog.view.follow()
    root.update()
    assert dialog.view.yview()[0] == 0.0 and dialog.view.yview()[1] < 1.0
    dialog.view.event_generate("<<SelectAll>>")
    root.update()
    assert dialog.text.index("insert") == "1.4"
    assert dialog.view.yview()[0] == 0.0 and _shows_all(dialog.view)
    dialog.cancel()


def _shows_all(view: rt.EditView) -> bool:
    """All of the text is seen as selected."""
    chosen = [view._to_box(end) for end in view.selected() or ()]
    return chosen == ["1.0", view._box.index("end-1c")] and (
        bool(view.tag_ranges("sel")) or any(cover.winfo_manager() for cover in view._covers))


@pytest.mark.parametrize("text", [MIXED, " ".join(PERSIAN * 3)])
def test_the_menu_over_the_editor_is_that_of_its_text(root, menus, monkeypatch, text) -> None:
    dialog = _editor(root, monkeypatch, text)
    box, view = dialog.text, dialog.view
    box.focus_set()
    box.mark_set("insert", "1.4")
    view.follow()
    view.event_generate("<Button-3>", x=60, y=12, rootx=640, rooty=480)
    assert menus[-1][1:] == (640, 480)
    assert dialog.focus_lastfor() is box and box.index("insert") == "1.4"  # as in a box without a view
    _choose(menus, "Select all")
    root.update()
    assert _shows_all(view)
    cover = next((cover for cover in view._covers if cover.winfo_manager()), view)
    cover.event_generate("<Button-3>", x=3, y=3, rootx=1, rooty=1)
    _choose(menus, "Cut")
    root.update()
    assert root.clipboard_get() == text and box.get("1.0", "end-1c") == "" and view.winfo_manager() == ""
    _choose(menus, "Paste")
    root.update()
    assert box.get("1.0", "end-1c") == text and view.winfo_manager() == "place"
    assert dialog.focus_lastfor() is box and view._to_box(view._caret) == box.index("insert")
    dialog.cancel()


@pytest.mark.parametrize("name", ["<Button-2>", "<Control-Button-1>"])
def test_on_a_mac_the_menu_opens_with_its_two_clicks(root, monkeypatch, name) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    opened: list[tk.Misc] = []
    monkeypatch.setattr(tk.Menu, "tk_popup", lambda menu, *_a: opened.append(menu.master))
    App._install_text_context_menu(root)
    box = _box(root, MIXED)
    box.event_generate(name, x=60, y=12)
    assert opened.pop() is box
    dialog = _editor(root, monkeypatch, MIXED)
    dialog.text.mark_set("insert", "1.4")
    dialog.view.follow()
    root.update()
    dialog.view.event_generate(name, x=60, y=12)
    root.update()
    assert opened.pop() is dialog.text and not opened
    assert dialog.text.index("insert") == "1.4" == dialog.view._to_box(dialog.view._caret)
    dialog.cancel()


def test_a_keyboard_without_latin_letters_does_the_same(root, menus, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, MIXED)
    box, view = dialog.text, dialog.view
    box.focus_force()
    root.update()

    def key(name: str) -> None:
        box.event_generate(f"<Control-{name}>")
        root.update()

    key("F9")
    assert _shows_all(view)
    key("F5")
    assert root.clipboard_get() == MIXED and _shows_all(view)
    key("F6")
    assert box.get("1.0", "end-1c") == "" and view.winfo_manager() == ""
    key("F7")
    assert view._paragraphs[0].text == box.get("1.0", "end-1c") == MIXED
    for letter, text in (("Z", ""), ("Y", MIXED)):  # Persian "za" and "ghain" are on these keys
        box._shortcut_actions[ord(letter)](SimpleNamespace(state=4))  # type: ignore[attr-defined]
        root.update()
        assert box.get("1.0", "end-1c") == text
    dialog.cancel()


@pytest.mark.skipif(sys.platform == "darwin", reason="Button-2 is the right button there: it opens the menu")
def test_a_middle_click_pastes_where_the_pointer_is(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, PERSIAN[0])
    box, view = dialog.text, dialog.view
    box.tag_add("sel", "1.0", "1.6")
    root.update()
    word = PERSIAN[0].index("رضایی")
    row = view._row(view._from_box(f"1.{word}"))
    assert row is not None
    at = len(view.get(row.first, view._from_box(f"1.{word}")))
    x = rt._edge(row, next(run for run in row.runs if run[0] <= at < run[1]), at)
    view.event_generate("<Button-2>", x=x, y=row.y + 5)
    view.event_generate("<ButtonRelease-2>", x=x, y=row.y + 5)
    root.update()
    assert box.get("1.0", "end-1c") == PERSIAN[0][:word] + PERSIAN[0][:6] + PERSIAN[0][word:]
    assert _cuts(view) == []
    dialog.cancel()


def test_end_stays_in_the_row(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, " ".join(PERSIAN))
    box, view = dialog.text, dialog.view
    box.focus_force()
    box.mark_set("insert", "1.3")
    root.update()
    box.event_generate("<End>")
    row = plain(view.get("1.0", "1.end"))
    assert row.endswith(" ") and view._caret.startswith("1.")
    assert box.index("insert") == f"1.{len(row) - 1}"
    box.event_generate("<Down>")
    assert view._caret.startswith("2.")
    dialog.cancel()


def test_the_wheel_takes_the_caret_along(root, monkeypatch) -> None:
    dialog = _editor(root, monkeypatch, " ".join(PERSIAN * 8))
    view = dialog.view
    dialog.text.mark_set("insert", "1.0")
    view.follow()
    root.update()
    assert view._bar.winfo_ismapped()
    view.event_generate("<MouseWheel>", delta=-1200, x=30, y=30)
    root.update()
    assert view.yview()[0] > 0 and not view._bar.winfo_ismapped()
    view.event_generate("<MouseWheel>", delta=1200, x=30, y=30)
    root.update()
    assert view._bar.winfo_ismapped()
    dialog.cancel()


def test_one_letter_in_a_long_text_draws_little_anew(root, monkeypatch) -> None:
    """Tk lays out a paragraph from its beginning for each change and each question about it."""
    text = " ".join(PERSIAN * 28)[:6900]
    dialog = _editor(root, monkeypatch, text)
    box, view = dialog.text, dialog.view
    call, told = view.tk.call, []

    def told_call(*args):
        words = args[0] if len(args) == 1 and isinstance(args[0], tuple) else args
        if words and str(words[0]) == str(view):
            told.append(" ".join(map(str, words[1:])))
        return call(*args)

    for at in (5, 3000, 6900):
        box.mark_set("insert", f"1.{at}")
        view.follow()
        root.update()
        for typed in ("و", " "):
            del told[:]
            with monkeypatch.context() as listening:
                listening.setattr(view, "tk", SimpleNamespace(
                    call=told_call, eval=box.tk.eval, splitlist=box.tk.splitlist, getint=box.tk.getint,
                    getboolean=box.tk.getboolean, createcommand=box.tk.createcommand,
                    deletecommand=box.tk.deletecommand))
                root.tk.call("tk::TextInsert", box, typed)
                view.follow()
                root.update()
            assert told and sum(map(len, told)) < 3000 and sum("display line" in words for words in told) < 9, at
        assert view._paragraphs[0].text == box.get("1.0", "end-1c")
    assert max(map(len, view.get("1.0", "end-1c").split("\n"))) < 300
    # The box behind the view is as slow; its pieces go when it is seen again.
    assert len([name for name in box.mark_names() if name.startswith("piece")]) > 300
    box.delete("1.0", "end")
    box.insert("1.0", "English")
    root.update()
    assert view.winfo_manager() == "" and set(box.mark_names()) <= {"insert", "current", f"tk::anchor{box}"} | {
        name for name in box.mark_names() if name.startswith("tk::")}
    dialog.cancel()


def test_the_rows_of_one_line_stand_as_close_as_in_a_plain_box(root) -> None:
    root.geometry("300x400")
    text = "\n".join([" ".join(PERSIAN), PERSIAN[3], " ".join(PERSIAN[:2])])
    box = tk.Text(root, width=1, height=1, wrap="word", spacing2=7)
    script_fonts.use_text_font(box)
    box.insert("1.0", text)
    box.pack(fill="both", expand=True)
    root.update()

    def heights(widget: tk.Text) -> list[int]:
        """Of the rows on the screen."""
        found: list[int] = []
        y = 0
        while y < 330 and (info := widget.dlineinfo(f"@0,{y}")) and info[1] >= y:
            found.append(info[3])
            y = info[1] + info[3]
        return found

    before = heights(box)
    view = rt.EditView(box)
    root.update()
    assert view.winfo_manager() == "place" and len(set(before)) > 1
    for _again in range(2):
        assert heights(view) == before
        box.insert("1.4", "، آن کتاب بزرگ ")
        root.update()
        box.delete("1.4", "1.19")
        root.update()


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
            first = 1 + sum(len(paragraph.rows) for paragraph in dialog.view._paragraphs[:line - 1])
            assert plain(dialog.view.get(f"{first}.0", shown).replace("\n", "")).rstrip("\u200f").replace("\u00a0", " ") \
                == plain(body[:at]).rstrip("\u200f").replace("\u00a0", " ").replace(
                    "\t", " " if sys.platform == "darwin" else "\t")
    dialog.cancel()


def test_a_tab_is_drawn_as_a_space_on_a_mac(root, monkeypatch) -> None:
    """Tk there wraps a row that holds a tab a second time, and words of it are not seen."""
    dialog = _editor(root, monkeypatch, "سلام دنیا")
    with monkeypatch.context() as mac:
        mac.setattr(rt.sys, "platform", "darwin")
        shown = dialog.view._lay(1, "سلام\tدنیا", None).shown
    assert "\t" not in shown and " " in shown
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
        if view.winfo_manager():
            assert "\n".join(paragraph.text for paragraph in view._paragraphs) == wanted
            rows, rtl = _rows(view), rt.begins_rtl(wanted)
            assert "\n".join("".join(part) for part in rows).translate(rt._NOT_DRAWN).replace("\u00a0", " ") \
                == wanted.translate(rt._NOT_DRAWN).replace("\u00a0", " ").replace(
                    "\t", " " if sys.platform == "darwin" else "\t")
            assert [str(end) for end in view.tag_ranges(rt.RTL_TAG)] == (["1.0", view.index("end-1c")] if rtl else [])
            view._write(wanted, anew=True)  # all at once
            assert _rows(view) == rows
            view._state = ()
            view.follow()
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
    del seeks[:]
    box.focus_force()
    viewer.update()
    box.event_generate("<Left>")
    box.event_generate("<Return>")
    viewer.update()
    assert seeks == [viewer._reading_paragraphs[0].start] and _cuts(box) == []
    del seeks[:]
    click = SimpleNamespace(x=x, y=y, state=0x4)
    if sys.platform == "darwin":
        monkeypatch.setattr(sys, "platform", "win32")
    viewer._seek_reading_point(click, 0)  # type: ignore[arg-type]
    monkeypatch.setattr(sys, "platform", "darwin")
    viewer._seek_reading_point(click, 0)  # type: ignore[arg-type]
    assert len(seeks) == 1  # on a Mac it opens the menu
    viewer._on_close()
