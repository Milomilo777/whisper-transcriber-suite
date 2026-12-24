"""Property tests of the rows app.rtl_shaping breaks a right-to-left text into: what is drawn, mapped
back, is the text itself. No Tk."""
from __future__ import annotations

import unicodedata

import pytest

pytest.importorskip("arabic_reshaper")
pytest.importorskip("bidi")
hypothesis = pytest.importorskip("hypothesis")

from hypothesis import example, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from app import rtl_shaping  # noqa: E402

ZWNJ, ZWJ, LRM, RLM = (chr(c) for c in (0x200C, 0x200D, 0x200E, 0x200F))
INVISIBLE = {ZWNJ, ZWJ, LRM, RLM, *map(chr, (*range(0x202A, 0x202F), *range(0x2066, 0x206A)))}
TEXTS = st.lists(st.sampled_from([
    " ", " ", "  ", "\t", ".", "،", "؟", ":", "-", "(", ")", "[", "]", "«", "»", "/", "12", "3.5 GB", "۱۲۳", "٤٥",
    "سلام دنیا", "می" + ZWNJ + "شود", "كتاب", "الله", "لا", "لأ", "لَا", "مُحَمَّد", "الإسلام", "پژوهشگاه", "ﻻ", "ﷲ", "ـ",
    "שלום", "עִבְרִית", "Anna Maria", "report.txt", "https://example.org/a(b)?x=1&y=2", "?token=X", "🙂", ZWJ, LRM, RLM,
    "é", "日本語", "a" * 40, "ب" * 40, chr(0x2067), chr(0x202B), chr(0x202C),
]), max_size=30).map("".join)
SPOKEN = st.text(alphabet="سلامدنیپژگكةىءأإآًٌَُّ" + ZWNJ + "שלוםabc 12۳٤().,:/", max_size=60)


def width(text: str) -> int:
    return sum(0 if unicodedata.combining(ch) else 5 if ch in " .:()" else 10 for ch in text)


@settings(max_examples=400, deadline=None)
@given(st.one_of(TEXTS, SPOKEN), st.sampled_from("RL"), st.sampled_from([0, 1, 30, 95, 400]))
@example("سلام (دنیا) لا 12", "R", 60)
@example("ل" + ZWJ + "ا لَّا", "R", 60)
def test_property_the_rows_together_are_the_text(text: str, base: str, room: int) -> None:
    rows = rtl_shaping.rows(text, base, width if room else None, room)
    # Every character is in one row, in reading order from top to bottom: no loss, no reorder.
    assert "".join(text[row.start:row.end] for row in rows) == text
    for row in rows:
        assert len(row.shown) == len(row.places) == len(row.turned)
        assert len(set(row.places)) == len(row.places)
        assert all(row.start <= place < row.end for place in row.places)
        drawn = set(row.places)
        # In the order of the text, what is drawn has all that can be seen.
        for i in range(row.start, row.end):
            ch = text[i]
            if i in drawn or ch in INVISIBLE or ch in " \t" and not text[i:row.end].strip(" \t" + "".join(INVISIBLE)):
                continue
            assert ch in "اأإآله", (ch, row)  # a letter of a ligature
        if room > 1 and any(unicodedata.bidirectional(ch) in ("R", "AL") for ch in text):
            assert width(row.shown) <= max(room, 10)


@settings(max_examples=400, deadline=None)
@given(st.one_of(TEXTS, SPOKEN), st.sampled_from("RL"))
def test_property_a_drawn_character_is_the_one_it_stands_for(text: str, base: str) -> None:
    (row,) = rtl_shaping.rows(text, base)
    for ch, place, turned in zip(row.shown, row.places, row.turned):
        source = text[place]
        same = {source, unicodedata.normalize("NFKC", source), " " if source == "\t" else source}
        if turned and unicodedata.mirrored(source):
            continue  # its mirror image
        assert ch in same or unicodedata.normalize("NFKC", ch)[0] in same, (ch, source)


@settings(max_examples=300, deadline=None)
@given(st.one_of(TEXTS, SPOKEN), st.sampled_from("RL"))
def test_property_one_row_is_what_a_label_shows(text: str, base: str) -> None:
    text = text.replace("\t", " ")
    (row,) = rtl_shaping.rows(text, base)
    assert row.shown == str(rtl_shaping.visual(text, base, logical_input=True))


@settings(max_examples=200, deadline=None)
@given(st.one_of(TEXTS, SPOKEN), st.sampled_from([30, 95, 400]))
def test_property_a_wrapped_label_knows_its_text(text: str, room: int) -> None:
    shown = rtl_shaping.wrapped(text, "R", width, room)
    assert (shown.logical if isinstance(shown, rtl_shaping.Shaped) else shown) == text


def test_the_beginning_of_a_sentence_is_on_the_first_row() -> None:
    text = "یک دو سه چهار پنج شش هفت"
    rows = rtl_shaping.rows(text, "R", width, 100)
    assert [text[row.start:row.end].strip() for row in rows] == ["یک دو سه", "چهار پنج شش", "هفت"]
    assert rows[0].places[-1] == 0  # and the first letter is at its right end


@pytest.mark.parametrize("text,base,room,expected", [
    # The bracket and the comma belong to the English words on both sides of the break.
    ("نشانی example(one)", "R", 80, ["ﯽﻧﺎﺸﻧ", "example(", "one)"]),
    ("گفت Hello, world شد", "R", 100, ["Hello, ﺖﻔﮔ", "ﺪﺷ world"]),
    ("He said (سلام، دنیا) now", "L", 130, ["He said (،ﻡﻼﺳ", "ﺎﯿﻧﺩ) now"]),
])
def test_a_sign_at_a_break_stays_with_its_phrase(text, base, room, expected) -> None:
    assert [row.shown for row in rtl_shaping.rows(text, base, lambda part: 10 * len(part), room)] == expected
