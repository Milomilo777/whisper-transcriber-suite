"""Cue boundaries in paragraph exports, viewer joins and server responses."""

from types import SimpleNamespace

import pytest

from core import segment_ops
from core.server.httpd import JobRequestHandler, openai_full_text
from core.writers import json_writer


@pytest.mark.parametrize("language,left,right,expected", [
    ("en", "１２", " ３４", "１２ ３４"),
    ("th", "ไทย", " ดี", "ไทย ดี"),
    ("th", "ไทย ", "ดี", "ไทย ดี"),
    ("th", "๑๒", "๓๔", "๑๒ ๓๔"),
    ("ja", "東", "京", "東京"),
])
def test_join_after_raw_edges_are_stripped(language, left, right, expected):
    import json
    from core.transcriber import _segment_to_dict

    rows = [_segment_to_dict(SimpleNamespace(start=i, end=i+1, text=text), False)
            for i, text in enumerate((left, right))]
    saved = json.loads(json_writer.write(rows))
    assert openai_full_text(saved, language) == expected
    assert segment_ops.join_viewer_cues(*saved)["text"] == expected
    assert segment_ops.reading_paragraphs(saved)[0].text == expected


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


@pytest.mark.parametrize(("language", "left", "right"), [
    ("zh", "我们明天去北", "京看长城。"),
    ("ja", "来月は東", "京に行きます。"),
    ("th", "เช้านี้ฉันกินข้า", "วกับเพื่อน"),
    ("km", "ថ្ងៃនេះខ្ញុំទៅ", "សាលារៀន។"),
], ids=["han", "japanese", "thai", "khmer"])
def test_server_joins_unspaced_transcript(language, left, right):
    segments = [{"start": 0, "end": 1, "text": left}, {"start": 1, "end": 2, "text": right}]
    raw = json_writer.write(segments).encode("utf-8")
    job = SimpleNamespace(detected_language=language, language="auto")
    replies = []
    handler = SimpleNamespace(
        _read_job_output=lambda job, fmt: ("talk.json", raw),
        _send_body=lambda status, body, mime: replies.append(body.decode("utf-8")),
        _send_json=lambda status, payload: replies.append(payload),
    )
    for fmt in ("text", "json", "verbose_json"):
        JobRequestHandler._openai_send_result(handler, job, fmt)
    plain, basic, verbose = replies
    assert [s["text"] for s in verbose["segments"]] == [left, right]
    assert [plain, basic["text"], verbose["text"]] == [left + right] * 3


def test_join_rejects_stale_korean_continuation():
    pair = segment_ops.split_viewer_cue({"start": 0, "end": 2, "text": "서울"}, 1)
    pair[0]["text"] = "내일"
    assert segment_ops.join_viewer_cues(*pair)["text"] == "내일 울"
    assert segment_ops.reading_paragraphs(pair)[0].text == "내일 울"


@pytest.mark.parametrize("language,left,right,expected", [
    ("ko", "내일", "서울", "내일 서울"),
    ("ja", "Hello", "world", "Hello world"),
    ("th", "ไทย", "English", "ไทย English"),
    ("zh", "北京", " 上海", "北京 上海"),
    ("th-TH", "ข้า", "ว", "ข้าว"),
])
def test_api_respects_explicit_spaces_and_script_switches(language, left, right, expected):
    assert openai_full_text([{"text": left}, {"text": ""}, {"text": right}], language) == expected


def test_thai_split_preserves_an_explicit_phrase_space():
    cue = {"text": "ไทย ดี", "language": "th", "start": 0, "end": 2}
    pair = segment_ops.split_viewer_cue(cue, 4)
    assert segment_ops.join_viewer_cues(*pair)["text"] == cue["text"]
    assert segment_ops.reading_paragraphs(pair)[0].text == cue["text"]
