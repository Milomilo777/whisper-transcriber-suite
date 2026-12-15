"""Viewer search and replacement must map normalized hits to the original text."""

import json
import unicodedata

import pytest

from core import search


def test_replace_respects_kana_voicing():
    sentence = "かきとかぎを持ってきてください。"
    assert search.replace_folded(sentence, "かき", "柿") == ("柿とかぎを持ってきてください。", 1)

    source = unicodedata.normalize("NFD", sentence)
    # The second noun ends in voiced gi, written as ki plus a combining mark.
    expected = unicodedata.normalize("NFD", "柿とかぎを持ってきてください。")
    assert search.replace_folded(source, "かき", "柿") == (expected, 1)


@pytest.mark.parametrize("raw,word", [
    ("か\u3099", "が"), ("ﾊﾟ", "パ"), ("하\u11ab", "한"), ("\u1112\u1161\u11ab", "한"),
])
def test_whole_syllable_offsets_and_literal_mode(raw, word):
    text = "ß" + raw + "\u200c" + raw
    offset = 2 + len(raw)
    assert search.find_folded_span(text, word, start=2) == (offset, len(text))
    assert search.replace_folded(text, word, "x") == ("ßx\u200cx", 2)
    assert search.replace_folded(text, word, "x", exact=True) == (text, 0)
    assert search.replace_folded(text, "s", "x") == (text, 0)
    assert search.find_folded_span(text, word + "\u200c") == (1, offset)


def test_literal_suffix_cannot_end_inside_a_composed_syllable():
    text = "か\u200c\u3099"
    assert search.replace_folded(text, "が\u200c", "X") == (text, 0)
    assert search.replace_folded(text, "が", "X") == ("X", 1)
    assert search.find_folded_span(text + "\u064e", "が\u064e") == (0, 4)


def test_typed_jamo_prefers_complete_span_with_its_marks():
    raw = unicodedata.normalize("NFD", "한")
    assert search.replace_folded(raw + "\u064e", raw, "X") == ("X", 1)


@pytest.mark.parametrize(("sentence", "needle"), [
    ("明日はがっこうの友達と会います。", "がっこう"),
    ("우리는 내일 서울에서 만나요.", "서울"),
], ids=["kana", "hangul"])
def test_viewer_finds_decomposed_words(tmp_path, sentence, needle):
    text = unicodedata.normalize("NFD", sentence)
    raw = unicodedata.normalize("NFD", needle)
    start = text.index(raw)
    path = tmp_path / "talk.json"
    path.write_text(json.dumps([{"text": text, "start": 0, "end": 3}]), encoding="utf-8")
    assert search.index_file(str(path)) == 1
    assert [hit.text for hit in search.search(needle)] == [text]

    assert (search.folded_contains(text, needle),
            search.find_folded_span(text, needle),
            search.replace_folded(text, needle, "[name]")) == (
        True, (start, start + len(raw)), (text.replace(raw, "[name]"), 1),
    )
