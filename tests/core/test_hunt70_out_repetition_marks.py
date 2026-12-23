"""Vowel signs do not cut a word into repeating letters."""
from __future__ import annotations

import pytest

from core import hallucination


@pytest.mark.parametrize("text", [
    "\u092e\u093e\u092e\u093e \u092e\u093e\u0928 \u0917\u090f",  # Hindi: uncle agreed
    "\u092a\u093e\u092a\u093e \u092a\u093e\u0938 \u0906\u090f",
    "\u09ac\u09be\u09ac\u09be \u09ac\u09be\u09b8\u09be\u09df",  # Bengali
    "\u0ba4\u0bbe\u0ba4\u0bcd\u0ba4\u0bbe \u0ba4\u0bbe\u0bb5\u0bbf\u0ba9\u0bbe\u0bb0\u0bcd",  # Tamil
    "\u0c28\u0c3e\u0c28\u0c4d\u0c28 \u0c28\u0c3e",  # Telugu
])
def test_an_ordinary_sentence_is_not_a_repetition(text):
    assert not hallucination.detect_repetition(text)


@pytest.mark.parametrize("text", ["\u0928\u093e \u0928\u093e \u0928\u093e", "the the the", "no, no, no"])
def test_a_word_said_three_times_is_still_one(text):
    assert hallucination.detect_repetition(text)
