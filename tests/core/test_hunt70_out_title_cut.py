"""A shortened chapter title never loses the mark of its last letter."""
from __future__ import annotations

from core import chapters


def test_a_title_cut_keeps_vowel_and_tone_marks_with_their_letter():
    syllable = "\u0e19\u0e35\u0e48"  # Thai consonant, vowel sign, tone mark
    text = syllable * 20
    title = chapters.heuristic_title([{"text": text}], chapters.ChapterBoundary(0, 1, 0, 0))
    kept = title.removesuffix("\u2026")
    assert title != kept and text.startswith(kept)
    assert len(kept) % len(syllable) == 0 or text[len(kept)] == syllable[0]
