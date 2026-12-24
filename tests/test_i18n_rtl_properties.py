"""Property tests (Hypothesis) of app.i18n.embed_rtl and plain(): see tests/test_i18n_rtl.py."""
from __future__ import annotations

import dataclasses
import unicodedata

import pytest

from app import i18n

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import example, given  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

LRE = chr(0x202A)  # around a size ("3.5 GB") only
RLE = chr(0x202B)
PDF = chr(0x202C)
ISOLATES = {chr(c) for c in range(0x2066, 0x206A)}
RLM, LRM = chr(0x200F), chr(0x200E)
NBSP = chr(0xA0)

PIECES = list("ab Z09.:()،؟«»-\n\r\t ") + ["ذ", "خیره", "ש", "۳", chr(0x200C), RLM, LRM, "3.5 GB", " Latin words ",
                                "https://", "http://a.b/c(d)?e=1", "?token=X"]
TEXTS = st.lists(st.sampled_from(PIECES), max_size=30).map("".join)


def _depth_ok(line: str) -> bool:
    depth = 0
    for ch in line:
        if ch in (LRE, RLE):
            depth += 1
        elif ch == PDF:
            depth -= 1
            if depth < 0:
                return False
        elif unicodedata.bidirectional(ch) in ("R", "AL") and depth == 0:
            return False
    return depth == 0


@given(TEXTS)
def test_property_round_trip_idempotence_and_coverage(text: str) -> None:
    out = i18n.embed_rtl(text)
    assert i18n.plain(out) == text  # nothing lost, nothing reordered
    assert i18n.embed_rtl(out) == out  # idempotent
    assert out.count("\n") == text.count("\n")
    assert not (ISOLATES & set(out))
    for line in out.split("\n"):
        assert _depth_ok(line), repr(line)  # every right-to-left letter inside a pair
        if not any(unicodedata.bidirectional(c) in ("R", "AL") for c in line):
            assert RLE not in line and PDF not in line
    assert out.strip() == i18n.embed_rtl(text.strip())


@given(TEXTS, TEXTS, TEXTS)
@example("", "a", " Latin words  Latin words " + RLM)
def test_property_filled_placeholders_keep_every_letter_inside_a_pair(a: str, b: str, c: str) -> None:
    line = (i18n.embed_rtl(a) + b + i18n.embed_rtl(c)).replace("\n", " ").replace("\r", " ")
    out = i18n.embed_rtl(line)
    assert _depth_ok(out), repr(out)
    assert i18n.plain(out) == i18n.plain(line)
    assert i18n.embed_rtl(out) == out


ROUND_TRIP = st.lists(st.sampled_from([
    " ", " ", NBSP, "\n", ".", "-", "12", "3.5 GB", "۱۲۳", "٤٥", "سلام دنیا", "می\u200cشود", "كتاب", "שלום", "Anna Maria",
    "Google Cloud Speech to Text", "🙂", "👩\u200d👧", RLE + "x" + PDF, PDF, LRM,
]), max_size=25).map("".join)


@pytest.mark.parametrize("shaped", [False, True])
@given(text=ROUND_TRIP, cuts=st.lists(st.integers(0, 400), max_size=4))
def test_property_parts_of_a_shown_text_are_parts_of_the_text(shaped: bool, text: str, cuts: list[int]) -> None:
    with pytest.MonkeyPatch.context() as patch:
        if shaped:  # Linux with a Persian interface
            pytest.importorskip("arabic_reshaper")
            pytest.importorskip("bidi")
            patch.setattr(i18n, "_STATE", dataclasses.replace(i18n._STATE, shaped=True))
        shown = i18n.embed_rtl(i18n.display(text, logical=True))
        ends = [0, len(shown)] if shaped else sorted({0, len(shown), *(min(c, len(shown)) for c in cuts)})
        parts = [i18n.logical_part(shown, text, a, b) for a, b in zip(ends, ends[1:])]
        assert "".join(parts) == text
        if shaped:
            return
        for a, b, part in zip(ends, ends[1:], parts):  # nothing but what is selected
            assert _bare(shown[a:b]) == _bare(part)


def _bare(text: str) -> str:
    # The invisible divider after a Latin word is drawn, but is no letter of the text (which has none here).
    return "".join(ch for ch in text.replace(NBSP, " ") if ch not in (LRE, RLE, PDF, chr(0x200F)))
