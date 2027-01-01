"""An unedited transcript opened from a subtitle hit can never become ready for two exports.

"Make a rough cut" says "Save the transcript first.", but Save does nothing, and
"Review private details" does nothing at all.
Real code: viewer_cut.open_cut, TranscriptViewer._save_changes and _review_private.
Stand-in: a plain object with the state that TranscriptViewer has right after library.LibraryBar.open.
"""
import json
import threading
from types import SimpleNamespace

import app.dialogs.private_review as private_review
from app.dialogs import transcript_viewer as tv
from app.dialogs import viewer_cut


def library_viewer(tmp_path):
    cues = [{"start": 1.0, "end": 2.0, "text": "hello"}]
    done = threading.Event()
    done.set()
    return SimpleNamespace(
        json_path=str(tmp_path / "talk.srt.json"), media_path=str(tmp_path / "talk.mp4"), segments=cues,
        _saved_segments=cues, _dirty=False, _disk_stamp=None, _defer_media=True, _confirm_legacy_exports=False,
        _output_paths=(), _sibling_plan={}, _sibling_unchecked=set(), vlc_player=None,
        _mark_unsaved=lambda: None, _queue_exports=lambda text: None, _export_idle=done)


def test_save_first_can_be_followed(tmp_path, monkeypatch):
    viewer = library_viewer(tmp_path)
    told, opened = [], []
    monkeypatch.setattr(viewer_cut, "notify", lambda where, text, *kind: told.append(text))
    monkeypatch.setattr(viewer_cut, "CutView", opened.append)
    monkeypatch.setattr(tv, "notify", lambda *a: None)
    monkeypatch.setattr(tv.viewer_recovery, "Watch", lambda *a: None)
    monkeypatch.setattr(tv, "show_error", lambda *a, **k: (_ for _ in ()).throw(AssertionError(k or a)))
    from core.writers import json_writer
    monkeypatch.setattr(json_writer, "write", lambda rows, **k: json.dumps(rows), raising=False)

    viewer_cut.open_cut(viewer)
    assert told == ["Save the transcript first."]
    tv.TranscriptViewer._save_changes(viewer)  # the user does what the message says
    viewer_cut.open_cut(viewer)
    assert opened, "Save wrote nothing, so the same message comes back for ever"


def test_private_details_answers_the_click(tmp_path, monkeypatch):
    viewer = library_viewer(tmp_path)
    shown = []
    monkeypatch.setattr(tv, "notify", lambda where, text, *kind: shown.append(text))
    monkeypatch.setattr(private_review, "PrivateReview", lambda *a: shown.append(a))
    monkeypatch.setattr(tv, "_seg_text", lambda cue, *a, **k: cue["text"])
    tv.TranscriptViewer._review_private(viewer)
    assert shown, "the menu entry neither opened the review nor said why not"
