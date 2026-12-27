"""Property-based tests for pure text operations and subtitle round-trips.

Covers:
- ``core.segment_ops``: ``split_at``, ``merge_with_next``, ``split_viewer_cue``,
  and ``join_viewer_cues``
- ``core.subtitle_qc``: ``suggest_line_break``
- ``core.writers.base``: ``normalize_text``
- ``core.writers.srt`` and ``core.writers.vtt`` round-tripped through
  ``core.convert._parse_cue_format`` (plus structural SRT block verification)
"""
from __future__ import annotations

import copy
import re
import unicodedata

import pytest

pytest.importorskip("hypothesis")
from hypothesis import assume, example, given, settings, strategies as st

from core import convert
from core.segment_ops import (
    join_viewer_cues,
    merge_with_next,
    split_at,
    split_viewer_cue,
)
from core.subtitle_qc import suggest_line_break, visible_length
from core.writers import srt, vtt
from core.writers.base import (
    _CONTROL_STRIP,
    escape_cue_separator,
    normalize_subtitle_text,
    normalize_text,
)


_FAST_SETTINGS = settings(
    max_examples=150,
    derandomize=True,
    deadline=None,
    database=None,
)
_STRING_SETTINGS = settings(
    max_examples=200,
    derandomize=True,
    deadline=None,
    database=None,
)

# --- Shared strategies ------------------------------------------------------

_LATIN_WORDS = st.text(
    alphabet=st.characters(
        categories=("Lu", "Ll", "Nd"),
        max_codepoint=0x024F,
    ),
    min_size=1,
    max_size=12,
)

_LATIN_MULTI_CHAR_WORDS = st.text(
    alphabet=st.characters(
        categories=("Lu", "Ll", "Nd"),
        max_codepoint=0x024F,
    ),
    min_size=2,
    max_size=12,
)

_LONG_WORDS = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz",
    min_size=45,
    max_size=95,
)

_RTL_WORDS = st.sampled_from([
    "می\u200cروم",
    "سلام",
    "بِسْمِ",
    "اللَّهِ",
    "مرحبا",
    "بكم",
    "کتاب\u200cها",
    "שלום",
    "עולם",
    "پارسى",
])

_EMOJI_WORDS = st.sampled_from([
    "😃",
    "👍🏽",
    "👨\u200d👩\u200d👧\u200d👦",
    "🎉✨",
    "hello😃world",
])

_COMBINING_WORDS = st.sampled_from([
    "e\u0301",
    "cafe\u0301",
    "na\u00efve",
    "a\u0308\u0301",
    "o\u0302\u0323",
    "بِسْمِ",
])

_CJK_CHARS = st.sampled_from(
    list("你好世界こんにちはカタカナ한글漢字日本語한국어")
)

_CJK_WORDS = st.text(alphabet=_CJK_CHARS, min_size=1, max_size=10)

_SPACED_WORD = st.one_of(
    _LATIN_WORDS,
    _RTL_WORDS,
    _EMOJI_WORDS,
    _COMBINING_WORDS,
    _LONG_WORDS,
)

_ANY_WORD = st.one_of(
    _SPACED_WORD,
    _CJK_WORDS,
)

_WHITESPACE_RUN = st.sampled_from([
    " ",
    "  ",
    "   ",
    "\t",
    "\r\n",
    "\n",
    " \r\n ",
    "\u00a0",
])

_LONE_SURROGATES = st.sampled_from([
    "\ud800",
    "\ud83d",
    "\udbff",
    "\udc00",
    "\udfff",
])

_C0_CONTROLS = st.sampled_from([
    "\x00",
    "\x07",
    "\x08",
    "\x0e",
    "\x1b",
    "\x7f",
])

_CUE_SYNTAX_TOKENS = st.sampled_from([
    "-->",
    "a --> b",
    "00:00:01,000 --> 00:00:02,000",
    "00:00:01.000 --> 00:00:02.000",
    "WEBVTT",
    "NOTE comment",
    "123",
    "&amp;",
    "&lt;tag&gt;",
    "a < b & c > d",
    "<i>italic</i>",
    "<b>bold</b>",
    "<br>",
    "<c>span</c>",
    "<00:00:01.500>",
    "\u200f",
    "\u200b",
])


@st.composite
def _rich_text(
    draw: st.DrawFn,
    *,
    allow_surrogates: bool = False,
    allow_controls: bool = False,
    allow_syntax_tokens: bool = False,
    min_tokens: int = 0,
    max_tokens: int = 8,
) -> str:
    """Build realistic multilingual text with edge-case whitespace and tokens."""
    token_choices: list[st.SearchStrategy[str]] = [
        _ANY_WORD,
        _WHITESPACE_RUN,
        st.just(""),
    ]
    if allow_surrogates:
        token_choices.append(_LONE_SURROGATES)
    if allow_controls:
        token_choices.append(_C0_CONTROLS)
    if allow_syntax_tokens:
        token_choices.append(_CUE_SYNTAX_TOKENS)
    tokens = draw(
        st.lists(
            st.one_of(*token_choices),
            min_size=min_tokens,
            max_size=max_tokens,
        )
    )
    return "".join(tokens)


@st.composite
def _monotonic_words(
    draw: st.DrawFn,
    *,
    min_words: int = 2,
    max_words: int = 7,
    word_strategy: st.SearchStrategy[str] = _ANY_WORD,
) -> tuple[float, float, str, list[dict]]:
    """Build a segment's (start, end, text, words) with monotonic word clocks."""
    labels = draw(
        st.lists(word_strategy, min_size=min_words, max_size=max_words)
    )
    start_ms = draw(st.integers(min_value=0, max_value=36_000_000))
    cur_ms = start_ms + draw(st.integers(min_value=0, max_value=500))
    words: list[dict] = []
    for label in labels:
        dur_ms = draw(st.integers(min_value=10, max_value=2000))
        w_start = cur_ms / 1000.0
        w_end = (cur_ms + dur_ms) / 1000.0
        words.append({"start": w_start, "end": w_end, "word": label})
        gap_ms = draw(st.integers(min_value=0, max_value=500))
        cur_ms = cur_ms + dur_ms + gap_ms
    end_ms = cur_ms + draw(st.integers(min_value=10, max_value=500))
    return start_ms / 1000.0, end_ms / 1000.0, " ".join(labels), words


# --- 1. core/segment_ops.py -------------------------------------------------


def _valid_split_at_offsets(text: str) -> list[int]:
    return [
        i
        for i in range(1, len(text))
        if unicodedata.combining(text[i]) == 0
        and text[:i].strip()
        and text[i:].strip()
    ]


def _valid_viewer_split_offsets(text: str) -> list[int]:
    return [
        i
        for i in range(1, len(text))
        if not unicodedata.category(text[i]).startswith("M")
        and text[i] not in "\u200c\u200d"
        and text[i - 1] not in "\u200c\u200d"
        and text[:i].strip()
        and text[i:].strip()
    ]


@_FAST_SETTINGS
@given(
    text=_rich_text(min_tokens=2, max_tokens=10),
    start_ms=st.integers(min_value=0, max_value=36_000_000),
    dur_ms=st.integers(min_value=0, max_value=60_000),
    pick=st.integers(min_value=0, max_value=1000),
)
def test_split_at_and_merge_round_trip_text_and_times(
    text: str, start_ms: int, dur_ms: int, pick: int
) -> None:
    offsets = _valid_split_at_offsets(text)
    assume(offsets)
    offset = offsets[pick % len(offsets)]

    start = start_ms / 1000.0
    end = (start_ms + dur_ms) / 1000.0
    segments = [{"start": start, "end": end, "text": text}]
    original = copy.deepcopy(segments)

    split_res = split_at(segments, 0, offset)
    assert segments == original
    assert len(split_res) == 2

    left, right = split_res
    assert left["start"] == start
    assert right["end"] == end
    assert left["start"] <= left["end"]
    assert right["start"] <= right["end"]
    assert left["start"] <= right["start"]

    # No non-whitespace character is lost, reordered, or duplicated.
    assert "".join(left["text"].split()) + "".join(right["text"].split()) == "".join(
        text.split()
    )

    merged_res = merge_with_next(split_res, 0)
    assert len(merged_res) == 1
    merged = merged_res[0]
    assert merged["start"] == start
    assert merged["end"] == end
    assert "".join(merged["text"].split()) == "".join(text.split())


@_FAST_SETTINGS
@given(
    data=_monotonic_words(min_words=2, max_words=7, word_strategy=_SPACED_WORD),
    pick=st.integers(min_value=0, max_value=100),
)
def test_split_at_preserves_words_and_timings_on_word_boundary(
    data: tuple[float, float, str, list[dict]], pick: int
) -> None:
    start, end, text, words = data
    # Split on the space after word k-1 (1 <= k < len(words)).
    k = 1 + (pick % (len(words) - 1))
    offset = len(" ".join(w["word"] for w in words[:k]))
    assume(unicodedata.combining(text[offset]) == 0)

    segments = [{"start": start, "end": end, "text": text, "words": words}]
    original = copy.deepcopy(segments)

    split_res = split_at(segments, 0, offset)
    assert segments == original
    left, right = split_res

    assert left["start"] == start
    assert left["end"] == words[k - 1]["end"]
    assert right["start"] == words[k]["start"]
    assert right["end"] == end
    assert left["start"] <= left["end"] <= right["start"] <= right["end"]
    assert left["words"] == words[:k]
    assert right["words"] == words[k:]

    merged = merge_with_next(split_res, 0)[0]
    assert merged["start"] == start
    assert merged["end"] == end
    assert merged["text"].split() == text.split()
    assert merged["words"] == words


@_FAST_SETTINGS
@given(
    data=_monotonic_words(
        min_words=2, max_words=6, word_strategy=_LATIN_MULTI_CHAR_WORDS
    ),
    pick=st.integers(min_value=0, max_value=100),
)
def test_split_at_preserves_all_words_on_mid_word_fallback(
    data: tuple[float, float, str, list[dict]], pick: int
) -> None:
    start, end, text, words = data
    # Find offsets strictly inside a word (not at a space).
    inside_offsets: list[int] = []
    pos = 0
    for w in words:
        w_len = len(w["word"])
        for inner in range(1, w_len):
            idx = pos + inner
            if unicodedata.combining(text[idx]) == 0:
                inside_offsets.append(idx)
        pos += w_len + 1
    assume(inside_offsets)
    offset = inside_offsets[pick % len(inside_offsets)]

    segments = [{"start": start, "end": end, "text": text, "words": words}]
    split_res = split_at(segments, 0, offset)
    left, right = split_res

    assert left["start"] <= left["end"] == right["start"] <= right["end"]
    assert left["words"] + right["words"] == words


@_FAST_SETTINGS
@given(
    items=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=5000),
            st.integers(min_value=0, max_value=5000),
            _rich_text(min_tokens=0, max_tokens=5),
            st.booleans(),
        ),
        min_size=2,
        max_size=6,
    ),
    merge_idx_pick=st.integers(min_value=0, max_value=100),
)
def test_merge_with_next_preserves_order_text_and_words(
    items: list[tuple[int, int, str, bool]], merge_idx_pick: int
) -> None:
    # Construct time-ordered segments with compatible speakers and optional words.
    segments: list[dict] = []
    cur_ms = 0
    all_words: list[dict] = []
    for gap_ms, dur_ms, text, include_words in items:
        cur_ms += gap_ms
        start = cur_ms / 1000.0
        end = (cur_ms + dur_ms) / 1000.0
        seg: dict = {"start": start, "end": end, "text": text, "speaker": "Speaker 1"}
        if include_words:
            tokens = text.split()
            w_list = [
                {"start": start, "end": end, "word": tok} for tok in tokens
            ]
            seg["words"] = w_list
            all_words.extend(w_list)
        segments.append(seg)

    original = copy.deepcopy(segments)
    idx = merge_idx_pick % (len(segments) - 1)
    once = merge_with_next(segments, idx)
    assert segments == original
    assert len(once) == len(segments) - 1
    for seg in once:
        assert seg["start"] <= seg["end"]
    for a, b in zip(once, once[1:]):
        assert a["start"] <= b["start"]

    # Repeatedly merge all segments left-to-right.
    acc = segments
    while len(acc) > 1:
        acc = merge_with_next(acc, 0)
    merged = acc[0]
    assert merged["start"] == min(s["start"] for s in segments)
    assert merged["end"] == max(s["end"] for s in segments)
    assert "".join(merged["text"].split()) == "".join(
        "".join(s["text"].split()) for s in segments
    )
    if any("words" in s for s in segments):
        assert merged["words"] == all_words


@_FAST_SETTINGS
@given(
    data=_monotonic_words(min_words=2, max_words=6, word_strategy=_SPACED_WORD),
    pick=st.integers(min_value=0, max_value=100),
    with_words=st.booleans(),
)
def test_split_and_join_viewer_cue_round_trip(
    data: tuple[float, float, str, list[dict]], pick: int, with_words: bool
) -> None:
    start, end, text, words = data
    # Ensure boundary is between words and valid for viewer splitting.
    valid_word_breaks: list[tuple[int, int]] = []
    for k in range(1, len(words)):
        offset = len(" ".join(w["word"] for w in words[:k]))
        if offset in _valid_viewer_split_offsets(text):
            valid_word_breaks.append((k, offset))
    assume(valid_word_breaks)
    k, offset = valid_word_breaks[pick % len(valid_word_breaks)]

    cue: dict = {"start": start, "end": end, "text": text, "speaker": "Speaker 1"}
    if with_words:
        cue["words"] = words
    original = copy.deepcopy(cue)

    left, right = split_viewer_cue(cue, offset)
    assert cue == original
    assert left["start"] == start
    assert right["end"] == end
    assert left["start"] < left["end"] <= right["start"] < right["end"]
    assert left["text"].split() + right["text"].split() == text.split()

    if with_words:
        assert left["words"] == words[:k]
        assert right["words"] == words[k:]
        timed_end = words[k - 1]["end"]
        timed_start = words[k]["start"]
        if start < timed_end <= timed_start < end:
            assert left["end"] == timed_end
            assert right["start"] == timed_start

    joined = join_viewer_cues(left, right)
    assert joined["start"] == start
    assert joined["end"] == end
    assert joined["text"].split() == text.split()
    if with_words:
        assert joined["words"] == words


# --- 2. core/subtitle_qc.py suggest_line_break ------------------------------


@_STRING_SETTINGS
@given(
    words=st.lists(_SPACED_WORD, min_size=1, max_size=10),
    seps=st.lists(st.sampled_from([" ", "  ", "   "]), min_size=10, max_size=10),
    max_line_chars=st.integers(min_value=1, max_value=50),
    max_lines=st.integers(min_value=1, max_value=4),
)
def test_suggest_line_break_spaced_scripts_invariants(
    words: list[str], seps: list[str], max_line_chars: int, max_lines: int
) -> None:
    parts = [words[0]]
    for idx, w in enumerate(words[1:]):
        parts.append(seps[idx % len(seps)])
        parts.append(w)
    text = "".join(parts)

    res = suggest_line_break(text, max_line_chars, max_lines)
    if max_lines < 2 or visible_length(text) <= max_line_chars:
        assert res is None
        return

    if res is not None:
        assert len(res) == 2
        assert visible_length(res[0]) <= max_line_chars
        assert visible_length(res[1]) <= max_line_chars
        # Joining with a space recovers the original text after whitespace normalisation.
        assert " ".join(" ".join(res).split()) == " ".join(text.split())
        # No word is split across the line break.
        assert res[0].split() + res[1].split() == text.split()


@_STRING_SETTINGS
@given(
    words=st.lists(_SPACED_WORD, min_size=1, max_size=10),
    max_line_chars=st.integers(min_value=1, max_value=45),
)
def test_suggest_line_break_completeness_for_spaced_words(
    words: list[str], max_line_chars: int
) -> None:
    text = " ".join(words)
    res = suggest_line_break(text, max_line_chars, max_lines=2)

    if visible_length(text) <= max_line_chars:
        assert res is None
        return

    possible = any(
        visible_length(" ".join(words[:k])) <= max_line_chars
        and visible_length(" ".join(words[k:])) <= max_line_chars
        for k in range(1, len(words))
    )
    if possible:
        assert res is not None
        assert len(res) == 2
        assert visible_length(res[0]) <= max_line_chars
        assert visible_length(res[1]) <= max_line_chars
        assert " ".join(res) == text
        assert res[0].split() + res[1].split() == words
    else:
        assert res is None


@_STRING_SETTINGS
@given(
    base_chars=st.lists(_CJK_CHARS, min_size=0, max_size=60),
    with_marks=st.lists(st.sampled_from(["", "\u0301"]), min_size=60, max_size=60),
    max_line_chars=st.integers(min_value=1, max_value=25),
)
def test_suggest_line_break_cjk_without_spaces(
    base_chars: list[str], with_marks: list[str], max_line_chars: int
) -> None:
    text = "".join(ch + with_marks[i] for i, ch in enumerate(base_chars))
    vis_len = visible_length(text)
    res = suggest_line_break(text, max_line_chars, max_lines=2)

    if vis_len <= max_line_chars or vis_len > 2 * max_line_chars:
        assert res is None
        return

    assert res is not None
    assert len(res) == 2
    assert visible_length(res[0]) <= max_line_chars
    assert visible_length(res[1]) <= max_line_chars
    # CJK without spaces rejoins directly without inserting a space or losing marks.
    assert "".join(res) == text
    assert unicodedata.combining(res[1][0]) == 0


@_STRING_SETTINGS
@given(
    text=_rich_text(min_tokens=0, max_tokens=12),
    max_line_chars=st.integers(min_value=0, max_value=50),
    max_lines=st.integers(min_value=0, max_value=3),
)
def test_suggest_line_break_arbitrary_text_never_loses_chars(
    text: str, max_line_chars: int, max_lines: int
) -> None:
    res = suggest_line_break(text, max_line_chars, max_lines)
    if max_lines < 2 or visible_length(text) <= max_line_chars:
        assert res is None
        return
    if res is not None:
        assert len(res) == 2
        assert visible_length(res[0]) <= max_line_chars
        assert visible_length(res[1]) <= max_line_chars
        assert "".join("".join(res).split()) == "".join(text.split())


# --- 3. core/writers/base.py normalize_text ---------------------------------


@_STRING_SETTINGS
@given(
    text=st.one_of(
        _rich_text(
            allow_surrogates=True,
            allow_controls=True,
            allow_syntax_tokens=True,
            min_tokens=0,
            max_tokens=12,
        ),
        st.text(max_size=100),
    )
)
def test_normalize_text_idempotent_and_utf8_safe(text: str) -> None:
    once = normalize_text(text)
    twice = normalize_text(once)

    assert once == twice
    assert once == once.strip()
    assert "  " not in once
    assert "\r" not in once and "\n" not in once and "\t" not in once
    # Must always be UTF-8 encodable (lone surrogates replaced with U+FFFD).
    once.encode("utf-8")


@_STRING_SETTINGS
@given(
    text=st.one_of(
        _rich_text(
            allow_surrogates=True,
            allow_controls=True,
            allow_syntax_tokens=True,
            min_tokens=0,
            max_tokens=12,
        ),
        st.text(max_size=100),
    )
)
def test_normalize_text_keeps_non_whitespace_chars_in_order(text: str) -> None:
    normalized = normalize_text(text)
    # normalize_text intentionally strips C0/DEL controls in _CONTROL_STRIP and
    # replaces lone surrogates with U+FFFD; every other non-whitespace character
    # must survive in the exact original order.
    expected_chars = "".join(
        "\ufffd" if 0xD800 <= ord(ch) <= 0xDFFF else ch
        for ch in text
        if not ch.isspace() and ord(ch) not in _CONTROL_STRIP
    )
    assert "".join(normalized.split()) == expected_chars


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ""),
        (0, "0"),
        (42, "42"),
        (3.14, "3.14"),
        ("", ""),
        ("   \r\n\t  ", ""),
        ("\ud800hello\udfff", "\ufffdhello\ufffd"),
    ],
)
def test_normalize_text_non_string_and_edge_inputs(
    raw: object, expected: str
) -> None:
    out = normalize_text(raw)
    assert out == expected
    assert normalize_text(out) == out


# --- 4. SRT and VTT writers round-trip --------------------------------------


@st.composite
def _cue_segments(
    draw: st.DrawFn,
    *,
    text_strategy: st.SearchStrategy[str],
    min_cues: int = 0,
    max_cues: int = 8,
) -> list[dict]:
    """Generate segments with valid positive-millisecond durations."""
    count = draw(st.integers(min_value=min_cues, max_value=max_cues))
    cur_ms = draw(st.integers(min_value=0, max_value=10_000))
    segments: list[dict] = []
    for _ in range(count):
        gap_ms = draw(st.integers(min_value=0, max_value=5000))
        dur_ms = draw(st.integers(min_value=1, max_value=60_000))
        start_ms = cur_ms + gap_ms
        end_ms = start_ms + dur_ms
        cur_ms = end_ms
        text = draw(text_strategy)
        segments.append({
            "start": start_ms / 1000.0,
            "end": end_ms / 1000.0,
            "text": text,
        })
    return segments


_VTT_CUE_TEXT = st.one_of(
    _rich_text(
        allow_surrogates=True,
        allow_controls=True,
        allow_syntax_tokens=True,
        min_tokens=0,
        max_tokens=8,
    ),
    st.text(max_size=60),
)

_SRT_TAG_OR_BR = re.compile(
    rf"{convert._SRT_TAG.pattern}|{convert._BR_TAG.pattern}|{convert._SRT_OVERRIDE.pattern}",
    re.IGNORECASE,
)


@_FAST_SETTINGS
@given(segments=_cue_segments(text_strategy=_VTT_CUE_TEXT))
def test_vtt_write_round_trips_through_convert_parser(
    segments: list[dict],
) -> None:
    body = vtt.write(segments)
    body.encode("utf-8")
    assert body.startswith("WEBVTT")

    parsed = convert._parse_cue_format(body, "roundtrip.vtt", vtt=True)
    expected = [
        (
            round(seg["start"] * 1000),
            round(seg["end"] * 1000),
            normalize_text(seg["text"]),
        )
        for seg in segments
        if normalize_text(seg["text"])
    ]

    assert len(parsed) == len(expected)
    for got, (exp_start_ms, exp_end_ms, exp_text) in zip(parsed, expected):
        assert round(got["start"] * 1000) == exp_start_ms
        assert round(got["end"] * 1000) == exp_end_ms
        assert got["text"] == exp_text


@_FAST_SETTINGS
@given(
    cues=st.lists(
        _monotonic_words(
            min_words=1,
            max_words=5,
            word_strategy=st.one_of(_ANY_WORD, _CUE_SYNTAX_TOKENS),
        ),
        min_size=1,
        max_size=5,
    )
)
def test_vtt_karaoke_write_round_trips_through_convert_parser(
    cues: list[tuple[float, float, str, list[dict]]],
) -> None:
    segments = [
        {"start": start, "end": end, "text": text, "words": words}
        for start, end, text, words in cues
    ]
    body = vtt.write(segments)
    body.encode("utf-8")

    parsed = convert._parse_cue_format(body, "karaoke.vtt", vtt=True)
    expected = [
        (
            round(seg["start"] * 1000),
            round(seg["end"] * 1000),
            normalize_text(seg["text"]),
        )
        for seg in segments
        if normalize_text(seg["text"])
    ]

    assert len(parsed) == len(expected)
    for got, (exp_start_ms, exp_end_ms, exp_text) in zip(parsed, expected):
        assert round(got["start"] * 1000) == exp_start_ms
        assert round(got["end"] * 1000) == exp_end_ms
        assert got["text"] == exp_text


@_FAST_SETTINGS
@given(
    segments=_cue_segments(
        text_strategy=_VTT_CUE_TEXT.filter(
            lambda s: not _SRT_TAG_OR_BR.search(normalize_text(s))
        )
    )
)
def test_srt_write_round_trips_through_convert_parser(
    segments: list[dict],
) -> None:
    # SubRip has no escape syntax: srt.write intentionally replaces "-->" with
    # "→" (escape_cue_separator), and convert._parse_cue_format strips known
    # styling (_SRT_TAG / _BR_TAG / _SRT_OVERRIDE). Texts without that styling
    # must round-trip losslessly through the project's SRT parser.
    body = srt.write(segments)
    body.encode("utf-8")

    parsed = convert._parse_cue_format(body, "roundtrip.srt", vtt=False)
    expected = [
        (
            round(seg["start"] * 1000),
            round(seg["end"] * 1000),
            escape_cue_separator(normalize_text(seg["text"])),
        )
        for seg in segments
        if normalize_text(seg["text"])
    ]

    assert len(parsed) == len(expected)
    for got, (exp_start_ms, exp_end_ms, exp_text) in zip(parsed, expected):
        assert round(got["start"] * 1000) == exp_start_ms
        assert round(got["end"] * 1000) == exp_end_ms
        assert got["text"] == exp_text


_SRT_TIME_LINE = re.compile(
    r"^(\d{2,}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2,}):(\d{2}):(\d{2}),(\d{3})$"
)


def _hms_ms(h: str, m: str, s: str, ms: str) -> int:
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)


@_FAST_SETTINGS
@given(segments=_cue_segments(text_strategy=_VTT_CUE_TEXT))
@example(segments=[dict(start=0, end=1, text="<Voice> می‌خواهم 中文 <i>yes</i>")])
def test_srt_write_block_structure_round_trips_any_cue_text(
    segments: list[dict],
) -> None:
    # Even when cue text contains literal HTML styling tags or "-->", the
    # emitted SRT block structure itself must stay well-formed and preserve
    # every cue's times and escaped normalised text. Explicit line breaks in
    # a cue are kept (2.6 subtitle line breaks); blank lines never appear
    # inside a cue.
    body = srt.write(segments)
    body.encode("utf-8")

    expected = [
        (
            round(seg["start"] * 1000),
            round(seg["end"] * 1000),
            escape_cue_separator(normalize_subtitle_text(seg["text"])),
        )
        for seg in segments
        if normalize_subtitle_text(seg["text"])
    ]

    if not expected:
        assert body == ""
        return

    lines = body.split("\n")
    # Each cue: index, timing, one line per payload line, blank separator.
    assert len(lines) == sum(3 + len(text.split("\n")) for _s, _e, text in expected)
    base = 0
    for idx, (exp_start_ms, exp_end_ms, exp_text) in enumerate(expected):
        payload = exp_text.split("\n")
        assert lines[base] == str(idx + 1)
        m = _SRT_TIME_LINE.match(lines[base + 1])
        assert m is not None
        g = m.groups()
        assert _hms_ms(g[0], g[1], g[2], g[3]) == exp_start_ms
        assert _hms_ms(g[4], g[5], g[6], g[7]) == exp_end_ms
        got = lines[base + 2:base + 2 + len(payload)]
        assert all("-->" not in line and line for line in got)
        # Unknown labels need a word joiner in players. Check the exact wire
        # spelling and independently verify that no other text changed.
        assert got == srt.escape_literal_tags(exp_text).split("\n")
        assert [line.replace("<\u2060", "<") for line in got] == [
            line.replace("<\u2060", "<") for line in payload
        ]
        assert lines[base + 2 + len(payload)] == ""
        base += 3 + len(payload)
