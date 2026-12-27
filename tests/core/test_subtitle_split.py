from copy import deepcopy

import pytest
from hypothesis import given, strategies as st

from core.subtitle_split import split_long_cues


def cue(text, **extra):
    return dict(start=1, end=13, text=text, speaker="Sam", marked=True, **extra)


@pytest.mark.parametrize("lang,text", [
    ("en", "Thank you."), ("en", "a " * 20 + "ab"),
    ("zh", "謝謝大家。"), ("ja", "あ" * 16),
    ("fa", "می‌روم " * 7), ("ar", "سَلَام " * 8),
    ("vi", "tôi " * 10), ("th", "ภาษา " * 8),
])
def test_one_line_stays_whole_despite_duration(lang, text):
    row = cue(text)
    result = split_long_cues([row], lang)
    assert result.changed == result.skipped == result.estimated == 0
    assert result.segments[0] is row


@pytest.mark.parametrize("lang,text", [("en", "a " * 21 + "b"), ("zh", "字" * 17)])
def test_time_can_split_more_than_one_line(lang, text):
    row = dict(start=0, end=18, text=text)
    assert len(split_long_cues([row], lang).segments) == 2
    assert split_long_cues([dict(row, end=7)], lang).changed == 0


@pytest.mark.parametrize("lang,word,amount", [
    ("en", "word", "3.14"), ("de", "Wort", "3,14"), ("en", "time", "12:34"),
    ("fa", "می‌رود", "۳.۱۴"), ("ar", "ساعة", "١٢:٣٤"), ("zh", "录音", "3.14"),
])
def test_short_subtitles_keep_numbers_together(lang, word, amount):
    text = (word + " ") * 11 + amount + (" " + word) * 11
    result = split_long_cues([cue(text)], lang)
    assert result.changed == 1
    assert sum(amount in row["text"] for row in result.segments) == 1
    assert "".join(row["text"] for row in result.segments) == text


def test_numeric_sentence_end_can_still_split():
    text = "word " * 9 + "3. 14" + " word" * 9
    result = split_long_cues([cue(text)], "en")
    assert result.segments[0]["text"].rstrip().endswith("3.")
    assert result.segments[1]["text"].startswith("14")


@pytest.mark.parametrize("lang,left,right", [
    ("fa", "۳", "٫۱۴"), ("fa", "۳", "۴"), ("zh", "３", "．１４"), ("ar", "١", "٢"),
    ("zh", "１２：", "３４"), ("th", "๑๒:", "๓๔"),
])
def test_word_clocks_cannot_split_a_digit_run(lang, left, right):
    a, b = "a" * 43 + left, right + "b" * 43
    row = dict(start=0, end=10, text=a + b, words=[
        dict(start=0, end=5, word=a), dict(start=5, end=10, word=b),
    ])
    assert split_long_cues([row], lang).segments == [row]
    spaced = dict(row, text=a + " " + b)
    assert split_long_cues([spaced], lang).changed == 1


@given(st.lists(st.sampled_from(["abc ", "A!", " .", "?", "9.5", "  ", ")", "a, ", "\n", "b:"]),
                min_size=15, max_size=80))
def test_fast_cuts_match_full_search(tokens):
    from unittest.mock import patch
    from core import subtitle_split as split

    text = "".join(tokens) * 3
    row = cue(text)
    assert split._ascii_cuts(text) == split._cuts(text, None)
    fast = split_long_cues([row])
    candidates = split._candidates
    with patch.object(split, "_candidates", lambda groups, lo, hi, timed: candidates(groups, lo, hi, True)):
        assert fast == split_long_cues([row])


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


def test_overlap_does_not_discard_word_clocks():
    words = [dict(word="hello", start=i/2, end=(i+1)/2) for i in range(21)]
    row = dict(text="hello " * 21, start=0, end=10.5, words=words)
    assert split_long_cues([row]).changed == 1
    result = split_long_cues([row, dict(start=2, end=3, text="next")])
    assert result.skipped == 1 and result.segments[0] is row


@pytest.mark.parametrize("price", ["12\u202f345", "۱۲\xa0۳۴۵", "١٢\u202f٣٤٥", "− ۵", "$ 5", "5 ٪", "5 °C", "5 ℃",
                                   "$ -5", "− $ 5", "۱۲\u202f\u200f۳۴۵", "14.75", "14,75", "۱۴٫۷۵", "١٤,٧٥", "۱۴.۷۵", "١٤،٧٥"])
def test_price_is_one_number(price):
    from core.subtitle_split import _cuts
    row = dict(text="word " * 9 + price + " more" * 9, start=0, end=10)
    pieces = split_long_cues([row]).wrapped()
    assert len(pieces) > 1 and any(price in piece["text"] for piece in pieces)
    assert not any(_cuts(price, {2: (), 3: ()}))
    assert _cuts("14. 75", None)[0] == [4]


@pytest.mark.parametrize("number", ["۳٫۱۴", "٣١٤", "๓๑๔", "３．１４", "314"])
def test_word_clocks_do_not_split_digits(number):
    from core.subtitle_split import _cuts
    assert not any(_cuts(number, dict.fromkeys(range(1, len(number)))))
    assert _cuts("3. 14", {3: ()})[0] == [3]

@pytest.mark.parametrize("word", ["información", "καλημέρα", "автомобиль", "می‌روم", "عَرَبي", "Việt", "don't"])
def test_timed_word_edges(word):
    from core.subtitle_split import _cuts

    text = word + " 中文"
    assert _cuts(text, dict.fromkeys(range(1, len(text))))[3] == [len(word) + 1, len(word) + 2]


def test_cut_limits():
    from core import subtitle_split as ss
    assert ss._ascii_cuts(" a b.") == [[], [], [], [3]] and ss._cuts("你我", {1: (), 2: ()})[3] == [1]
    assert not list(ss._candidates([[1]], 1, 5, False))
    line = ss._width("go", "en")
    for size, end in [(2 * line, 7), (line, 8), (line + 1, 7)]:
        row = dict(start=0, end=end, text="x" * size)
        assert not split_long_cues([row, dict(row, start=0)], "en").skipped
    assert split_long_cues([dict(row, end=10), dict(row, text="b")], "en").skipped == 1
    row = dict(start=0, end=9, text="a " * 50)
    assert split_long_cues([row, dict(row, start=9, end=18)], preserve_timing=True).changed == 2
    row = dict(start=0, end=10, text="x" * (line + 1))
    assert not split_long_cues([row, dict(row, start=7, end=11, text="b")]).skipped


def timed_phrase(text):
    import re
    words = [dict(word=m[0], start=8*m.start()/len(text), end=8*m.end()/len(text))
             for m in re.finditer(r"\S+", text)]
    return dict(text=text, start=0, end=8, words=words)


@pytest.mark.parametrize("tag,number,expected", [
    ("DE_at", "2.", "2."), ("da", "123.", "123."), ("en", "2.", "September"),
    ("de", "2026.", "September"), ("de", "A2.", "September"),
])
def test_timed_ordinal(tag, number, expected):
    from core.subtitle_split import subtitle_cues
    row = timed_phrase(f"Wir treffen uns am Dienstag am {number} September am alten Bahnhof.")
    row["language"] = tag
    for parts in (split_long_cues([row], "en").segments, subtitle_cues([row], "en")):
        assert parts[1]["text"].startswith(expected)
        assert parts[1]["start"] == parts[1]["words"][0]["start"]
    if tag == "da":
        row["words"][6]["end"] -= .31
        assert split_long_cues([row], "da").segments[1]["text"].startswith("September")


@pytest.mark.parametrize("lang,word,prefer", [
    ("EN-us", "BUT", True), ("fa_IR", "اما", True), ("fa", "و", True),
    ("fa", "اما‌نه", False), ("fa", "اما،", False), ("en", "butter", False),
    ("ar", "و", False),
])
def test_timed_conjunction(lang, word, prefer):
    row = timed_phrase(f"We were nearly home when {word} the storm finally reached the coast.")
    parts = split_long_cues([row], lang).segments
    assert parts[1]["text"].startswith(word) == prefer
    assert "".join(p["text"] for p in parts) == row["text"]
    assert split_long_cues(parts, lang).segments == parts
    row.pop("words")
    assert split_long_cues([row], lang).segments == split_long_cues([row]).segments

@pytest.mark.parametrize("sep,lang", [("ab. cd", "en"), ("ab.cd", "en"), ("こんにちは。元気", "ja")])
def test_timed_repeated_cuts(sep, lang):
    left, right = sep.replace(" ", "").split("。" if lang == "ja" else ".")
    left += sep[len(left):len(sep)-len(right)]
    tokens = [left, right] * 32
    words = [dict(word=w.strip(), start=i, end=i+1) for i, w in enumerate(tokens)]
    row = dict(text=sep*32, start=0, end=64, words=words)
    parts = split_long_cues([row], lang).segments
    assert len(parts) > 2
    assert "".join(p["text"] for p in parts) == row["text"]
    assert [w for p in parts for w in p["words"]] == words
    for part in parts[1:]:
        assert part["text"].startswith(right)
        assert part["start"] == part["words"][0]["start"]


@pytest.mark.parametrize("width,seconds,expected", [(20, .833, "but"), (19, 1, "later"), (20, .82, "later")])
def test_timed_conjunction_minimum(width, seconds, expected):
    tokens = ["x"*width, "but", "later " + "y"*20]
    middle = .83 if seconds < .833 else 4
    words = [dict(word=w, start=a, end=b) for w, a, b in zip(tokens, [0, seconds, middle], [seconds, middle, 8])]
    row = dict(text=" ".join(tokens), words=words, start=0, end=8)
    assert split_long_cues([row], "en").segments[1]["text"].startswith(expected)


def test_invisible_newline_does_not_qualify_short_side():
    row = timed_phrase("abcdefghij\nklmnopqrs but later " + "y"*20)
    assert split_long_cues([row], "en").segments[1]["text"].startswith("later")


@pytest.mark.parametrize("onset,expected", [(4.36, "am"), (4.361, "September")])
def test_ordinal_pause(onset, expected):
    tokens = ["Unsere Reise beginnt,", "am", "2.", "September", "in der alten Stadt."]
    clocks = [(0, 2), (2, 3), (3, 3.11), (onset, 6), (6, 8)]
    words = [dict(word=w, start=a, end=b) for w, (a, b) in zip(tokens, clocks)]
    row = dict(text=" ".join(tokens), words=words, start=0, end=8)
    assert split_long_cues([row], "de").segments[1]["text"].startswith(expected)


@pytest.mark.parametrize("separator", ["\u00a0", "\t", "\n"])
def test_conjunction_needs_ordinary_space(separator):
    row = timed_phrase("x"*20 + separator + "but later " + "y"*20)
    assert split_long_cues([row], "en").segments[1]["text"].startswith("later")


def test_a_cue_without_a_fitting_line_break_is_split():
    """84 letters fit two lines of 42, but no word ends where the first line must."""
    text = "All nouns alongside the world say, for you, always begin with a capital letter, even"
    names = text.split()
    words = [dict(word=w, start=round(i * .36, 2), end=round((i + 1) * .36, 2)) for i, w in enumerate(names)]
    row = dict(text=text, start=0, end=words[-1]["end"], words=words)
    result = split_long_cues([row], "en")
    assert result.changed == 1 and not result.estimated
    assert "".join(part["text"] for part in result.segments) == text
    assert [w for part in result.segments for w in part["words"]] == words
    assert all(len(line) <= 42 for part in result.wrapped() for line in part["text"].splitlines())
    # Without word times nothing is guessed, and a cue that wraps stays whole.
    plain = dict(text=text, start=0, end=5.4)
    assert split_long_cues([plain], "en").segments == [plain]
    short = dict(row, text=" ".join(names[:12]), words=words[:12], end=words[11]["end"])
    assert split_long_cues([short], "en").segments == [short]
