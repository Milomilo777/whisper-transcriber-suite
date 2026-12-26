from copy import deepcopy

import pytest
from hypothesis import given, strategies as st

from core.subtitle_split import split_long_cues


def cue(text, **extra):
    return dict(start=1, end=13, text=text, speaker="Sam", marked=True, **extra)


@pytest.mark.parametrize("lang,phrase", [
    ("en", "A little more. "), ("de", "Über den Häusern, "), ("fa", "او می‌رود؟ "),
    ("ar", "أهلاً بك، "), ("zh", "漢字中文。"), ("ja", "あいうえお。"),
    ("ko", "우리 함께 "), ("vi", "tôi yêu "), ("th", "ภาษาไทย "),
])
def test_scripts(lang, phrase):
    original = cue(phrase * 23)
    result = split_long_cues([original], language=lang)
    assert result.changed == result.estimated == 1
    pieces = result.segments
    assert len(pieces) > 1
    assert all(p["speaker"] == "Sam" for p in pieces)
    assert [p.get("marked") for p in pieces] == [True] + [None] * (len(pieces) - 1)
    assert "".join(p["text"] for p in pieces) == original["text"]
    assert split_long_cues(pieces, language=lang).segments == pieces


@given(st.lists(st.sampled_from(["A ", "ã", "漢", "。", "á", "می‌روم ", "👨‍👩‍👧", " سَ", "\t", " ", "ก"]), min_size=1, max_size=90),
       st.floats(min_value=.00001, max_value=40, allow_nan=False))
def test_invariants(tokens, duration):
    row = cue("".join(tokens) * 3)
    row["end"] = 1 + duration
    source = [row, dict(start=row["end"], end=50, text="x")]
    before = deepcopy(source)
    pieces = split_long_cues(source).segments
    assert source == before
    assert pieces[-1] is source[-1]
    assert "".join(p["text"] for p in pieces[:-1]) == row["text"]
    assert pieces[0]["start"] == 1
    assert pieces[-2]["end"] == row["end"]
    for a, b in zip(pieces, pieces[1:]):
        assert a["start"] < a["end"] <= b["start"]
        if b is not source[-1]:
            assert a["text"][-1] not in "\u200c\u200d"
            assert b["text"][0] not in "\u200c\u200dَ́"
    assert split_long_cues(pieces).segments == pieces


def test_word_times_and_edits():
    words = [dict(word="hello", start=1+i*.5, end=1.4+i*.5) for i in range(23)]
    row = cue("hello " * 23, words=words)
    result = split_long_cues([row])
    assert result.changed == 1 and not result.estimated
    assert [w for p in result.segments for w in p["words"]] == words
    for left, right in zip(result.segments, result.segments[1:]):
        assert left["end"] == left["words"][-1]["end"]
        assert right["start"] == right["words"][0]["start"]
    row["text"] += "edited"
    assert split_long_cues([row]).estimated == 1


def test_zero_width_token_does_not_erase_other_word_times():
    words = [dict(word="hello", start=1+i*.5, end=1.4+i*.5) for i in range(23)]
    words[2]["end"] = words[2]["start"]
    result = split_long_cues([cue("hello " * 23, words=words)])
    assert result.changed and not result.estimated
    words[2]["end"] = 20
    assert split_long_cues([cue("hello " * 23, words=words)]).estimated


def test_preserve_exact_separator_when_displaying_as_paragraph():
    from core.segment_ops import cue_separator
    text = "오늘도 좋은 하루 되세요 " * 20
    parts = split_long_cues([cue(text)], language="ko").segments
    assert len(parts) > 1
    for a, b in zip(parts, parts[1:]):
        sep = " " if a["text"].endswith(" ") else ""
        marker = b.get("split_boundary", b.get("hangul_continuation"))
        assert cue_separator(a["text"].rstrip(), b["text"], continuation=marker) == sep


def test_translation_impossible_and_overlap():
    rows = [cue("a " * 60, translation="ترجمه"), cue("ไทย" * 50)]
    for row in rows:
        r = split_long_cues([row])
        assert r.skipped == 1 and r.wrapped() == [row]
    rows = [cue("a " * 110), dict(start=7, end=8, text="next")]
    parts = split_long_cues(rows).segments
    assert parts[-2]["end"] <= 7 and parts[-1] is rows[-1]


def test_invalid_time_is_not_reformatted():
    row = cue("normal words " * 5)
    row["start"] = float("nan")
    result = split_long_cues([row])
    assert result.skipped == 1 and result.wrapped() == [row]
    assert "\n" in split_long_cues([dict(row, start=9)]).wrapped()[0]["text"]
