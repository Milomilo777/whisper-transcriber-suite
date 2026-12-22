"""Keep a chapter that still has an exact start time after a cue join."""
from types import MethodType, SimpleNamespace

from app.dialogs import share_page
from app.dialogs.transcript_viewer import TranscriptViewer


def test_joining_earlier_cues_keeps_the_final_chapter_in_html(tmp_path, monkeypatch):
    page = tmp_path / "meeting.html"
    monkeypatch.setattr(share_page, "ask_options", lambda *a, **kw: (share_page.ACTION_SAVE, False))
    monkeypatch.setattr(share_page.filedialog, "asksaveasfilename", lambda **kw: str(page))
    viewer = SimpleNamespace(
        json_path=str(tmp_path / "meeting.json"), media_path=None, language="en",
        _dirty=False, _find_dialog=None, _populate_listbox=lambda: None,
        _show_speaker_column=lambda: None, _mark_unsaved=lambda: None,
        segments=[
            {"start": 0, "end": 30, "text": "First point."},
            {"start": 30, "end": 60, "text": "Second point."},
            {"start": 65, "end": 70, "text": "Who is in favour?"},
        ],
        chapters=[
            {"start": 0, "end": 60, "segment_start": 0, "segment_end": 1, "title": "Opening"},
            {"start": 65, "end": 70, "segment_start": 2, "segment_end": 2, "title": "Closing vote"},
        ],
    )
    viewer._apply_edit = MethodType(TranscriptViewer._apply_edit, viewer)
    viewer._show_edit_revision = MethodType(TranscriptViewer._show_edit_revision, viewer)
    TranscriptViewer._join_next(viewer, 0)
    assert [s["start"] for s in viewer.segments] == [0, 65]

    TranscriptViewer._save_shareable_page(viewer)

    html = page.read_text(encoding="utf-8")
    assert "Opening" in html and "Closing vote" in html
    assert 'href="#s1" data-c="1"' in html

    # An old index can also land on a later, unrelated cue.
    viewer.segments.append({"start": 80, "end": 85, "text": "Goodbye."})
    TranscriptViewer._save_shareable_page(viewer)
    assert 'href="#s1" data-c="1"' in page.read_text(encoding="utf-8")


def test_invalid_chapter_index_without_a_time_cannot_target_the_first_cue():
    from core.writers.html_transcript import build_page

    page = build_page([{"start": 0, "end": 2, "text": "Hello"}], audio_href=None,
                      chapters=[{"segment_start": 8, "title": "Unplaced chapter"}])
    assert "Unplaced chapter" not in page
