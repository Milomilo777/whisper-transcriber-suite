"""Tests for split/join round-trips with outer edge-space markers."""
from __future__ import annotations

import string
import unicodedata

import pytest

from core.segment_ops import (
    merge_with_next,
    reading_paragraphs,
    split_at,
    split_viewer_cue,
)

pytest.importorskip("hypothesis")
from hypothesis import given, settings, strategies as st  # noqa: E402

_REPRO_CASES = [
    (text, cut, marks)
    for text, cut in (
        ("helloworld", 5),
        ("12345", 2),
        ("日本語です", 2),
        ("สวัสดีครับ", 6),
    )
    for marks in (
        {"space_before": True},
        {"space_after": True},
    )
]


@pytest.mark.parametrize("text,cut,marks", _REPRO_CASES)
def test_split_viewer_cue_then_merge_round_trip(
    text: str,
    cut: int,
    marks: dict[str, bool],
) -> None:
    cue = {"start": 0.0, "end": 2.0, "text": text, **marks}
    merged = merge_with_next(split_viewer_cue(cue, cut, None), 0)
    assert merged[0]["text"] == text


@pytest.mark.parametrize(
    "marks",
    [
        {},
        {"space_before": True},
        {"space_after": True},
        {"space_before": True, "space_after": True},
    ],
)
def test_outer_edge_markers_survive_split_and_merge(marks: dict[str, bool]) -> None:
    cue = {"start": 0.0, "end": 2.0, "text": "日本語です", **marks}

    viewer_halves = split_viewer_cue(cue, 2, None)
    assert "space_after" not in viewer_halves[0]
    assert "space_before" not in viewer_halves[1]
    viewer_merged = merge_with_next(viewer_halves, 0)[0]
    assert viewer_merged["text"] == "日本語です"
    assert viewer_merged.get("space_before") == marks.get("space_before")
    assert viewer_merged.get("space_after") == marks.get("space_after")
    assert ("space_before" in viewer_merged) == ("space_before" in marks)
    assert ("space_after" in viewer_merged) == ("space_after" in marks)

    list_halves = split_at([cue], 0, 2)
    assert "space_after" not in list_halves[0]
    assert "space_before" not in list_halves[1]
    list_merged = merge_with_next(list_halves, 0)[0]
    assert list_merged["text"] == "日本語です"
    assert list_merged.get("space_before") == marks.get("space_before")
    assert list_merged.get("space_after") == marks.get("space_after")
    assert ("space_before" in list_merged) == ("space_before" in marks)
    assert ("space_after" in list_merged) == ("space_after" in marks)


@pytest.mark.parametrize("text,cut,marks", _REPRO_CASES)
def test_reading_paragraphs_rejoins_split_marked_cue(
    text: str,
    cut: int,
    marks: dict[str, bool],
) -> None:
    cue = {"start": 0.0, "end": 2.0, "text": text, **marks}
    halves = split_viewer_cue(cue, cut, None)
    paragraphs = reading_paragraphs(halves)
    assert len(paragraphs) == 1
    assert paragraphs[0].text == text


@pytest.mark.parametrize(
    "left_text,right_text,boundary,expected",
    [
        ("hello", "world", {"split_boundary": {"edge": "ow", "separator": ""}}, "helloworld"),
        ("12", "345", {"split_boundary": {"edge": "23", "separator": ""}}, "12345"),
        ("สวัสดี", "ครับ", {"split_boundary": {"edge": "ีค", "separator": ""}}, "สวัสดีครับ"),
        ("안녕", "하세요", {"hangul_continuation": "녕하"}, "안녕하세요"),
    ],
)
def test_matching_recorded_boundary_beats_legacy_inner_space_markers(
    left_text: str,
    right_text: str,
    boundary: dict[str, object],
    expected: str,
) -> None:
    halves = [
        {"start": 0.0, "end": 1.0, "text": left_text, "space_after": True},
        {"start": 1.0, "end": 2.0, "text": right_text, "space_before": True, **boundary},
    ]
    assert merge_with_next(halves, 0)[0]["text"] == expected
    paragraphs = reading_paragraphs(halves)
    assert len(paragraphs) == 1
    assert paragraphs[0].text == expected


def test_space_markers_keep_meaning_without_matching_boundary() -> None:
    distinct_cues = [
        {"start": 0.0, "end": 1.0, "text": "日本", "space_after": True},
        {"start": 1.0, "end": 2.0, "text": "語です"},
    ]
    assert merge_with_next(distinct_cues, 0)[0]["text"] == "日本 語です"
    assert reading_paragraphs(distinct_cues)[0].text == "日本 語です"

    stale_boundary_cues = [
        {"start": 0.0, "end": 1.0, "text": "日本"},
        {
            "start": 1.0,
            "end": 2.0,
            "text": "語です",
            "space_before": True,
            "split_boundary": {"edge": "xy", "separator": ""},
        },
    ]
    assert merge_with_next(stale_boundary_cues, 0)[0]["text"] == "日本 語です"
    assert reading_paragraphs(stale_boundary_cues)[0].text == "日本 語です"


_THAI_CHARS = [
    chr(cp) for cp in range(0x0E01, 0x0E5B)
    if unicodedata.category(chr(cp)) in ("Lo", "Nd")
]
_CHAR_STRATEGY = st.one_of(
    st.sampled_from(string.ascii_letters),
    st.sampled_from(string.digits),
    st.integers(0x4E00, 0x9FA5).map(chr),
    st.integers(0x3041, 0x3094).map(chr),
    st.integers(0x30A1, 0x30FA).map(chr),
    st.integers(0xAC00, 0xD7A3).map(chr),
    st.sampled_from(_THAI_CHARS),
)
_MARKER_STRATEGY = st.sampled_from([
    {},
    {"space_before": True},
    {"space_after": True},
    {"space_before": True, "space_after": True},
])


@st.composite
def _text_and_cut(draw: st.DrawFn) -> tuple[str, int]:
    text = draw(st.lists(_CHAR_STRATEGY, min_size=2, max_size=12).map("".join))
    cut = draw(st.integers(min_value=1, max_value=len(text) - 1))
    return text, cut


@settings(derandomize=True, deadline=None, database=None)
@given(pair=_text_and_cut(), marks=_MARKER_STRATEGY)
def test_property_split_viewer_cue_merge_round_trip(
    pair: tuple[str, int],
    marks: dict[str, bool],
) -> None:
    text, cut = pair
    cue = {"start": 0.0, "end": 2.0, "text": text, **marks}
    merged = merge_with_next(split_viewer_cue(cue, cut, None), 0)[0]
    assert merged["text"] == text
    assert merged.get("space_before") == marks.get("space_before")
    assert merged.get("space_after") == marks.get("space_after")
    assert ("space_before" in merged) == ("space_before" in marks)
    assert ("space_after" in merged) == ("space_after" in marks)


@settings(derandomize=True, deadline=None, database=None)
@given(pair=_text_and_cut(), marks=_MARKER_STRATEGY)
def test_property_split_at_merge_round_trip(
    pair: tuple[str, int],
    marks: dict[str, bool],
) -> None:
    text, cut = pair
    cue = {"start": 0.0, "end": 2.0, "text": text, **marks}
    merged = merge_with_next(split_at([cue], 0, cut), 0)[0]
    assert merged["text"] == text
    assert merged.get("space_before") == marks.get("space_before")
    assert merged.get("space_after") == marks.get("space_after")
    assert ("space_before" in merged) == ("space_before" in marks)
    assert ("space_after" in merged) == ("space_after" in marks)
