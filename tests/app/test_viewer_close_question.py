"""Closing a transcript with unsaved edits: save, discard or stay; a star marks the edits."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv


@pytest.fixture
def viewer(monkeypatch):
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.json_path = "talk.json"
    v.segments = [{"start": 0., "end": 1., "text": "Edited cue"}]
    v._title, v.title = "Transcript", Mock()
    v._dirty, v._closing = True, False
    v._cue_drafts = set()
    v._vlc_bind_id = v.vlc_seek_after = v._find_dialog = v.vlc_player = v.vlc_instance = None
    v.destroy = Mock()
    v.master = SimpleNamespace(after=Mock())
    monkeypatch.setattr(tv, "_confirm_completed_results", lambda *_a: True)
    return v


@pytest.mark.parametrize("answer, written, saved, closed", [
    (None, True, False, False),   # Cancel
    (False, True, False, True),   # discard
    (True, True, True, True),     # save, then close
    (True, False, True, False),   # the save did not happen: the edits stay
])
def test_the_three_answers(viewer, monkeypatch, answer, written, saved, closed):
    asked = []
    monkeypatch.setattr(tv.messagebox, "askyesnocancel", lambda _t, text, **_k: asked.append(text) or answer)

    def save():
        viewer._dirty = not written

    viewer._save_changes = Mock(side_effect=save)
    viewer._on_close()
    assert len(asked) == 1 and "talk.json" in asked[0]
    assert viewer._save_changes.called == saved
    assert viewer.destroy.called == viewer._closing == closed


def test_the_star_follows_the_edits(viewer):
    viewer._mark_unsaved()
    viewer.title.assert_called_with("* Transcript")
    viewer._dirty = False
    viewer._mark_unsaved()
    viewer.title.assert_called_with("Transcript")
