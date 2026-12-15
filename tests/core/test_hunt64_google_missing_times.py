"""A result with meaningful text and a usable end time must survive bad word times."""

import pytest

from core.backends.google_cloud_stt import parse_recognize_results
from tests.core.test_google_cloud_stt import _result, _word


@pytest.mark.parametrize("reply", ["untimed", "missing"])
def test_partial_word_list_preserves_the_other_speaker(reply):
    words = [_word("Proceed?", 0, 1, speaker="A")]
    if reply == "untimed":
        words.append(_word("No.", 0, 0, speaker="B"))
    result = _result("Proceed? No.", words, result_end=2)
    assert parse_recognize_results([result], want_speaker=True, want_words=True) == [
        {"start": 0, "end": 2, "text": "Proceed? No.", "words": []}
    ]


@pytest.mark.parametrize("want_words", [False, True])
def test_untimed_word_list_preserves_the_answer(want_words):
    result = _result("No.", [_word("No.", 0.0, 0.0)], result_end=2.0)
    cues = parse_recognize_results([result], want_words=want_words)
    assert [s["text"] for s in cues] == ["No."]
    assert 0 <= cues[0]["start"] < cues[0]["end"] <= 2.0


def test_untimed_fragment_without_a_result_interval_stays_suppressed():
    results = [
        _result("first", [_word("first", 0.0, 2.0)], result_end=2.0),
        _result("fragment", [_word("fragment", 2.0, 2.0)], result_end=2.0),
    ]
    assert [cue["text"] for cue in parse_recognize_results(results)] == ["first"]
