"""Regression tests for split/join in the transcript viewer."""
from __future__ import annotations

import json

from app.dialogs import transcript_viewer as tv
from core import segment_ops


def _viewer(tmp_path, cues):
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.segments = cues
    viewer.json_path = str(tmp_path / "cues.json")
    viewer._find_dialog = None
    viewer._active_segment_idx = None
    viewer._populate_listbox = lambda: None
    viewer._queue_exports = lambda _text: None
    return viewer


def test_viewer_split_join_uses_word_clocks_and_keeps_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(tv, "notify", lambda *a, **k: None)
    original = {
        "start": 1.0, "end": 10.0, "text": "hello world", "speaker": "A", "language": "en",
        "words": [{"start": 2.0, "end": 3.0, "word": "hello", "source": 1},
                  {"start": 6.0, "end": 9.0, "word": "world"}],
        "translation": "سلام دنیا", "metadata": {"note": "keep"},
    }
    viewer = _viewer(tmp_path, [original])
    viewer._split_at_caret(0, 5, 4)
    left, right = viewer.segments
    assert (left["end"], right["start"]) == (3.0, 6.0)
    assert (left["translation"], right["translation"]) == ("سلام", "دنیا")
    assert left["words"] + right["words"] == original["words"]
    assert left["metadata"] == right["metadata"] == original["metadata"]
    viewer._save_changes()
    saved_left = json.loads((tmp_path / "cues.json").read_text(encoding="utf-8"))[0]
    assert saved_left["metadata"] == original["metadata"]
    assert saved_left["words"][0]["source"] == 1
    assert saved_left["translation"] == "سلام"
    viewer._join_next(0)
    assert viewer.segments == [original]
    viewer._undo_edit()
    assert viewer.segments == [left, right]


def test_split_keeps_punctuation_and_explicit_word_spaces_through_save(tmp_path, monkeypatch):
    monkeypatch.setattr(tv, "notify", lambda *args: None)
    cue = {"start": 0, "end": 2, "text": "Ready?", "translation": "東京 大阪",
           "words": [{"word": "Ready", "start": 0, "end": 1},
                     {"word": "?", "start": 1, "end": 2}]}
    viewer = _viewer(tmp_path, [cue])
    viewer._split_at_caret(0, 5, 2)
    viewer._save_changes()
    pair = json.loads((tmp_path / "cues.json").read_bytes())
    assert segment_ops.reading_paragraphs(pair)[0].text == "Ready?"
    joined = segment_ops.join_viewer_cues(*pair)
    assert (joined["text"], joined["translation"]) == ("Ready?", "東京 大阪")
    pair[1]["text"] = "now"
    assert segment_ops.join_viewer_cues(*pair)["text"] == "Ready now"


def test_correcting_a_split_number_does_not_keep_old_digits_in_the_next_cue(tmp_path, monkeypatch):
    monkeypatch.setattr(tv, "notify", lambda *args: None)
    viewer = _viewer(tmp_path, [{"start": 0, "end": 2, "text": "42"}])
    viewer._split_at_caret(0, 1)
    viewer._apply_cue_text(0, "Number", "Edit")
    viewer._save_changes()
    saved = (tmp_path / "cues.json").read_text(encoding="utf-8")
    assert "42" not in saved
    assert segment_ops.reading_paragraphs(json.loads(saved))[0].text == "Number 2"
    viewer._undo_edit()
    assert segment_ops.reading_paragraphs(viewer.segments)[0].text == "42"


def test_split_without_words_uses_characters_and_keeps_neighbor_identity(tmp_path):
    cue = {"start": 0.0, "end": 9.0, "text": "你好吗朋友一"}
    other = {"start": 9.0, "end": 11.0, "text": "第二句"}
    viewer = _viewer(tmp_path, [cue, other])
    viewer._split_at_caret(0, 2)
    assert [(s["text"], s["start"], s["end"]) for s in viewer.segments[:2]] == [
        ("你好", 0.0, 3.0), ("吗朋友一", 3.0, 9.0),
    ]
    assert viewer.segments[2] is other


def test_join_rejects_conflicting_fields_without_losing_text(tmp_path, monkeypatch):
    cues = [{"start": 0, "end": 1, "text": "Hello", "language": "en"},
            {"start": 1, "end": 2, "text": "你好", "language": "zh"}]
    viewer = _viewer(tmp_path, cues)
    notices = []
    monkeypatch.setattr(tv, "notify", lambda *a: notices.append(a))
    viewer._join_next(0)
    assert viewer.segments is cues
    assert not viewer._dirty
    assert notices


def test_split_cannot_cut_a_timed_word_or_erase_a_pair():
    cue = {"start": 0, "end": 5, "text": "hello world", "translation": "سلام دنیا",
           "words": [{"word": "hello", "start": 0, "end": 1},
                     {"word": "world", "start": 2, "end": 3}]}
    import pytest

    with pytest.raises(segment_ops.SegmentOpError):
        segment_ops.split_viewer_cue(cue, 3, 4)
    with pytest.raises(segment_ops.SegmentOpError):
        segment_ops.split_viewer_cue(cue, 5)


def test_joined_cue_keeps_the_full_playback_caption(tmp_path):
    from types import SimpleNamespace

    words = [{"start": 0, "end": 1, "word": "Hello"}]
    viewer = _viewer(tmp_path, [{"start": 0, "end": 1, "text": "Hello", "words": words},
                                {"start": 1, "end": 2, "text": "world"}])
    viewer._join_next(0)
    viewer._active_segment_idx = 0
    viewer._active_word_idx = None
    captions = []
    viewer._words_lbl = SimpleNamespace(configure=lambda *, text: captions.append(text))
    viewer._update_karaoke(0.5)
    assert "words" not in viewer.segments[0]
    assert captions == ["Hello world"]


def test_join_cannot_consume_a_hidden_neighbor(tmp_path):
    cues = [dict(start=i, end=i + 1, text=t) for i, t in enumerate(("Paris one", "aside", "Paris two"))]
    viewer = _viewer(tmp_path, cues)
    viewer.filtered_indices = [0, 2]
    viewer._join_next(0)
    assert viewer.segments is cues and not viewer._dirty
    viewer.filtered_indices = [0, 1]
    viewer._join_next(0)
    assert viewer.segments[0]["text"] == "Paris one aside"


def test_retimed_playback_uses_the_original_row_numbers(tmp_path):
    from types import SimpleNamespace

    viewer = _viewer(tmp_path, [dict(start=8, end=10, text="A"), dict(start=4, end=6, text="B")])
    viewer._words_lbl = SimpleNamespace(configure=lambda **kw: None)
    viewer._update_karaoke(9.0)
    assert viewer._active_segment_idx == 0
    viewer._update_karaoke(5.0)
    assert viewer._active_segment_idx == 1
    assert [s["text"] for s in viewer.segments] == ["A", "B"]


def test_speaker_label_counts_for_speed_and_first_line_only():
    from core import subtitle_qc

    cue = {"start": 0, "end": 2, "text": "a" * 17 + " " + "b" * 18, "speaker": "A"}
    assert not subtitle_qc.check_segments([cue])
    issues = subtitle_qc.check_segments([{**cue, "speaker": "Narrator"}])
    assert {issue.code for issue in issues} == {"line_too_long", "reading_speed"}
    suggestion = next(issue.suggestion for issue in issues if issue.suggestion)
    assert suggestion == ("a" * 17, "b" * 18)
