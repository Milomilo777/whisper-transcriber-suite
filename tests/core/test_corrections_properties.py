"""The corrections list never harms text it was not asked to change.

Every property has an oracle that does not use the code under test (the text is built from
known words, so the expected result is known), and every property is also run against a
deliberately broken variant, which it must reject (``test_a_broken_variant_is_caught``).
"""
from __future__ import annotations

import functools
import json
import os

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, example, given, settings  # noqa: E402
from hypothesis import strategies as st  # noqa: E402

from core import corrections  # noqa: E402
from core.writers import get_writer  # noqa: E402
from core.writers.base import words_match_text  # noqa: E402

# The same examples on every machine; WTS_RANDOM_EXAMPLES=5000 searches for new ones.
_RANDOM = int(os.environ.get("WTS_RANDOM_EXAMPLES") or 0)
SETTINGS = settings(max_examples=_RANDOM or 200, derandomize=not _RANDOM, deadline=None, database=None, report_multiple_bugs=False,
                    suppress_health_check=[HealthCheck.too_slow])

# Families of words that contain one another or differ by one accent, dot or half-space.
WORDS = [
    "Ann", "Anna", "Hann", "ann", "ANN", "Müller", "Muller", "Müllers", "Straße", "schon", "schön",
    "ısı", "isi", "ISI", "İsi", "Jose", "José", "Josef", "a", "A", "é", "e",
    "علی", "علیرضا", "محمدرضا", "کتاب", "کتاب\u200cها", "می\u200cخواهم", "علي\u064e", "على", "عمر", "عمرو",
    "Иван", "Иванов", "민수", "민수는", "x1", "x12",
]
SEPARATORS = [" ", ", ", ". ", "! ", " (", ") ", " - ", "; ", "، ", "؟ ", " \u200f", "\u00a0", "  "]
SPECIAL = r"\.*+?()[]{}|^$=-'’\"@/:,#&~%_0123456789"
ANYTHING = st.text(alphabet=st.one_of(
    st.sampled_from(SPECIAL + " \t\n\u200c\u200d\u200f\u0640\u0301\u0307\u064e\u00adİıIiAaNn张维伟アンナー한각"),
    st.characters(blacklist_categories=("Cs",)),
), max_size=40)


@st.composite
def sentences(draw, words=WORDS):
    """(tokens, separators): the text is token, separator, token, ..."""
    tokens = draw(st.lists(st.sampled_from(words), min_size=1, max_size=12))
    gaps = draw(st.lists(st.sampled_from(SEPARATORS), min_size=len(tokens), max_size=len(tokens)))
    return tokens, gaps


def _text(tokens, gaps) -> str:
    return "".join(part for pair in zip(tokens, gaps) for part in pair).strip()


def _rules_text(mapping) -> str:
    return "\n".join(f"{wrong} = {right}" for wrong, right in mapping.items())


def _cue(text: str) -> dict:
    labels = text.split()
    return {"start": 0.0, "end": 2.0 * len(labels), "text": text, "words": [
        {"start": 2.0 * i, "end": 2.0 * i + 1.5, "word": label, "probability": 0.9}
        for i, label in enumerate(labels)]}


def _fix(text: str, rules: str) -> str:
    return corrections.correct_text(text, corrections.parse(rules).rules)[0]


# The words of WORDS that are the same letters for a rule (a half-space on one side only).
MAPPINGS = st.dictionaries(
    st.sampled_from(WORDS), st.sampled_from(["Zoë", "رضا", "two words", "张伟", r"\1 $&", *WORDS]), max_size=6)


@SETTINGS
@given(st.lists(ANYTHING.map(str.strip), max_size=5), st.sampled_from([None, "", "  \n", "no rule", "um =", "a = a"]))
def no_usable_rule_changes_nothing(texts, setting):
    segments = [_cue(text) for text in [*texts, "um a no rule"]]
    before = [get_writer(fmt)(segments, "x.wav") for fmt in ("json", "srt", "vtt", "txt")]
    after, count = corrections.correct_segments(segments, corrections.parse(setting).rules)
    assert count == 0 and all(a is b for a, b in zip(after, segments, strict=True))
    assert [get_writer(fmt)(after, "x.wav") for fmt in ("json", "srt", "vtt", "txt")] == before


@SETTINGS
@given(sentences(), MAPPINGS)
@example((["Ann", "José"], [" ", " "]), {"Ann": "José", "José": "Ann"})
def exactly_the_listed_words_change(sentence, mapping):
    """One pass, whole words, order and everything between the words kept."""
    tokens, gaps = sentence
    expected = _text([mapping.get(token, token) for token in tokens], gaps)
    assert _fix(_text(tokens, gaps), _rules_text(mapping)) == expected


@SETTINGS
@given(ANYTHING, st.lists(st.tuples(ANYTHING, ANYTHING), max_size=8), st.data())
def any_text_and_any_rule_are_safe(text, pairs, data):
    if text.strip() and data.draw(st.booleans()):  # rules that really occur in the text
        start = data.draw(st.integers(0, len(text) - 1))
        occurring = text[start:data.draw(st.integers(start + 1, len(text)))]
        pairs = [*pairs, (occurring, data.draw(st.sampled_from(["right", "", "\u200c"])))]
    rules = corrections.parse("\n".join(f"{wrong} = {right}" for wrong, right in pairs)).rules
    edits = corrections.find_edits(text, rules)
    rights = {rule.right for group in rules.by_key.values() for rule in group}
    outside, at = [], 0
    for begin, end, right in edits:
        assert at <= begin < end <= len(text)  # in order, no overlap
        assert right in rights and right.strip()  # nothing is ever deleted
        outside.append(text[at:begin])
        at = end
    outside.append(text[at:])
    result, count = corrections.correct_text(text, rules)
    assert count == len(edits)
    rebuilt = outside[0] + "".join(right + rest for (_b, _e, right), rest in zip(edits, outside[1:], strict=True))
    assert result == rebuilt


@SETTINGS
@given(sentences(), MAPPINGS)
def word_times_stay_valid(sentence, mapping):
    segment = _cue(_text(*sentence))
    after, count = corrections.correct_segments([segment], corrections.parse(_rules_text(mapping)).rules)
    if not count:
        return
    changed = after[0]
    json.dumps(changed, allow_nan=False)
    assert changed["recognized_text"] == segment["text"]
    assert words_match_text(changed)
    clocks = [time for word in changed["words"] for time in (word["start"], word["end"])]
    assert clocks == sorted(clocks) and clocks[0] >= segment["start"] and clocks[-1] <= segment["end"]
    assert all(word["start"] < word["end"] for word in changed["words"])
    # A word that was not corrected keeps its exact record, in the same order.
    old = segment["words"]
    untouched = [w for w in changed["words"] if w in old]
    assert untouched == [w for w in old if w in untouched]
    if all(len(right.split()) == 1 for right in mapping.values()):
        assert [(w["start"], w["end"]) for w in changed["words"]] == [(w["start"], w["end"]) for w in old]


@SETTINGS
@given(sentences(), st.dictionaries(st.sampled_from(WORDS), st.sampled_from(["Zoë", "qq", "Q-q"]), max_size=6),
       st.sampled_from(["Ann", "علی", "Иван", "José"]))
def a_second_run_changes_nothing(sentence, mapping, short):
    """For results that hold no rule's wrong word, and for "short = longer name with short"."""
    text = _text(*sentence)
    rules = _rules_text(mapping)
    once = _fix(text, rules)
    assert _fix(once, rules) == once
    longer = f"{short} = Q {short} Q"
    once = _fix(text, longer)
    assert _fix(once, longer) == once


@functools.lru_cache
def _ten_thousand_rules(parse):
    """Parsed once per version of ``parse``: it takes most of a second."""
    return parse("\n".join(f"n{i} = one{i}\nn{i} x = both{i}" for i in range(5000))).rules


@settings(SETTINGS, max_examples=15)
@given(st.lists(st.integers(0, 4999), min_size=1, max_size=40))
def thousands_of_rules_still_find_the_right_one(numbers):
    # "n7" starts "n7 x" and "n71": the longest whole match must win among 10000 rules.
    rules = _ten_thousand_rules(corrections.parse)
    text = " ".join(f"n{n} x n{n} y" for n in numbers)
    assert corrections.correct_text(text, rules)[0] == " ".join(f"both{n} one{n} y" for n in numbers)


CJK = st.text(alphabet="张维伟我你好的。，", min_size=0, max_size=12)


@SETTINGS
@given(st.lists(CJK, min_size=1, max_size=5))
def chinese_names_are_corrected_inside_a_line(parts):
    rest = [part.replace("李雷", "") for part in parts]
    assert _fix("李雷".join(rest), "李雷 = 韩梅梅\n李 = X") == "韩梅梅".join(rest)


def _patch_spread(patch):
    patch.setattr(corrections, "_spread", lambda tokens, group: [
        {**group[0], "word": token, "start": group[-1]["end"], "end": group[0]["start"]} for token in tokens])


def _patch_twice(patch):
    real = corrections._apply

    def chained(text, edits):
        once = real(text, edits)
        again = corrections.find_edits(once, _patch_twice.rules)
        return real(once, again)

    parse = corrections.parse

    def remember(text):
        result = parse(text)
        _patch_twice.rules = result.rules
        return result

    patch.setattr(corrections, "parse", remember)
    patch.setattr(corrections, "_apply", chained)


def _patch_shortest_first(patch):
    real = corrections.parse

    def parse(text):
        result = real(text)
        for lengths in result.rules.lengths.values():
            lengths.sort()
        return result

    patch.setattr(corrections, "parse", parse)


def _patch_delete(patch):
    """A rule without a right side deletes the word."""
    real = corrections._make_rule

    def make(wrong, right):
        made = real(wrong, right or "zz")
        return made if made is None or right else (made[0], made[1]._replace(right=""))

    patch.setattr(corrections, "_make_rule", make)


def _patch_accents(patch):
    real = corrections._fold

    def fold(text):
        folded = real(text)
        import dataclasses
        import unicodedata
        return dataclasses.replace(folded, units=tuple(
            unicodedata.normalize("NFD", unit)[0].replace("ı", "i") for unit in folded.units))

    patch.setattr(corrections, "_fold", fold)


def _set(name, value):
    return lambda patch: patch.setattr(corrections, name, value)


@pytest.mark.parametrize("prop", [
    no_usable_rule_changes_nothing, exactly_the_listed_words_change, any_text_and_any_rule_are_safe,
    word_times_stay_valid, a_second_run_changes_nothing, thousands_of_rules_still_find_the_right_one,
    chinese_names_are_corrected_inside_a_line,
], ids=lambda prop: prop.__name__)
def test_property(prop):
    prop()


@pytest.mark.parametrize("prop, breakage", [
    (no_usable_rule_changes_nothing, _set("find_edits", lambda text, rules: [(0, 0, " ")])),
    (no_usable_rule_changes_nothing, _patch_delete),
    (exactly_the_listed_words_change, _set("_whole", lambda *_: True)),  # Ann changes Anna
    (exactly_the_listed_words_change, _set("_accepts", lambda *_: False)),
    (exactly_the_listed_words_change, _patch_twice),  # rules feed each other
    (exactly_the_listed_words_change, _patch_accents),  # schon changes schön, dotless i is i
    (any_text_and_any_rule_are_safe, _set("_apply", lambda text, edits: "".join(e[2] for e in edits) or text)),
    (any_text_and_any_rule_are_safe, _patch_delete),
    (word_times_stay_valid, _patch_spread),
    (word_times_stay_valid, _set("_correct_words", lambda text, words, edits: words)),
    (a_second_run_changes_nothing, _set("_corrected_span", lambda *_: 0)),
    (thousands_of_rules_still_find_the_right_one, _patch_shortest_first),
    (chinese_names_are_corrected_inside_a_line, _set("_is_spaceless", lambda unit: False)),
])
def test_a_broken_variant_is_caught(monkeypatch, prop, breakage):
    breakage(monkeypatch)
    with pytest.raises((AssertionError, KeyError)):
        prop()
