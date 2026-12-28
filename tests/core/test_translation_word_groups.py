"""English word clocks at the shared sequential and batch alignment seam."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from core.backends import faster_whisper_be as be


def align(language, task, *cues):
    model = object.__new__(be.WhisperModel)
    tokenizer = SimpleNamespace(language_code=language, task=task, translate=1)
    prefix = vars(tokenizer).copy()
    group = [dict(start=0, end=10, tokens=[i]) for i in range(len(cues))]

    def upstream(self, segments, tok, *args):
        assert tok is tokenizer
        for row, pieces in zip(segments[0], cues):
            row["words"] = [dict(word=p, start=i, end=i + .5, probability=.8)
                            for i, p in enumerate(pieces)]

    with patch.object(be._WhisperModel, "add_word_timestamps", upstream):
        model.add_word_timestamps([group], tokenizer, None, 1000, "", "", 0)
    assert vars(tokenizer) == prefix
    assert [row["tokens"] for row in group] == [[i] for i in range(len(cues))]
    return [[(w["word"], w["start"], w["end"]) for w in row["words"]] for row in group]


@pytest.mark.parametrize("lang", ["th", "zh", "ja", "lo", "my", "yue"])
def test_join_inside_english_words(lang):
    assert align(lang, 1, ["  O", "'", "G", "aw", ",", "it", "’s", "!", "go"],
                 ["ing", " re", "-", "do.", "  ", "Hi", "—", "Jo"]) == [
        [("  O'Gaw", 0, 3.5), (",", 4, 4.5), ("it’s", 5, 6.5), ("!", 7, 7.5), ("go", 8, 8.5)],
        [("ing", 0, .5), (" re-do.", 1, 3.5), ("  ", 4, 4.5), ("Hi", 5, 5.5),
         ("—", 6, 6.5), ("Jo", 7, 7.5)]]


@pytest.mark.parametrize("lang,task", [("th", 2), ("ja", None), ("fa", 1), ("ar", 1),
                                      ("vi", 1), ("en", 1), ("ko", 1)])
def test_native_clocks_unchanged(lang, task):
    assert align(lang, task, [" un", "do"]) == [[(" un", 0, .5), ("do", 1, 1.5)]]


def test_non_english_and_dangling_connectors():
    pieces = ["می‌", "روم", "ال", "عربية", "中", "文", "ไ", "ทย", " end", "-", " next", "'"]
    assert [w[0] for w in align("th", 1, pieces)[0]] == pieces


@pytest.mark.parametrize("pieces", [[" hel", "lo,wo", "rld"], [" hel", "lo wo", "rld"],
                                    [" hel", "lo world"], ["hello,wo", "rld"]])
def test_indivisible_separator_does_not_bridge_words(pieces):
    assert [w[0] for w in align("zh", 1, pieces)[0]] == pieces


def test_batch_keeps_weakest_confidence_and_group_boundaries():
    model = object.__new__(be.WhisperModel)
    tok = SimpleNamespace(language_code="ja", task=1, translate=1)
    groups = [[dict(start=0, end=1, tokens=[1])] for _ in range(2)]

    def upstream(self, segments, *args):
        for group, (a, b) in zip(segments, [(.99, .01), (.01, .99)]):
            group[0]["words"] = [dict(word="un", start=0, end=.2, probability=a),
                                 dict(word="likely", start=.2, end=1, probability=b)]

    token = be._batch_alignment.set((model, [dict(offset=0, duration=1)] * 2))
    try:
        with patch.object(be._WhisperModel, "add_word_timestamps", upstream):
            model.add_word_timestamps(groups, tok, None, [100, 100], "", "", 0)
    finally:
        be._batch_alignment.reset(token)
    for group in groups:
        assert group[0]["words"] == [dict(word="unlikely", start=0, end=1, probability=.01)]
