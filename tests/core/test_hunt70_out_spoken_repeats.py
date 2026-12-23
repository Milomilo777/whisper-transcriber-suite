"""The micro-cue cleanup drops decoder bursts, not words a person could have said."""
from __future__ import annotations

import pytest

from core import loop_guard


def _cues(texts, length, gap=0.0):
    return [{"start": i * (length + gap), "end": i * (length + gap) + length, "text": text}
            for i, text in enumerate(texts)]


@pytest.mark.parametrize("word", [
    "No.", "Yes.", "\u0646\u0647", "\u0644\u0627", "\u0928\u0939\u0940\u0902", "\u306f\u3044", "Two.",
])
def test_a_word_said_quickly_four_times_is_kept(word):
    cues = _cues([word] * 4, 0.25)
    assert loop_guard.collapse_micro_cues(cues) == cues


@pytest.mark.parametrize("gap", [0.3, 1.5])
def test_an_answer_with_its_own_pause_is_kept(gap):
    cues = [{"start": 0.0, "end": 2.0, "text": "Is it five or six?"},
            {"start": 2.0 + gap, "end": 2.28 + gap, "text": "Six."}]
    assert loop_guard.collapse_micro_cues(cues) == cues


@pytest.mark.parametrize("length", [0.0, 0.08, 0.16])
def test_a_sentence_too_fast_to_be_said_still_collapses(length):
    cues = _cues(["Yes, it's one of my dreams."] * 6, length)
    assert [c["text"] for c in loop_guard.collapse_micro_cues(cues)] == ["Yes, it's one of my dreams."]


@pytest.mark.parametrize("length", [0.3, 0.2999999])
def test_a_cue_of_exactly_the_limit_is_not_a_longer_neighbour(length):
    # 0.6 - 0.3 style float differences come out a hair above the 0.3 s limit.
    cues = _cues(["No."] * 4, length)
    assert loop_guard.collapse_micro_cues(cues) == cues
