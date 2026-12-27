"""A right-to-left text in the viewer where Tk neither joins nor orders it (Linux), whatever the
language of the interface: readable, broken into rows from its beginning, and copied, clicked and
edited as the text it is. Runs on every system: only the answer "Tk cannot do it here" is set."""
from __future__ import annotations

import json
import random
import subprocess
import sys
import threading
import time
import tkinter as tk
from types import SimpleNamespace
from tkinter import font as tkfont

import pytest

pytest.importorskip("arabic_reshaper")
pytest.importorskip("bidi")

from app import i18n, rtl_shaping
from app.dialogs import transcript_viewer as tv
from app.widgets import reading_text as rt
from app.widgets.shaped_rows import ShapedRows, for_label
from tests.timing import HANG_TIMEOUT

MARKS = {chr(c) for c in (0x200C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A), 0xA0)}
PERSIAN = [
    "امروز با خانم رضایی گفتگو می‌کنیم که بیست سال معلم بوده است.",
    "ما از Microsoft Word (نسخهٔ 2024) استفاده می‌کنیم؛ نشانی https://example.org/a(b)?x=1 است.",
    "خیلی خوشحالیم که اینجا هستیم و از شنوندگان هم تشکر می‌کنیم.",
]
TEXTS = [" ".join(PERSIAN), "He said سلام دنیا and left (خداحافظ).", "שלום עולם, זה מבחן 12 ארוך (מאוד) של שורות רבות.",
         "أهلاً بالعالم لا إله إلا الله مُحَمَّد", "سلام\n\nPlain English line.\nپایان 🙂 خوب", "پ" * 300, ""]


@pytest.fixture
def linux(monkeypatch):
    here = frozenset({sys.platform})
    for module in (i18n, rtl_shaping, tv):
        monkeypatch.setattr(module, "SHAPED_PLATFORMS", here)
    for module in (i18n, rt):
        monkeypatch.setattr(module, "RTL_PLATFORMS", frozenset())
    i18n.set_language("en")


@pytest.fixture
def root(linux):
    try:
        window = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    window._cue_drafts = set()  # type: ignore[attr-defined]
    window.geometry("420x300+40+40")
    yield window
    window.destroy()


def _box(root: tk.Tk, text: str, copied: list[str] | None = None) -> tuple[rt.ReadingText, ShapedRows]:
    box = rt.ReadingText(root, copied.append if copied is not None else None, wrap="word", padx=10, pady=8)
    box.pack(fill="both", expand=True)
    box.add_text(text, text, "body", rtl=rt.begins_rtl(text))
    root.update()
    assert box._shaped is not None
    return box, box._shaped


def _characters(box: rt.ReadingText, rows: ShapedRows):
    """Every drawn character that can be seen: its place in the text, its direction and its box."""
    for n, line in enumerate(rows._lines):
        for column, place in enumerate(line.places):
            bounds = box.bbox(rows._column(n, column))
            if bounds and bounds[2] > 2:
                yield line, place, line.turned[column], bounds


def _marked(box: rt.ReadingText, rows: ShapedRows) -> set[int]:
    """The places of the characters drawn as selected."""
    return {place for n, line in enumerate(rows._lines) for column, place in enumerate(line.places)
            if "sel" in box.tag_names(rows._column(n, column))}


def test_the_viewer_shapes_a_transcript_in_an_english_interface(linux) -> None:
    for spoken in PERSIAN:
        shown = tv._in_reading_order(spoken)
        assert shown == str(rtl_shaping.visual(spoken, logical_input=True)) != spoken
        assert not MARKS & set(shown)
        assert i18n.plain(shown) == spoken
    mixed = "He said سلام دنیا."
    assert tv._in_reading_order(mixed) == "He said " + rtl_shaping.visual("سلام دنیا") + "."
    assert tv._in_reading_order("Plain English.") == "Plain English."
    assert tv._version_text(mixed)[1] is False


def test_cutting_a_row_of_the_list_remembers_only_what_is_shown(linux) -> None:
    text = "زندگی زیباست و ما خوشحالیم که " * 12
    tree = SimpleNamespace(winfo_width=lambda: 640, column=lambda _name, _option: 400)
    viewer = SimpleNamespace(tree=tree, _cell_width=0,
                             _cell_font=SimpleNamespace(measure=lambda part: 9 * len(part)))
    before = set(rtl_shaping._VISUAL_TO_LOGICAL)
    shown = tv.TranscriptViewer._row_for_cell(viewer, text)
    assert i18n.plain(shown).endswith("…") and len(shown) * 9 <= 400
    assert len(set(rtl_shaping._VISUAL_TO_LOGICAL) - before) == 1


def test_what_was_shaped_before_is_remembered_again(linux, monkeypatch) -> None:
    monkeypatch.setattr(rtl_shaping, "_REMEMBERED", 20)
    first = str(rtl_shaping.visual(PERSIAN[0], logical_input=True))
    rtl_shaping.wrapped("\n".join(f"سطر {n}" for n in range(40)), "R", len, 1000)
    assert rtl_shaping.logical(first) != PERSIAN[0]
    assert rtl_shaping.logical(str(rtl_shaping.visual(PERSIAN[0], logical_input=True))) == PERSIAN[0]


@pytest.mark.parametrize("text", TEXTS)
def test_the_rows_fit_and_begin_with_the_beginning(root, text) -> None:
    box, rows = _box(root, text)
    drawn = box.get("1.0", "end-1c").split("\n")
    assert not MARKS & set("".join(drawn))
    if len(text) > 100:
        assert len(drawn) > 1
    font = tkfont.Font(root=root, font=box.cget("font"))
    for line, row in zip(rows._lines, drawn, strict=True):
        assert font.measure(row) <= box.winfo_width() - 28 or not any(line.turned)
    assert [line.start for line in rows._lines] == sorted(line.start for line in rows._lines)
    if rt.begins_rtl(text):
        assert max(rows._lines[0].places) <= max(rows._lines[-1].places)
        assert rows._lines[0].places[-1] == 0  # the first letter at the right end of the first row


@pytest.mark.parametrize("text", TEXTS)
def test_what_is_copied_is_the_text(root, text) -> None:
    copied: list[str] = []
    box, rows = _box(root, text, copied)
    box.select_all()
    box.event_generate("<<Copy>>")
    assert "".join(copied) == text
    chance = random.Random(text)
    for _again in range(40 if rows.active else 0):
        low, high = sorted((chance.randint(0, len(text)), chance.randint(0, len(text))))
        rows.select(*chance.choice([(low, high), (high, low)]))
        assert rt._selected(box, box._parts) == text[low:high]
        drawn = {place for line in rows._lines for place in line.places}
        assert _marked(box, rows) == {place for place in drawn if low <= place < high}  # as it is seen


def test_a_middle_click_elsewhere_pastes_the_text(root) -> None:
    text = "\n".join([" ".join(PERSIAN)] * 40)  # longer than one piece of a Tk selection transfer
    box, rows = _box(root, text)
    box.select_all()
    root.update()
    if root.tk.call("tk", "windowingsystem") != "x11":
        box.selection_own(selection="PRIMARY")
    assert box.selection_get(selection="PRIMARY") == text


@pytest.mark.parametrize("text", TEXTS[:4])
def test_a_click_is_at_the_letter_under_the_pointer(root, text) -> None:
    if root.tk.call("tk", "windowingsystem") != "x11" and not text.isascii():
        pytest.skip("this system puts the rows in order once more")
    box, rows = _box(root, text)
    count = 0
    for line, place, turned, (x, y, width, height) in _characters(box, rows):
        after = min((other for other in line.places if other > place), default=line.end)
        first, second = (after, place) if turned else (place, after)  # the borders at its left and right
        middle = y + height // 2
        assert rows.character_at(x + width // 2, middle) == place
        assert rows.gap_at(x, middle) == first and rows.gap_at(x + width - 1, middle) == second
        count += 1
    assert count > 20


def test_dragging_from_the_first_word_to_the_last_marks_everything(root) -> None:
    text = " ".join(PERSIAN)
    copied: list[str] = []
    box, rows = _box(root, text, copied)
    x, y, width, height = box.bbox(rows.index(0))
    box.event_generate("<Button-1>", x=x + width - 1, y=y + height // 2)
    x, y, width, height = box.bbox(rows.index(len(text) - 1))
    box.event_generate("<B1-Motion>", x=x, y=y + height // 2)
    box.event_generate("<ButtonRelease-1>", x=x, y=y + height // 2)
    box.event_generate("<<Copy>>")
    assert copied == [text]
    word = text.index("گفتگو")
    x, y, width, height = box.bbox(rows.index(word + 1))
    for when in (9000, 9100):
        box.event_generate("<Button-1>", x=x + width // 2, y=y + height // 2, time=when)
    assert rows.selected_text() == "گفتگو"


def test_the_keys_move_in_the_text(root) -> None:
    text = " ".join(PERSIAN)
    box, rows = _box(root, text)
    box.focus_force()
    root.update()
    rows.select(0, 0)
    box.event_generate("<Shift-Left>")
    box.event_generate("<Shift-Left>")
    assert rows.selected_text() == text[:2]
    box.event_generate("<Shift-Right>")
    assert rows.selected_text() == text[:1]
    box.event_generate("<Shift-End>")
    assert rows.selected_text() == text[:rows._lines[0].end].rstrip()
    box.event_generate("<Down>")
    assert rows._line_of(rows.caret) == 1 and rows.selected_text() == ""
    box.event_generate("<Control-Shift-End>")
    root.update()
    assert rows.selected()[1] == len(text)
    box.event_generate("<Control-Home>")
    root.update()
    assert rows.caret == 0


def _wait_for_rows(root: tk.Tk, rows: ShapedRows) -> None:
    """Until the rows are made for the size and the font of now. Tk tells the box of another font
    when it has measured its lines again, on a slow machine later than any fixed wait."""
    root.update()
    root.tk.call("after", 150)
    root.update()
    deadline = time.monotonic() + 10
    while rows._look != rows._now() and time.monotonic() < deadline:
        root.tk.call("after", 20)
        root.update()
    assert rows._look == rows._now()


def test_another_width_or_font_lays_the_same_text_out_again(root) -> None:
    text = "\n".join(PERSIAN * 8)
    box, rows = _box(root, text)
    box.configure(state="disabled")
    before = len(rows._lines)
    rows.select(5, 40)
    top = rows._starts[6]
    box.yview("7.0")
    for size in ("180x300", "300x300", "900x300"):
        root.geometry(size)
        _wait_for_rows(root, rows)
        font = tkfont.Font(root=root, font=box.cget("font"))
        assert all(font.measure(row) <= box.winfo_width() - 28 for row in box.get("1.0", "end-1c").split("\n"))
        assert rows.text == text and rows.selected_text() == text[5:40]
        assert str(box.cget("state")) == "disabled"
    assert len(rows._lines) < before
    named = tkfont.Font(root=root, family="TkDefaultFont", size=9)
    box.configure(font=named)
    _wait_for_rows(root, rows)
    few = len(rows._lines)
    named.configure(size=24)  # the text size of the program
    _wait_for_rows(root, rows)
    assert len(rows._lines) > few and rows.text == text
    assert top >= 0


@pytest.mark.parametrize("tail", ["می‌روم", "السلام عليكم", "你好"])
@pytest.mark.parametrize("pinned", [True, False])
def test_shallow_caption_keeps_the_readers_position_and_selection(root, tail, pinned):
    text = "\n".join([PERSIAN[0]] * 12 + [tail])
    box, rows = _box(root, text)
    # In a shallow pane the last character can be visible while part of its row is hidden.
    edge = sum(box.winfo_pixels(box.cget(k)) for k in ("borderwidth", "highlightthickness", "pady"))
    height = 2 * edge + tkfont.Font(root=root, font=box.cget("font")).metrics("linespace") // 2
    root.geometry(f"420x{height}")
    _wait_for_rows(root, rows)
    rows.select(len(text) - len(tail), len(text))
    box.yview_moveto(1.0 if pinned else 0.3)
    _wait_for_rows(root, rows)
    assert rows._at_end == pinned
    top = rows.top()
    root.geometry(f"310x{height}")
    _wait_for_rows(root, rows)
    assert rows.selected_text() == tail and box.tag_ranges("sel")
    if pinned:
        assert box.yview()[1] == 1.0
    else:
        assert box.yview()[1] < 0.99
        assert rows._line_of(top) == rows._line_of(rows.top())


def test_a_box_at_its_end_stays_there_when_the_rows_change(root) -> None:
    text = "\n".join(PERSIAN * 8)
    box, rows = _box(root, text)
    for at_end in (True, False):
        box.yview_moveto(1.0 if at_end else 0.3)
        _wait_for_rows(root, rows)
        for size in ("900x300", "240x300", "500x300"):
            top = rows._starts[int(box.index("@0,0").split(".")[0]) - 1]
            root.geometry(size)
            _wait_for_rows(root, rows)
            if at_end:
                assert box.yview()[1] == 1.0, size
                root.geometry("700x300")  # a new Live line comes before the rows were made for the new width
                box.update()
                box.add_text("\n" + PERSIAN[0], "\n" + PERSIAN[0], "body", rtl=True)
                _wait_for_rows(root, rows)
                assert box.yview()[1] == 1.0, size
            else:
                assert box.yview()[1] < 0.99 and rows._line_of(top) + 1 == int(box.index("@0,0").split(".")[0]), size


_ASK = """
import sys, tkinter
root = tkinter.Tk()
root.withdraw()
for kind in ("UTF8_STRING", "STRING"):
    text = root.selection_get(selection="PRIMARY", type=kind)
    sys.stdout.buffer.write(text.encode("utf-8") + b"\\0")
"""


@pytest.mark.parametrize("many", [1, 200])
def test_another_program_pastes_the_letters_themselves(root, many) -> None:
    if root.tk.call("tk", "windowingsystem") != "x11":
        pytest.skip("only X11 has a selection that a middle click pastes")
    text = "\n".join(TEXTS[:4] * many)
    box, _rows = _box(root, text)
    box.select_all()
    root.update()
    with subprocess.Popen([sys.executable, "-c", _ASK], stdout=subprocess.PIPE) as other:
        answer: list[bytes] = []
        assert other.stdout is not None
        reader = threading.Thread(target=lambda: answer.append(other.stdout.read()), daemon=True)  # type: ignore[union-attr]
        reader.start()
        deadline = time.monotonic() + HANG_TIMEOUT
        while reader.is_alive() and time.monotonic() < deadline:
            root.update()
            time.sleep(0.005)
        other.kill()
    assert answer and answer[0].split(b"\0")[0].decode("utf-8") == text


def test_a_left_to_right_box_is_left_to_tk(root) -> None:
    box, rows = _box(root, "Plain English words. " * 20)
    assert box.shaped is None and "\n" not in box.get("1.0", "end-1c")
    box.tag_add("sel", "1.0", "1.5")
    assert rt._selected(box, box._parts) == "Plain"


@pytest.mark.parametrize("backwards", [False, True])
def test_first_rtl_append_keeps_tk_selection(root, backwards):
    copied = []
    box, rows = _box(root, "🙂 Chinese 中文\ncall 911 urgently\n", copied)
    box.tag_add("sel", "2.0", "2.4")
    box.mark_set("insert", "2.0" if backwards else "2.4")
    box.add_text(PERSIAN[0], PERSIAN[0], rtl=True)
    box.event_generate("<<Copy>>")
    assert copied == ["call"]
    assert rows.caret == rows.text.index("call") + (0 if backwards else 4)
    assert box.get("sel.first", "sel.last") == "call"
    box.tag_remove("sel", "1.0", "end")
    box.event_generate("<<Copy>>")
    assert copied == ["call"]


@pytest.mark.parametrize("transfer", [False, True])
def test_lost_shaped_selection_stays_cleared(root, transfer):
    copied = []
    box, rows = _box(root, "hello\nمی‌روم\n", copied)
    box.select_all()
    box.event_generate("<<Copy>>")
    assert copied == [rows.text]
    if transfer:
        other = tk.Entry(root)
        other.insert(0, "other")
        other.selection_range(0, "end")
        root.update()
        if root.tk.call("tk", "windowingsystem") != "x11":
            assert rows.selected_text() == rows.text  # only X11 has one selection for all windows
            return
    else:
        box.tag_remove("sel", "1.0", "end")
    assert not box.tag_ranges("sel")
    if not transfer:
        box.event_generate("<<Copy>>")
        assert copied == [rows.text]
    root.geometry("300x300")
    root.update()
    rows._lay_out()
    assert not box.tag_ranges("sel")
    box.event_generate("<<Copy>>")
    assert copied == [rows.text]
    assert rows.anchor == rows.caret



def test_first_rtl_append_ignores_unselected_clock(root):
    box, rows = _box(root, "hello\n")
    box.event_generate("<<SelectAll>>")
    box.add_text("00:02 ", "00:02 ", "clock")
    box.add_text(PERSIAN[0], PERSIAN[0], rtl=True)
    assert rows.selected_text() == "hello\n"


def test_redrawing_keeps_the_selection(root):
    box, rows = _box(root, PERSIAN[0])
    rows.select(0, 3)
    rows.draw()
    assert rows.selected_text() == PERSIAN[0][:3]


def test_first_rtl_append_keeps_the_drag_origin(root):
    box, rows = _box(root, "hello world")
    box.mark_set("insert", "1.6")
    box.add_text(PERSIAN[0], PERSIAN[0], rtl=True)
    assert rows.anchor == rows.caret == 6


def test_a_label_shows_the_beginning_of_a_sentence_on_its_first_row(root) -> None:
    from tkinter import ttk

    text = " ".join(PERSIAN)
    label = ttk.Label(root, wraplength=200)
    shown = for_label(label, text, True)
    label.configure(text=shown)
    rows = shown.split("\n")
    assert len(rows) > 3 and i18n.plain(shown) == text
    assert i18n.plain(rows[0]).startswith("امروز") and i18n.plain(rows[-1]).endswith("می‌کنیم.")
    tall = label.winfo_reqheight()
    label.configure(wraplength=0)
    assert label.winfo_reqheight() == tall  # Tk itself breaks none of the rows


# -- the viewer in an English interface ---------------------------------------


@pytest.fixture
def viewer(root, tmp_path, monkeypatch):
    root.app_config = {}
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, "no player in this test"))
    path = tmp_path / "talk.json"
    path.write_text(json.dumps([{"start": n * 5, "end": n * 5 + 5, "text": text, "speaker": "رضا"}
                                for n, text in enumerate(PERSIAN)]), encoding="utf-8")
    window = tv.TranscriptViewer(root, str(path))
    window.update()
    yield window
    window._dirty = False
    window._on_close()


def test_the_reading_view_plays_and_corrects_the_sentence_under_the_pointer(viewer, monkeypatch) -> None:
    box = viewer._reading_text
    rows = box.shaped
    seeks: list[float] = []
    edited: list[int] = []
    monkeypatch.setattr(viewer, "_seek_to", seeks.append)
    monkeypatch.setattr(viewer, "_correct_line_at", edited.append)
    for n, sentence in enumerate(PERSIAN):
        for word in (sentence.split()[0], sentence.split()[-1]):
            place = rows.text.index(sentence) + sentence.rindex(word) + 1
            x, y, width, height = box.bbox(rows.index(place))
            del seeks[:], edited[:]
            box.event_generate("<Motion>", x=x + width // 2, y=y + height // 2)  # Tk now knows its paragraph
            for when in (1000, 1100):
                box.event_generate("<Button-1>", x=x + width // 2, y=y + height // 2,
                                   time=when + n * 5000 + 2000 * (word == sentence.split()[0]))
            assert seeks[0] == n * 5 and edited == [n]


def test_the_list_the_chosen_line_and_the_caption_are_readable(viewer) -> None:
    viewer._show_cue_list()
    viewer.update()
    viewer.tree.selection_set("1")
    viewer.update()
    for column, text in (("speaker", "رضا"), ("text", PERSIAN[0])):
        shown = viewer.tree.set("0", column)
        assert not MARKS & set(shown) and text.startswith(i18n.plain(shown).rstrip("…"))
        assert not any(0x0620 <= ord(ch) <= 0x064A for ch in shown)  # joined
    assert viewer._line_text.shaped.text == PERSIAN[1]
    viewer._set_active_segment(1)
    viewer.update()
    caption = viewer._words_lbl.cget("text")
    assert not MARKS & set(caption)
    assert i18n.plain(caption).replace("\n", "").replace(" ", "") == PERSIAN[1].replace(" ", "")


def test_the_reading_view_shapes_nothing_the_box_does_not_use(viewer, monkeypatch) -> None:
    """The box makes its rows itself; a whole paragraph shaped before costs time for each of thousands."""
    def unused(*_args):
        raise AssertionError("shaped for nothing")

    viewer._show_cue_list()
    viewer.update()
    monkeypatch.setattr(tv, "_in_reading_order", unused)
    monkeypatch.setattr(tv, "_version_text", unused)
    viewer._reading_enabled.set(True)
    viewer._refresh_reading()
    assert viewer._reading_text.shaped is not None
    assert all(text in viewer._reading_text.shaped.text for text in PERSIAN)
    viewer._insert_reading_text(viewer._line_text, PERSIAN[0], "line", PERSIAN[0])
    box = viewer._reading_text
    comparison = SimpleNamespace(rows=SimpleNamespace(selection=lambda: ["0"]), texts=[box],
                                 blocks=[SimpleNamespace(original=PERSIAN[1], result="")])
    tv.TranscriptComparison._show_block(comparison)
    assert box.shaped.text == PERSIAN[1]


def test_a_correction_stores_the_text_and_never_its_shape(viewer, monkeypatch) -> None:
    monkeypatch.setattr(tv.EditCueDialog, "wait_window", lambda *_a: None)
    dialog = tv.EditCueDialog(viewer, PERSIAN[1])
    viewer.update()
    assert dialog.text.get("1.0", "end-1c") == PERSIAN[1]
    assert dialog.view.winfo_manager() == "pack" and dialog.view.shaped.text == PERSIAN[1]
    assert not MARKS & set(dialog.view.get("1.0", "end"))
    dialog.text.insert("end", " پایان")
    viewer.update()
    assert dialog.view.shaped.text == PERSIAN[1] + " پایان"
    dialog.ok()
    assert dialog.result == PERSIAN[1] + " پایان"
    on_disk = json.loads(open(viewer.json_path, encoding="utf-8").read())
    assert [cue["text"] for cue in on_disk] == PERSIAN == [cue["text"] for cue in viewer.segments]


@pytest.mark.parametrize("speech", ["امروز می‌روم خانه " * 12, "هذا كلام عربي طويل " * 12, "پ" * 150])
def test_clock_and_speech_fit_one_display_line_per_shaped_row(root, speech):
    from app.widgets.read_along import DraftBox

    reader = DraftBox(root)
    reader.pack(fill="both", expand=True)
    root.update()
    clock = "00:00:02  "
    reader.sync(SimpleNamespace(draft_cues=[(2, 8, speech)]))
    # Windows, where these rows are never used, breaks a long row of joined letters some 30 pixels
    # before the edge although Tk measures and draws it as shorter. Only narrow boxes are exact there.
    widths = (420, 275) if sys.platform == "win32" else (420, 275, 525)
    for width in widths:
        root.geometry(f"{width}x300")
        root.update()
        deadline = time.monotonic() + 5
        while reader.reflowing and time.monotonic() < deadline:
            time.sleep(.01)
            root.update()
        box = reader.text
        assert not reader.reflowing
        assert box.shaped.text == clock + speech + "\n"
        for i, row in enumerate(box.get("1.0", "end-1c").splitlines(), 1):
            # A second wrap by Tk would move the opening words below later words.
            assert box.index(f"{i}.end - 1 chars display linestart") == f"{i}.0", row
        box.shaped.select(len(clock), len(clock) + 9)
        assert box.shaped.selected_text() == speech[:9]


def test_cached_speech_reflows_only_the_row_with_a_clock(root):
    speech = "گفتگو با دوستان " * 14
    box, rows = _box(root, speech)
    first = box.get("1.0", "1.end")
    box.add_text("\n00:00:02  ", "\n00:00:02  ", "clock")
    start = box.index("end-1c")
    box.add_text(speech, speech, "body", rtl=True)
    root.update()
    assert len(box.get(start, start + " lineend")) < len(first)
    assert box.get("1.0", "1.end") == first
    assert rows.text == speech + "\n00:00:02  " + speech
