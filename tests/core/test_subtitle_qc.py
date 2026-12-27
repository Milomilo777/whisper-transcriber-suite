import math
from copy import deepcopy

import hypothesis.strategies as st
import pytest
from hypothesis import given, settings

from core import subtitle_qc
from core.subtitle_qc import QcLimits, QcIssue


def test_qc_limits_defaults():
    limits = QcLimits()
    assert limits.max_cps == 20.0
    assert limits.max_line_chars == 42
    assert limits.max_lines == 2
    assert limits.min_duration == 0.833
    assert limits.max_duration == 7.0
    assert limits.min_gap == 0.083


def test_limits_for_language():
    assert subtitle_qc.limits_for_language(None) == QcLimits()
    assert subtitle_qc.limits_for_language("en") == QcLimits()

    cjk_limits = QcLimits(max_cps=9.0, max_line_chars=16)
    assert subtitle_qc.limits_for_language("zh") == cjk_limits
    assert subtitle_qc.limits_for_language("ja") == cjk_limits
    assert subtitle_qc.limits_for_language("ko") == cjk_limits
    assert subtitle_qc.limits_for_language("zh-TW") == cjk_limits
    assert subtitle_qc.limits_for_language("zh-Hant") == cjk_limits
    assert subtitle_qc.limits_for_language("ja-JP") == cjk_limits
    assert subtitle_qc.limits_for_language("zh_TW") == cjk_limits
    assert subtitle_qc.limits_for_language("yue") == cjk_limits


def test_visible_length():
    assert subtitle_qc.visible_length("abc") == 3
    assert subtitle_qc.visible_length("a\nb\rc") == 3
    assert subtitle_qc.visible_length("a\u200bb\u200cc") == 3 # ZWSP, ZWNJ
    assert subtitle_qc.visible_length("a\u200db\u200ec") == 3 # ZWJ, LRM
    assert subtitle_qc.visible_length("a\u200fb\u202ac") == 3 # RLM, LRE
    assert subtitle_qc.visible_length("a\u202bb\u202cc") == 3 # RLE, PDF
    assert subtitle_qc.visible_length("a\u202db\u202ec") == 3 # LRO, RLO
    assert subtitle_qc.visible_length("a\u2066b\u2067c") == 3 # LRI, RLI
    assert subtitle_qc.visible_length("a\u2068b\u2069c") == 3 # FSI, PDI
    assert subtitle_qc.visible_length("a\ufeffb") == 2 # BOM

    # Combining marks
    assert subtitle_qc.visible_length("a\u0301") == 1 # a + acute
    assert subtitle_qc.visible_length("é") == 1 # NFC normalized length is 1, even if input is NFD e + acute
    assert subtitle_qc.visible_length("e\u0301") == 1

    # Arabic with harakat
    assert subtitle_qc.visible_length("بِسْمِ") == 3 # b + kasra + s + sukun + m + kasra -> 3 base chars

    # Persian text with ZWNJ
    assert subtitle_qc.visible_length("می\u200cروم") == 5 # m y r w m


def test_suggest_line_break():
    assert subtitle_qc.suggest_line_break("short text", 42, 2) is None
    assert subtitle_qc.suggest_line_break("a" * 43, 42, 2) is None

    # Exceeds max possible for 2 lines
    assert subtitle_qc.suggest_line_break("a" * 86, 42, 2) is None
    assert subtitle_qc.suggest_line_break("a" * 42 + " " + "a" * 43, 42, 2) is None

    # break at space, most balanced, shorter first line
    # "a" * 15 + " " + "a" * 16 -> total 32.
    res = subtitle_qc.suggest_line_break("hello world this is a long text", 16, 2)
    # only "hello world this" (16) / "is a long text" (14) keeps both lines within 16
    assert res == ["hello world this", "is a long text"]

    # 15 five-letter words (89 chars) fit in one 90-char line: no break needed
    text_30 ="A" * 5 + " " + "B" * 5 + " " + "C" * 5 + " " + "D" * 5 + " " + "E" * 5 + " " + "F" * 5 + " " + "G" * 5 + " " + "H" * 5 + " " + "I" * 5 + " " + "J" * 5 + " " + "K" * 5 + " " + "L" * 5 + " " + "M" * 5 + " " + "N" * 5 + " " + "O" * 5
    # That's 15 words, length 15 * 6 - 1 = 89
    res_30 = subtitle_qc.suggest_line_break(text_30, 90, 2)
    assert res_30 is None  # Fits in 90!

    text_long = "One Two Three Four Five Six Seven Eight Nine Ten " * 3
    # 15 words per "One ... Ten " = 49 chars. *3 = 147 chars.
    res_long = subtitle_qc.suggest_line_break(text_long.strip(), 90, 2)
    # the most balanced cut (72 / 73 characters), the shorter line first
    assert res_long == ["One Two Three Four Five Six Seven Eight Nine Ten One Two Three Four Five",
                        "Six Seven Eight Nine Ten One Two Three Four Five Six Seven Eight Nine Ten"]

    # max_lines < 2
    assert subtitle_qc.suggest_line_break("hello world", 5, 1) is None

    # CJK text without spaces
    cjk_text = "こんにちは世界、これは長いテキストです" # 19 chars
    res2 = subtitle_qc.suggest_line_break(cjk_text, 10, 2)
    assert res2 == ['こんにちは世界、こ', 'れは長いテキストです']  # 9 and 10 (shorter first line on tie)

    # Mixed Latin and CJK
    assert subtitle_qc.suggest_line_break("Hello世界", 4, 2) is None # 'Hello' is 5 chars, cannot split
    res3 = subtitle_qc.suggest_line_break("Hello 世界", 5, 2)
    assert res3 == ["Hello", "世界"]

    res4 = subtitle_qc.suggest_line_break("世界Hello", 5, 2)
    assert res4 is None # cannot break between CJK and Latin




def test_boundaries():
    # max_cps
    limits = QcLimits(max_cps=20.0, max_line_chars=42, max_lines=2, min_duration=1.0, max_duration=5.0, min_gap=0.1)

    # Exactly max_cps
    assert not subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a" * 20}], limits)
    # Just above max_cps
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a" * 21}], limits)
    assert [(iss.index, iss.code) for iss in issues] == [(0, 'reading_speed')]

    # Exactly max_line_chars
    assert not subtitle_qc.check_segments([{"start": 0.0, "end": 3.0, "text": "a" * 42}], limits)
    # Just above
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 3.0, "text": "a" * 43}], limits)
    assert [(iss.index, iss.code) for iss in issues] == [(0, 'line_too_long')]

    # max_lines
    assert not subtitle_qc.check_segments([{"start": 0.0, "end": 3.0, "text": "a\nb"}], limits)
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 3.0, "text": "a\nb\nc"}], limits)
    assert [(iss.index, iss.code) for iss in issues] == [(0, 'too_many_lines')]

    # exactly min_duration
    assert not subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a"}], limits)
    # exactly max_duration
    assert not subtitle_qc.check_segments([{"start": 0.0, "end": 5.0, "text": "a"}], limits)

    # exactly min_gap
    assert not subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a"}, {"start": 1.1, "end": 3.0, "text": "b"}], limits)

    # overlap tolerance 0.001
    assert not subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a"}, {"start": 0.999, "end": 3.0, "text": "b"}], limits)
    # just over tolerance
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a"}, {"start": 0.998, "end": 3.0, "text": "b"}], limits)
    assert [(iss.index, iss.code) for iss in issues] == [(1, 'overlap')]

    # CRLF text
    assert not subtitle_qc.check_segments([{"start": 0.0, "end": 3.0, "text": "a\r\nb"}], limits)

    # Various timings
    issues = subtitle_qc.check_segments([{"start": "1.5", "end": 3, "text": "a"}], limits)
    assert len(issues) == 0
    issues = subtitle_qc.check_segments([{"start": None, "end": 3.0, "text": "a"}], limits)
    assert [(iss.index, iss.code) for iss in issues] == [(0, 'bad_timing')]
    issues = subtitle_qc.check_segments([{"start": -1.0, "end": 3.0, "text": "a"}], limits)
    assert [(iss.index, iss.code) for iss in issues] == [(0, 'bad_timing')]

    # CJK limits applied
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a" * 10}], language='zh')
    assert [(iss.index, iss.code) for iss in issues] == [(0, 'reading_speed')] # cps = 10 > 9.0

    # Arabic/Persian
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "بِسْمِ"}])
    assert not issues # length 3, cps 3 < 20



def test_check_segments_text_none():
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 2.0, "text": None}])
    assert [(iss.index, iss.code) for iss in issues] == [(0, "empty_text")]

    issues2 = subtitle_qc.check_segments([{"start": 0.0, "end": 2.0, "text": 12345}])
    assert len(issues2) == 0  # 12345 is 5 chars, cps 2.5 <= 20.0, no issues



def test_boundaries_and_types():
    limits = QcLimits(max_cps=20.0, max_line_chars=42, max_lines=2, min_duration=1.0, max_duration=5.0, min_gap=0.1)

    # a) bool timing and int/str
    issues = subtitle_qc.check_segments([{"start": True, "end": "3.0", "text": "a"}])
    # True -> 1.0, end 3.0. duration 2.0. ok.
    assert len(issues) == 0

    # b) Persian text ZWNJ length diff
    # "می‌روم" is length 5 visible, len() is 6.
    # Segment limit 5. If using len(), it would be 6 and trigger line_too_long.
    # Since we use visible_length, it should pass.
    limits_persian = QcLimits(max_line_chars=5)
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 2.0, "text": "می‌روم"}], limits_persian)
    assert len(issues) == 0

    # Reverse: segment exceeds visible length limit
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 2.0, "text": "می‌روم"}], QcLimits(max_line_chars=4))
    assert [(iss.index, iss.code, iss.severity) for iss in issues] == [(0, "line_too_long", "warning")]

    # c) Arabic harakat at max_cps boundary
    # "بِسْمِ" is 3 visible chars. duration 0.15s. cps = 3 / 0.15 = 20.0. Exactly at limit -> no issue.
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 0.15, "text": "بِسْمِ"}])
    assert not any(i.code == 'reading_speed' for i in issues)
    # Just above limit -> duration 0.14s, cps = 3 / 0.14 = 21.4 > 20.0
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 0.14, "text": "بِسْمِ"}])
    assert [(iss.index, iss.code, iss.severity) for iss in issues if iss.code == 'reading_speed'] == [(0, "reading_speed", "warning")]

    # d) just-below/above min/max duration
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 0.99, "text": "a"}], limits)
    assert [(iss.index, iss.code, iss.severity) for iss in issues if iss.code == 'too_short'] == [(0, "too_short", "warning")]
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 5.01, "text": "a"}], limits)
    assert [(iss.index, iss.code, iss.severity) for iss in issues if iss.code == 'too_long'] == [(0, "too_long", "warning")]

    # e) message part ' (a 2-line break fits)'
    # Fits:
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 3.0, "text": "a" * 25 + " " + "b" * 25}], limits)
    assert " (a 2-line break fits)" in issues[0].message

    # Doesn't fit:
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 3.0, "text": "a" * 86}], limits)
    assert " (a 2-line break fits)" not in issues[0].message

    # f) CJK with space
    res = subtitle_qc.suggest_line_break("こんにちは 世界これ", 8, 2)
    # total 9 chars. max 8. break at space: "こんにちは", "世界これ". length 5 and 4.
    assert res == ["こんにちは", "世界これ"]

    # Never breaks before combining mark
    # Latin text without spaces gives None; CJK followed by combining marks may be cut, but never before a mark
    res_cjk_comb = subtitle_qc.suggest_line_break("你́" * 15, 10, 2)
    assert res_cjk_comb is not None
    # ensure it doesn't split between char and combining mark
    for c in res_cjk_comb:
        assert not c.startswith("́")



def test_check_segments_bad_timing():
    segments = [
        {"start": "abc", "end": 2.0, "text": "hello 1"},
        {"start": 1.0, "end": float('inf'), "text": "world"},
        {"start": float('nan'), "end": 3.0, "text": "test"}
    ]
    issues = subtitle_qc.check_segments(segments)
    assert len(issues) == 3
    assert all(iss.code == "bad_timing" for iss in issues)


def test_check_segments_non_positive_duration():
    segments = [
        {"start": 2.0, "end": 1.0, "text": "hello 1"},
        {"start": 2.0, "end": 2.0, "text": "world"}
    ]
    issues = subtitle_qc.check_segments(segments)
    assert len(issues) == 2
    assert all(iss.code == "non_positive_duration" for iss in issues)


def test_check_segments_empty_text():
    segments = [{"start": 1.0, "end": 2.0, "text": "   \n\r  "}]
    issues = subtitle_qc.check_segments(segments)
    assert len(issues) == 1
    assert issues[0].code == "empty_text"


@pytest.mark.parametrize("hidden", ["\u200f" * 5, "\x00" * 5])
def test_manual_split_and_qc_reject_invisible_only_cues(hidden):
    from core import segment_ops

    cue = {"start": 0, "end": 4, "text": "Hello " + hidden}
    with pytest.raises(segment_ops.SegmentOpError):
        segment_ops.split_viewer_cue(cue, 5)
    issues = subtitle_qc.check_segments([{**cue, "text": hidden}])
    assert [issue.code for issue in issues] == ["empty_text"]
    assert not subtitle_qc.check_segments([cue])


def test_check_segments_reading_speed():
    segments = [{"start": 1.0, "end": 2.0, "text": "a" * 21}]
    issues = subtitle_qc.check_segments(segments)
    assert len(issues) == 1
    assert issues[0].code == "reading_speed"
    assert issues[0].value == 21.0


def test_check_segments_line_too_long():
    segments = [{"start": 0.0, "end": 3.0, "text": "a" * 43}]
    issues = subtitle_qc.check_segments(segments)
    assert len(issues) == 1
    assert issues[0].code == "line_too_long"
    assert issues[0].value == 43


def test_check_segments_too_many_lines():
    segments = [{"start": 1.0, "end": 2.0, "text": "a\nb\nc"}]
    issues = subtitle_qc.check_segments(segments)
    assert len(issues) == 1
    assert issues[0].code == "too_many_lines"

    # Ignore empty lines
    segments2 = [{"start": 1.0, "end": 2.0, "text": "a\n\nb"}]
    issues2 = subtitle_qc.check_segments(segments2)
    assert len(issues2) == 0


def test_check_segments_duration():
    limits = QcLimits()
    segments = [
        {"start": 1.0, "end": 1.0 + limits.min_duration - 0.01, "text": "test 1"},
        {"start": 3.0, "end": 3.0 + limits.max_duration + 0.1, "text": "test 2"}
    ]
    issues = subtitle_qc.check_segments(segments)
    assert len(issues) == 2
    assert issues[0].code == "too_short"
    assert issues[1].code == "too_long"


def test_check_segments_pairwise():
    segments = [
        {"start": 1.0, "end": 2.0, "text": "a"},
        {"start": 0.5, "end": 3.0, "text": "b"}, # out_of_order
        {"start": 3.0, "end": 4.0, "text": "c"},
        {"start": 3.5, "end": 5.0, "text": "d"}, # overlap
        {"start": 5.0, "end": 6.0, "text": "e"},
        {"start": 6.0, "end": 7.0, "text": "f"} # gap_too_small (gap is 0.0)
    ]
    issues = subtitle_qc.check_segments(segments)
    assert [(iss.index, iss.code, iss.severity) for iss in issues] == [
        (1, 'out_of_order', 'error'),
        (1, 'overlap', 'error'),
        (2, 'gap_too_small', 'warning'),
        (3, 'overlap', 'error'),
        (4, 'gap_too_small', 'warning'),
        (5, 'gap_too_small', 'warning')
    ]


def test_check_segments_repeated():
    segments = [
        {"start": 1.0, "end": 2.0, "text": "Hello, World!"},
        {"start": 3.0, "end": 4.0, "text": "hello world"}
    ]
    issues = subtitle_qc.check_segments(segments)
    assert len(issues) == 1
    assert issues[0].code == "repeated"


def test_repeat_warning_survives_an_applied_break_in_only_one_copy():
    text = "Please check the final numbers before the meeting on Friday."
    cues = [{"start": 0, "end": 4, "text": text}, {"start": 5, "end": 9, "text": text}]
    issues = subtitle_qc.check_segments(cues)
    assert any(issue.code == "repeated" for issue in issues)
    suggestion = next(issue.suggestion for issue in issues if issue.index == 0 and issue.suggestion)
    wrapped = subtitle_qc.apply_line_break(cues, 0, suggestion)
    assert [i.index for i in subtitle_qc.check_segments(wrapped) if i.code == "repeated"] == [1]


def test_summarize():
    issues = [
        QcIssue(0, "repeated", "warning", "", None, None),
        QcIssue(1, "bad_timing", "error", "", None, None),
        QcIssue(2, "repeated", "warning", "", None, None)
    ]
    counts = subtitle_qc.summarize(issues)
    assert list(counts.keys()) == ["bad_timing", "repeated"]
    assert counts["bad_timing"] == 1
    assert counts["repeated"] == 2


def test_suggest_line_break_performance(monkeypatch):
    call_count = 0
    orig_vis = subtitle_qc.visible_length

    def wrapped_vis(text):
        nonlocal call_count
        call_count += 1
        return orig_vis(text)

    monkeypatch.setattr(subtitle_qc, "visible_length", wrapped_vis)

    # a: 6000 CJK
    assert subtitle_qc.suggest_line_break('你' * 6000, 42) is None
    assert call_count <= 3

    # a: 3000 words
    call_count = 0
    assert subtitle_qc.suggest_line_break('word ' * 3000, 42) is None
    assert call_count <= 3

    # b: 50000 character text
    call_count = 0
    assert subtitle_qc.suggest_line_break('a ' * 25000, 42) is None
    assert call_count <= 3

def test_performance(monkeypatch):
    # c: extend test_performance with spaces and lines that do have breaks
    segments = []
    for i in range(50000):
        if i % 10 == 0:
            # Over-long WITH spaces, length ~96
            text = "word " * 10 + "a" * 40 + " " + "b" * 5
        elif i % 10 == 1:
            # ~60 chars, has 2-line break
            text = "word " * 6 + "hello world this is long enough to break " + str(i)
        else:
            text = f"hello {i}"
        segments.append({"start": float(i), "end": float(i) + 0.9, "text": text})

    call_count = 0
    orig_vis = subtitle_qc.visible_length

    def wrapped_vis(text):
        nonlocal call_count
        call_count += 1
        return orig_vis(text)

    monkeypatch.setattr(subtitle_qc, "visible_length", wrapped_vis)

    subtitle_qc.check_segments(segments)
    assert call_count <= len(segments) * 6


# INVARIANTS

@given(st.lists(st.dictionaries(
    keys=st.sampled_from(["start", "end", "text"]),
    values=st.one_of(st.floats(allow_nan=True), st.text(), st.none())
)))
@settings(max_examples=200, derandomize=True, deadline=None, database=None)
def test_invariant_no_mutation(segments):
    valid_segments = [{"start": s.get("start", 0), "end": s.get("end", 0), "text": s.get("text", "")} for s in segments]
    original = deepcopy(valid_segments)
    subtitle_qc.check_segments(valid_segments)
    assert valid_segments == original


@given(st.lists(st.dictionaries(
    keys=st.sampled_from(["start", "end", "text"]),
    values=st.one_of(st.floats(allow_nan=True), st.text(), st.none())
)))
@settings(max_examples=200, derandomize=True, deadline=None, database=None)
def test_invariant_index_range(segments):
    valid_segments = [{"start": s.get("start", 0), "end": s.get("end", 0), "text": s.get("text", "")} for s in segments]
    issues = subtitle_qc.check_segments(valid_segments)
    for iss in issues:
        assert 0 <= iss.index < len(valid_segments)


@given(st.text(alphabet=st.characters(categories=["Lu", "Ll", "Zs"])))
@settings(max_examples=200, derandomize=True, deadline=None, database=None)
def test_invariant_line_break_rejoin(text):
    res = subtitle_qc.suggest_line_break(text, max_line_chars=10, max_lines=2)
    if res is not None:
        rejoined = " ".join(res)
        assert " ".join(text.split()) == " ".join(rejoined.split())


@given(st.text())
@settings(max_examples=200, derandomize=True, deadline=None, database=None)
def test_invariant_visible_length_zwnj(text):
    assert subtitle_qc.visible_length(text + '\u200c') == subtitle_qc.visible_length(text)


@given(st.lists(st.dictionaries(
    keys=st.sampled_from(["start", "end", "text"]),
    values=st.one_of(st.floats(allow_nan=True), st.text(), st.none())
)))
@settings(max_examples=200, derandomize=True, deadline=None, database=None)
def test_invariant_same_input(segments):
    valid_segments = [{"start": s.get("start", 0), "end": s.get("end", 0), "text": s.get("text", "")} for s in segments]
    issues1 = subtitle_qc.check_segments(valid_segments)
    issues2 = subtitle_qc.check_segments(valid_segments)
    assert issues1 == issues2


def test_invariant_empty_gives_empty():
    assert subtitle_qc.check_segments([]) == []


@given(st.lists(st.dictionaries(
    keys=st.sampled_from(["text"]),
    values=st.text(min_size=1, max_size=10, alphabet=st.characters(whitelist_categories=["Lu", "Ll"]))
), min_size=1, max_size=10))
@settings(max_examples=200, derandomize=True, deadline=None, database=None)
def test_invariant_good_segments_no_issues(segments):
    limits = QcLimits()
    # Construct a valid sequence that satisfies every limit
    valid_segments = []
    current_time = 0.0
    for i, s in enumerate(segments):
        duration = limits.min_duration + 0.1
        start = current_time
        end = start + duration
        text = s.get("text", "A")
        # prevent too long or reading speed issue
        text = text[:int(duration * limits.max_cps) - 1]
        if not text:
            text = "A"
        # prevent repeated text issue
        text = f"{text} {i}"
        valid_segments.append({"start": start, "end": end, "text": text})
        current_time = end + limits.min_gap + 0.01

    issues = subtitle_qc.check_segments(valid_segments)
    assert len(issues) == 0


def test_missing_tests():
    # test suggest_line_break when full_len > max_line_chars * 2 + the longest run of spaces
    assert subtitle_qc.suggest_line_break("a" * 86, 42, 2) is None

    # test _is_cjk edge cases
    assert subtitle_qc.suggest_line_break("가나", 1, 2) == ["가", "나"]

    # Test with CJK punctuation (not CJK unified, e.g. U+3002) - should not split BEFORE it, but splitting before CJK char works
    assert subtitle_qc.suggest_line_break("世界。", 2, 2) == ["世", "界。"]

    # Test bad segment timing where one is bad, next is good
    issues = subtitle_qc.check_segments([
        {"start": "bad", "end": 1.0, "text": "hello"},
        {"start": 1.0, "end": 2.0, "text": "world"}
    ])
    assert len(issues) == 1
    assert issues[0].code == "bad_timing"

    # NaN timing
    issues = subtitle_qc.check_segments([{"start": float('nan'), "end": 2.0, "text": "test"}])
    assert issues[0].code == "bad_timing"

    # Test gap too small for overlapping slightly less than tolerance
    issues = subtitle_qc.check_segments([
        {"start": 1.0, "end": 2.0, "text": "hello"},
        {"start": 1.999, "end": 3.0, "text": "world"}
    ])
    assert len(issues) == 0

def test_missing_boundaries():
    limits = QcLimits(max_cps=20.0, max_line_chars=42, max_lines=2, min_duration=1.0, max_duration=5.0, min_gap=0.1)

    # just below max_cps (cps=19.0)
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a" * 19}], limits)
    assert len(issues) == 0

    # just below max_line_chars (41)
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 3.0, "text": "a" * 41}], limits)
    assert len(issues) == 0

    # just below max_lines (1)
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 3.0, "text": "a\n"}], limits)
    assert len(issues) == 0

    # just above min_duration (1.01)
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 1.01, "text": "a"}], limits)
    assert len(issues) == 0

    # just below max_duration (4.99)
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 4.99, "text": "a"}], limits)
    assert len(issues) == 0

    # just above min_gap (0.11)
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a"}, {"start": 1.11, "end": 3.0, "text": "b"}], limits)
    assert len(issues) == 0

    # just below min_gap (0.09) -> should warn
    issues = subtitle_qc.check_segments([{"start": 0.0, "end": 1.0, "text": "a"}, {"start": 1.09, "end": 3.0, "text": "b"}], limits)
    assert [(i.index, i.code) for i in issues] == [(1, 'gap_too_small')]

def test_repeated_casefold_nfc():
    # U+03AA is GREEK CAPITAL LETTER IOTA WITH DIALYTIKA
    # U+0301 is COMBINING ACUTE ACCENT
    # U+0390 is GREEK SMALL LETTER IOTA WITH DIALYTIKA AND TONOS
    # These must be equal after casefolding AND NFC normalization in the correct order.
    issues = subtitle_qc.check_segments([
        {"start": 0.0, "end": 1.0, "text": "\u03AA\u0301"},
        {"start": 1.5, "end": 2.5, "text": "\u0390"}
    ])
    assert len(issues) == 1
    assert issues[0].code == "repeated"


# --- line breaks around runs of spaces (post-merge review of subtitle_qc) ---

@pytest.mark.parametrize(("text", "limit", "expected"), [
    ("hello     world", 5, ["hello", "world"]),  # a run of spaces is dropped at the break
    ("b      a", 1, ["b", "a"]),  # longer than 2 * limit + 1, still breakable (exact early-exit bound)
    ("ab  cd", 3, ["ab", "cd"]),  # the run is kept in neither line
    ("a   bbbb", 4, ["a", "bbbb"]),  # never break inside a run (that would end line 1 with a space)
    ("a" * 30 + " " * 20, 30, None),  # only trailing spaces after the break: no empty second line
])
def test_line_break_handles_runs_of_spaces(text, limit, expected):
    assert subtitle_qc.suggest_line_break(text, limit, 2) == expected


# --- applying line-break suggestions ----------------------------------------


_BIDI_CONTROLS = frozenset({
    "\u200e", "\u200f", "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
    "\u2066", "\u2067", "\u2068", "\u2069",
})


@pytest.mark.parametrize(("language", "text", "spaced"), [
    ("en", "The quick brown fox jumps over the lazy dog and runs away", True),
    ("zh", "今天天气非常好我们一起去公园散步吧", False),
    ("ja", "今日はとても良い天気なので公園を散歩しましょう", False),
    ("fa", "سلام دوستان عزیز امروز می‌خواهیم درباره ابزار Whisper صحبت کنیم", True),
])
def test_check_segments_attaches_suggestion_and_apply_preserves_content(language, text, spaced):
    split_at = {"zh": 7, "ja": 13}.get(language)
    tokens = [text[:split_at], text[split_at:]] if split_at is not None else text.split()
    words = [{"start": float(i), "end": float(i + 1), "word": token, "probability": 0.9}
             for i, token in enumerate(tokens)]
    speaker = "A"
    segments = [{
        "start": 1.0,
        "end": 6.0,
        "text": text,
        "speaker": speaker,
        "words": deepcopy(words),
    }]
    original = deepcopy(segments)
    limits = subtitle_qc.limits_for_language(language)

    issues = subtitle_qc.check_segments(segments, limits=limits)
    long_issues = [i for i in issues if i.code == "line_too_long"]
    assert len(long_issues) == 1
    issue = long_issues[0]
    assert issue.suggestion is not None
    assert len(issue.suggestion) == 2

    updated = subtitle_qc.apply_line_break(segments, issue.index, issue.suggestion)

    # Original segments are never mutated.
    assert segments == original

    # Timings, words and metadata are unchanged.
    assert updated[0]["start"] == 1.0
    assert updated[0]["end"] == 6.0
    assert updated[0]["speaker"] == speaker
    assert updated[0]["words"] == words

    new_text = updated[0]["text"]
    assert new_text.count("\n") == 1
    assert "\n\n" not in new_text
    assert not any(ch in _BIDI_CONTROLS for ch in new_text)

    # No word/character lost, duplicated or reordered.
    if spaced:
        assert " ".join(new_text.split()) == " ".join(text.split())
    else:
        assert new_text.replace("\n", "") == text

    # Applying the break resolves the line_too_long issue.
    after_issues = subtitle_qc.check_segments(updated, limits=limits)
    assert not any(i.code == "line_too_long" for i in after_issues)


def test_apply_line_breaks_batch_and_errors():
    segments = [
        {"start": 0.0, "end": 5.0, "text": "The quick brown fox jumps over the lazy dog and runs away"},
        {"start": 5.5, "end": 7.0, "text": "Short cue"},
        {"start": 7.5, "end": 12.0, "text": "a" * 50},  # unbreakable single word
        {"start": 12.5, "end": 17.0, "text": "Another long subtitle line that fits cleanly on two lines"},
    ]
    original = deepcopy(segments)
    issues = subtitle_qc.check_segments(segments)

    updated, count = subtitle_qc.apply_line_breaks(segments, issues)
    assert segments == original
    assert count == 2
    assert updated[0]["text"].count("\n") == 1
    assert updated[1]["text"] == "Short cue"
    assert updated[2]["text"] == "a" * 50
    assert updated[3]["text"].count("\n") == 1

    with pytest.raises(IndexError):
        subtitle_qc.apply_line_break(segments, 99, ("a", "b"))
    with pytest.raises(ValueError):
        subtitle_qc.apply_line_break(segments, 0, ("only one line",))


def test_line_break_respects_aligned_cjk_word_boundaries():
    tokens = ["今天天气非常好", "我们一起去", "公园散步吧"]
    seg = {"start": 1.0, "end": 5.0, "text": "".join(tokens),
           "words": [{"word": token} for token in tokens]}
    issue = next(i for i in subtitle_qc.check_segments([seg], language="zh")
                 if i.code == "line_too_long")
    assert issue.suggestion == (tokens[0], "".join(tokens[1:]))

    seg["words"] = [{"word": seg["text"]}]
    issue = next(i for i in subtitle_qc.check_segments([seg], language="zh")
                 if i.code == "line_too_long")
    assert issue.suggestion is None


@pytest.mark.parametrize("parts, separator", [(('甲乙丙丁，', '戊己庚辛'), ''), (('hello', 'world'), ' ')])
def test_line_break_never_splits_an_aligned_timed_token(parts, separator):
    left, right = parts
    text = separator.join(parts)
    seg = {"start": 0.0, "end": 2.0, "text": text,
           "words": [{"word": text, "start": 0.0, "end": 2.0}]}

    def suggestion():
        return next(i.suggestion for i in subtitle_qc.check_segments([seg], QcLimits(max_line_chars=5))
                    if i.code == "line_too_long")

    assert suggestion() is None
    seg["words"] = [{"word": left, "start": 0.0, "end": 1.0},
                    {"word": right, "start": 1.0, "end": 2.0}]
    assert suggestion() == parts


@pytest.mark.parametrize("newline", ["\r", "\r\n", "\n"])
def test_qc_counts_explicit_lines_like_subtitle_writers(newline):
    seg = {"start": 0.0, "end": 4.0, "text": newline.join(["alpha", "bravo", "delta"])}
    issues = subtitle_qc.check_segments([seg], limits=QcLimits(max_line_chars=5))
    assert [i.code for i in issues] == ["too_many_lines"]


def test_line_break_accepts_tabs_between_words():
    assert subtitle_qc.suggest_line_break("hello\tworld", 5) == ["hello", "world"]


def test_line_break_cannot_separate_kana_from_combining_dakuten():
    assert subtitle_qc.suggest_line_break("あか\u3099AB", 2) is None


@pytest.mark.parametrize(("text", "limit"), [
    ("a" * 30 + " " + "\u00a0" * 15, 42),
    ("\u00a0 " + "a" * 32, 32),
])
def test_break_suggestion_cannot_make_a_whitespace_only_line(text, limit):
    assert subtitle_qc.suggest_line_break(text, limit) is None


def test_cjk_without_aligned_words_only_wraps_at_safe_separators():
    seg = {"start": 0.0, "end": 4.0, "text": "今天天气非常好我们一起去公园散步吧"}

    def suggestion():
        return next(i.suggestion for i in subtitle_qc.check_segments([seg], language="zh")
                    if i.code == "line_too_long")

    assert suggestion() is None
    seg["text"] = "今天天气非常好，我们一起去公园散步吧"
    assert suggestion() == ("今天天气非常好，", "我们一起去公园散步吧")


def test_single_and_batch_breaks_refuse_stale_suggestion():
    original = "The quick brown fox jumps over the lazy dog and runs away"
    seg = {"start": 0.0, "end": 5.0, "text": original}
    issues = subtitle_qc.check_segments([seg])
    suggestion = next(i.suggestion for i in issues if i.code == "line_too_long")
    assert suggestion is not None
    revised = [{**seg, "text": original.replace("fox", "cat")}]
    with pytest.raises(ValueError):
        subtitle_qc.apply_line_break(revised, 0, suggestion)
    assert subtitle_qc.apply_line_breaks(revised, issues) == (revised, 0)


def test_instant_words():
    words = [dict(word=w, start=i, end=i) for i, w in enumerate(["می‌روم", "三", "4", "!"])]
    words[2]["end"] += .001
    seg = dict(start=0, end=5, text="می‌روم 三 4 !", words=words)
    def hits():
        return [x.index for x in subtitle_qc.check_segments([seg]) if x.code == "instant_words"]
    assert hits() == [0]
    words.append(dict(word="五", start=4, end=5))
    assert not hits()  # stale
    seg["text"] += " 五"
    assert not hits()  # exactly half
    words[-1]["end"] = 4
    words[0]["end"] = 2
    words[2]["end"] = 2
    assert not hits()
    for bad in (None, -1, math.nan, 2, True):
        words[0]["end"] = bad
        assert not hits()


def test_cross_cue_loop():
    import json
    def hits(rows):
        return [x.index for x in subtitle_qc.check_segments(rows) if x.code == "cross_cue_loop"]
    for phrase in ("نَعَم", "1 2", "ภาษาไทย 2 yes", "a b c d"):
        tokens = phrase.split() * 12
        rows = [dict(start=0, end=1, text=" ".join(tokens[:5])),
                dict(start=1, end=2, text=" ".join(tokens[5:]))]
        assert hits(rows) == hits(json.loads(json.dumps(rows))) == [0]
        for change in (dict(language="fa"), dict(speaker="B"), dict(start=.79),
                       dict(start=3.01, end=4), dict(text=" ".join(tokens[5:-1])),
                       dict(text="other " + rows[1]["text"])):
            assert not hits([rows[0], dict(rows[1], **change)])
        assert not hits([rows[0], dict(start=1, end=1.1, text="!"), rows[1]])
    assert hits([dict(start=i, end=i+1, text="ha " * 1000) for i in range(100)]) == [0]


def test_loop_order():
    rows = [dict(start=i, end=i+1, text="yes " * 6) for i in range(2)]
    issues = subtitle_qc.check_segments(rows)
    assert [i.index for i in issues] == sorted(i.index for i in issues)
    assert {"cross_cue_loop", "repeated"} <= {i.code for i in issues}


def test_loop_overlap_limit():
    rows = [dict(start=0, end=1.1, text="yes "*6), dict(start=.9, end=2, text="yes "*6)]
    assert any(i.code == "cross_cue_loop" for i in subtitle_qc.check_segments(rows))

@pytest.mark.parametrize("text", ["می‌روم ، بله .", "أين ؟", "๑ ,", "Hello  , there", "Việt ."])
def test_punctuation_space(text):
    row = dict(start=0, end=2, text=text)
    hits = [i for i in subtitle_qc.check_segments([row]) if i.code == "punctuation_space"]
    assert len(hits) == 1 and hits[0].suggestion is None and row["text"] == text


@pytest.mark.parametrize("text", [
    "hey\u00a0,", "hey\n,", "oui\u202f!", "oui ! ? : ;", "سلام\u200c ،", "hey\u2009.",
    "hey\u200f ,", "你好 ，", "word ...", "word . . .", "word .…", "۱۲ , ۳۴۵", "๕ .๕",
    "a     ,", "<i>Hello ,</i>", "{\\an8}Hello ,", "www.example.org .", "https://example.org ,",
])
def test_protected_punctuation(text):
    assert not any(i.code == "punctuation_space" for i in
                   subtitle_qc.check_segments([dict(start=0, end=2, text=text)]))

@pytest.mark.parametrize("text", ["'Hello\"", "\"Hello'", "\"Don't go!'", "'I'm ready.\""])
def test_mismatched_quotes(text):
    row = dict(start=0, end=2, text=text)
    hits = [i for i in subtitle_qc.check_segments([row], language="en-GB") if i.code == "mismatched_quotes"]
    assert len(hits) == 1 and hits[0].suggestion is None and row["text"] == text


@pytest.mark.parametrize("text,lang", [
    ("'Hello'", "en"), ("'Ciao\"", "it"), ("'Hello\"", None), ("'t is\"", "nl"),
    ("'Hello سلام\"", "en"), ("'Hello\nthere\"", "en"), ("'Hello\"\n", "en"),
    ("'Scuse me!\"", "en"), ("'Tis time\"", "en"), ("'cause I can\"", "en"), ("\"goin'", "en"),
    ("\"the girls'", "en"), ("\"James'", "en"), ("'rock ’n’ roll\"", "en"),
    ("'about 5' 6\"", "en"), ("'about 6\"", "en"), ("'— Hello\"", "en"),
    ("'<i>Hello</i>\"", "en"), ("'Hi - Bye\"", "en"), ("'Hello 'Sam'\"", "en"),
])
def test_no_quote_advice(text, lang):
    row = dict(start=0, end=2, text=text, language=lang)
    issues = subtitle_qc.check_segments([row], language="en" if lang else None)
    assert not any(i.code == "mismatched_quotes" for i in issues)
