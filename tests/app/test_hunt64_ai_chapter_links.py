"""A chapter still starts at the same time after editing an earlier cue."""
import json
from types import SimpleNamespace

import pytest

from app.dialogs import share_page, transcript_viewer as tv
from core import chapters


def test_second_recording_named_chapters_is_not_a_chapter_list(tmp_path):
    path = tmp_path / "talk.json"
    path.write_text("[]", encoding="utf-8")
    second = tmp_path / "talk.chapters.json"
    rows = [{"text": "Other recording", "start": 3, "end": 4}]
    second.write_text(json.dumps(rows), encoding="utf-8")
    state = SimpleNamespace(_chapters_path=lambda: str(second), _populate_chapters_list=lambda: None)
    tv.TranscriptViewer._load_chapters(state)
    assert state.chapters == share_page.load_chapters(str(path)) == []
    assert json.loads(second.read_text(encoding="utf-8")) == rows
    second.write_text('[{"start": 0, "segment_start": 0}]', encoding="utf-8")
    assert share_page.load_chapters(str(path)) == [{"start": 0, "segment_start": 0}]


@pytest.mark.parametrize("operation, expected_index", [("join", 1), ("split", 3)])
def test_share_keeps_chapter_after_earlier_edit(operation, expected_index, tmp_path, monkeypatch):
    segments = [
        {"start": 0.0, "end": 2.0, "text": "Opening remarks."},
        {"start": 2.0, "end": 6.0, "text": "Some background."},
        {"start": 12.0, "end": 15.0, "text": "Next steps."},
    ]
    path = tmp_path / "talk.json"
    path.write_text(json.dumps(segments), encoding="utf-8")
    markers = chapters.build_chapters(segments, min_chapter_seconds=5, gap_seconds=2)
    assert [c["segment_start"] for c in markers] == [0, 2]
    path.with_suffix(".chapters.json").write_text(json.dumps(markers), encoding="utf-8")
    state = SimpleNamespace(
        json_path=str(path), media_path="", language="en", segments=segments,
        _dirty=False, _find_dialog=None, _populate_listbox=lambda: None,
        _show_speaker_column=lambda: None, _mark_unsaved=lambda: None,
        _populate_chapters_list=lambda: None,
    )
    for method in ("_chapters_path", "_apply_edit", "_show_edit_revision"):
        setattr(state, method, getattr(tv.TranscriptViewer, method).__get__(state))
    tv.TranscriptViewer._load_chapters(state)
    if operation == "join":
        tv.TranscriptViewer._join_next(state, 0)
    else:
        tv.TranscriptViewer._split_at_caret(state, 0, len("Opening"))
    assert state.segments[expected_index]["start"] == 12.0

    page = tmp_path / "talk.html"
    monkeypatch.setattr(share_page, "ask_options", lambda *a, **kw: (share_page.ACTION_SAVE, False))
    monkeypatch.setattr(share_page.filedialog, "asksaveasfilename", lambda **kw: str(page))
    tv.TranscriptViewer._save_shareable_page(state)
    html = page.read_text(encoding="utf-8")
    assert 'href="#s0" data-c="0"' in html
    assert f'href="#s{expected_index}" data-c="1"' in html


def test_chapter_prefers_exact_cue_start_and_keeps_index_only_markers():
    from core.writers.html_transcript import build_page

    segments = [
        {"start": 0., "end": 3., "text": "Before"},
        {"start": 3., "end": 6., "text": "After"},
    ]
    html = build_page(segments, audio_href=None, chapters=[
        {"segment_start": 0, "start": 3., "title": "Contiguous"},
        {"segment_start": 1, "title": "Legacy"},
        {"segment_start": 4, "start": 4., "title": "Inside merged cue"},
    ])
    for index in range(3):
        assert f'href="#s1" data-c="{index}"' in html


def test_duplicate_chapter_time_prefers_matching_index_after_hidden_cue():
    from core.writers.html_transcript import build_page

    html = build_page([
        {"start": 0., "end": 1., "text": ""},
        {"start": 2., "end": 3., "text": "First speaker"},
        {"start": 2., "end": 4., "text": "Second speaker"},
    ], audio_href=None, chapters=[
        {"start": 2., "segment_start": 2, "title": "Second"},
        {"start": 2., "segment_start": 7, "title": "Stale index"},
        {"segment_start": 0, "title": "Hidden"},
    ])
    assert 'href="#s1" data-c="0"' in html
    assert 'href="#s0" data-c="1"' in html
    assert 'href="#s0" data-c="2"' in html
