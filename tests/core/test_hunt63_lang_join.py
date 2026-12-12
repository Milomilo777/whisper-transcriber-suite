"""Cue boundaries in paragraph exports, viewer joins and server responses."""

import pytest

from core import segment_ops


@pytest.mark.parametrize("action", ["join", "reading"])
def test_korean_word_boundary(action):
    sentence = "우리는 내일 서울에서 만나요."
    cue = {"text": sentence, "start": 0, "end": 4, "language": "ko"}
    pair = segment_ops.split_viewer_cue(cue, sentence.index("서울"))
    if action == "join":
        result = segment_ops.join_viewer_cues(*pair)["text"]
    else:
        result = segment_ops.render_reading(segment_ops.reading_paragraphs(pair), "txt").strip()
    assert result == sentence


def test_korean_translation_has_its_own_boundary():
    cue = {"text": "내일 서울", "translation": "서울", "start": 0, "end": 2}
    pair = segment_ops.split_viewer_cue(cue, 3, 1)
    joined = segment_ops.join_viewer_cues(*pair)
    assert joined["text"] == cue["text"]
    assert joined["translation"] == cue["translation"]
    cue.update(text="서울", translation="내일 서울")
    pair = segment_ops.split_viewer_cue(cue, 1, 3)
    joined = segment_ops.join_viewer_cues(*pair)
    assert joined["text"] == cue["text"]
    assert joined["translation"] == cue["translation"]
    assert segment_ops.reading_paragraphs(pair)[0].text == "서울"
