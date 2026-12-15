"""Regression cases for multilingual transcript handling, all windowless."""

from __future__ import annotations

import pytest

from app.dialogs import transcript_viewer as viewer, viewer_exports
from core import convert, search, segment_ops, subtitle_qc, writers
from core.writers import json_writer, srt, txt


def test_japanese_wrap_preserves_flat_export(tmp_path):
    tokens = ["明日は", "図書館に", "行って", "から", "駅で", "友達と", "会います。"]
    original = "".join(tokens)
    segments = [{
        "start": 0, "end": 3.5, "text": original,
        "words": [{"start": i / 2, "end": (i + 1) / 2, "word": w}
                  for i, w in enumerate(tokens)],
    }]
    source = tmp_path / "lecture.json"
    plain = source.with_suffix(".txt")
    subs = source.with_suffix(".srt")
    source.write_text(json_writer.write(segments), encoding="utf-8")
    plain.write_text(txt.write(segments), encoding="utf-8")
    subs.write_text(srt.write(segments), encoding="utf-8")
    scan = viewer_exports.scan_exports(str(source), segments, None)

    issues = subtitle_qc.check_segments(segments, language="ja")
    wrapped, count = subtitle_qc.apply_line_breaks(segments, issues)
    assert count == 1
    saved = json_writer.write(wrapped, preserve_metadata=True)
    source.write_text(saved, encoding="utf-8")
    report = viewer_exports.update_exports(str(source), viewer_exports.segments_from_json(saved), scan)
    assert str(subs) in report.updated
    assert not report.old_text_files()
    lines = subs.read_text(encoding="utf-8").splitlines()[2:4]
    assert len(lines) == 2 and "".join(lines) == original
    assert plain.read_text(encoding="utf-8").strip() == original

    reopened = convert.parse_to_segments(str(source))
    assert segment_ops.reading_paragraphs(reopened)[0].text == original
    assert search.folded_contains(viewer._seg_text(reopened[0]), "行ってから")
    assert viewer._seg_text(reopened[0], subtitle=True) == "\n".join(lines)
    assert search.index_file(str(source)) == 1
    assert [hit.text for hit in search.search("行ってから")] == [original]
    for fmt, writer in writers.WRITERS.items():
        if fmt not in {"srt", "vtt", "ass", "json"}:
            assert writer(wrapped, "") == writer(segments, ""), fmt


def test_unspaced_break_survives_save_but_not_text_edits():
    cue = {"start": 0, "end": 3, "text": "  北駅に行く"}
    wrapped = subtitle_qc.apply_line_break([cue], 0, ("  北駅", "に行く"))
    saved = viewer_exports.segments_from_json(json_writer.write(wrapped))
    assert saved[0]["text"] == "北駅\nに行く"
    assert txt.write(saved).strip() == "北駅に行く"
    assert txt.write([{**saved[0], "text": "one\ntwo"}]).strip() == "one two"
    assert txt.write([{**saved[0], "text": "go\nhome"}]).strip() == "go home"
    viewer._set_segment_text(saved[0], "本日\n晴天")
    assert txt.write(saved).strip() == "本日 晴天"


def test_intentional_space_between_cjk_words_survives_wrap():
    cue = {"start": 0, "end": 3, "text": "東京 大阪"}
    wrapped = subtitle_qc.apply_line_break([cue], 0, ("東京", "大阪"))
    assert txt.write(wrapped) == txt.write([cue])


def test_no_invisible_subtitle_line():
    sentence = "明日は図書館で友達と勉強します。"
    segments = [{"start": 0, "end": 4, "text": sentence + " \u2060"}]
    issues = subtitle_qc.check_segments(segments, language="ja")
    after, applied = subtitle_qc.apply_line_breaks(segments, issues)
    assert applied == 0, repr(srt.write(after))


@pytest.mark.parametrize("parts", [
    ("text", "\u0007\u2060"),
    ("text", "\u2060"), ("\u061c\u00a0", "text"), ("text", "\u200d\u2066"), ("text", "\u00ad"),
])
def test_invisible_line_rejected_even_for_an_old_preview(parts):
    text = " ".join(parts)
    cue = {"start": 0, "end": 2, "text": text}
    assert subtitle_qc.suggest_line_break(text, 4) is None
    with pytest.raises(ValueError):
        subtitle_qc.apply_line_break([cue], 0, parts)
    issue = subtitle_qc.QcIssue(0, "line_too_long", "warning", "", None, None, parts)
    assert subtitle_qc.apply_line_breaks([cue], [issue]) == ([cue], 0)


def test_wrap_keeps_controls_with_visible_speech():
    parts = ("a\u2060b", "\u061cc")
    cue = {"start": 0, "end": 2, "text": " ".join(parts)}
    assert subtitle_qc.visible_length(cue["text"]) == 4
    assert subtitle_qc.apply_line_break([cue], 0, parts)[0]["text"] == "\n".join(parts)
