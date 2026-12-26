"""Windowless tests for the viewer's shared edit transactions."""
from __future__ import annotations

import json
from types import SimpleNamespace

from app.dialogs import transcript_viewer as tv


def _viewer(tmp_path):
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.segments = [
        {"start": 0, "end": 2, "text": "cat cat", "speaker": "A", "words": [
            {"start": 0, "end": 1, "word": "cat"}, {"start": 1, "end": 2, "word": "cat"},
        ]},
        {"start": 2, "end": 3, "text": "cat", "speaker": "B"},
    ]
    viewer.json_path = str(tmp_path / "test.json")
    viewer._populate_listbox = lambda: None
    viewer._queue_exports = lambda _payload: None
    viewer._find_dialog = None
    viewer._active_segment_idx = None
    return viewer


def test_replace_all_undo_restores_words_as_one_step(tmp_path, monkeypatch):
    viewer = _viewer(tmp_path)
    original = viewer.segments[0]
    dialog = tv.FindReplaceDialog.__new__(tv.FindReplaceDialog)
    dialog.viewer = viewer
    dialog._needle = lambda: "cat"
    dialog.replace_var = SimpleNamespace(get=lambda: "dog")
    dialog.case_var = SimpleNamespace(get=lambda: True)
    dialog._forget_match = lambda: None
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **k: None)

    dialog.replace_all()
    assert [cue["text"] for cue in viewer.segments] == ["dog dog", "dog"]
    assert "words" not in viewer.segments[0]
    viewer._undo_edit()
    assert viewer.segments[0] == original
    assert viewer.segments[0]["words"][1]["word"] == "cat"
    assert viewer.segments[1]["text"] == "cat"
    assert not viewer._dirty
    viewer._redo_edit()
    assert [cue["text"] for cue in viewer.segments] == ["dog dog", "dog"]


def test_undo_after_save_leaves_the_disk_at_saved_version(tmp_path, monkeypatch):
    viewer = _viewer(tmp_path)
    monkeypatch.setattr(tv, "notify", lambda *a, **k: None)
    monkeypatch.setattr(tv, "ask_text", lambda *a, **k: "Renamed")
    viewer._rename_speaker("A")
    viewer._save_changes()
    viewer._undo_edit()

    assert viewer._dirty
    assert viewer.segments[0]["speaker"] == "A"
    assert json.loads((tmp_path / "test.json").read_text())[0]["speaker"] == "Renamed"
    viewer._redo_edit()
    assert not viewer._dirty


def test_history_caps_actions_and_shares_unchanged_word_data(tmp_path):
    viewer = _viewer(tmp_path)
    unchanged = viewer.segments[0]
    viewer.segments.extend({"start": n, "end": n + 1, "text": str(n)} for n in range(3, 3902))
    # At 3,901 lines the long-session budget holds 1,024 revisions.
    # Exceed it by eight and check both the last retained edit and the cap.
    for change in range(1032):
        viewer._apply_edit([*viewer.segments[:-1], {"text": str(change)}], "Edit")
    for _ in range(1024):
        viewer._undo_edit()
    assert viewer.segments[-1]["text"] == "7"
    assert not viewer._edit_history.can_undo
    assert viewer.segments[0] is unchanged
    assert viewer.segments[0]["words"] is unchanged["words"]
    viewer._apply_edit([*viewer.segments[:-1], {"text": "branch"}], "Edit")
    viewer._redo_edit()
    assert viewer.segments[-1]["text"] == "branch"


def test_rename_requires_consent_to_merge_a_hidden_speaker(tmp_path, monkeypatch):
    from unittest.mock import Mock

    viewer = _viewer(tmp_path)
    viewer.filtered_indices = [1]
    monkeypatch.setattr(tv, "ask_text", lambda *a, **k: " A ")
    confirm = Mock(return_value=False)
    monkeypatch.setattr(tv.messagebox, "askyesno", confirm)
    monkeypatch.setattr(tv, "notify", lambda *a, **k: None)
    viewer._rename_speaker("B")
    assert confirm.call_args.kwargs["default"] == "no"
    assert [cue["speaker"] for cue in viewer.segments] == ["A", "B"]
    assert not viewer._dirty and viewer.__dict__.get("_edit_history") is None
    confirm.return_value = True
    viewer._rename_speaker("B")
    assert [cue["speaker"] for cue in viewer.segments] == ["A", "A"]
    viewer._undo_edit()
    assert [cue["speaker"] for cue in viewer.segments] == ["A", "B"]


def test_vote_refuses_a_changed_transcript(tmp_path, monkeypatch):
    from pathlib import Path
    from unittest.mock import Mock

    paths = (str(tmp_path / "one.json"), str(tmp_path / "two.json"))
    for path in paths:
        Path(path).write_text("[]", encoding="utf-8")
    dialog = tv.TranscriptComparison.__new__(tv.TranscriptComparison)
    dialog.paths = paths
    dialog.snapshots = ([], [])
    dialog.on_disk = ([], [])
    dialog.generation = 3
    dialog.history = Mock()
    dialog.preference = Mock()
    dialog.preference.get.return_value = paths[0]
    dialog.preferred = None
    monkeypatch.setattr(tv, "notify", lambda *args: None)
    Path(paths[0]).write_text('[{"text":"new"}]', encoding="utf-8")
    dialog._save_preference()
    dialog.history.prefer_transcript.assert_not_called()
    dialog.preference.get.return_value = paths[1]
    dialog._save_preference()
    dialog.history.prefer_transcript.assert_not_called()
    Path(paths[0]).write_text("[]", encoding="utf-8")
    dialog._save_preference()
    dialog.history.prefer_transcript.assert_called_once_with(*paths, paths[1], generation=3)


def test_rename_marked_speaker_and_its_words_together(tmp_path, monkeypatch):
    viewer = _viewer(tmp_path)
    old, other = viewer.segments
    old["marked"] = True
    old["words"][0]["speaker"] = "A"
    monkeypatch.setattr(tv, "notify", lambda *a, **k: None)
    monkeypatch.setattr(tv, "ask_text", lambda *a, **k: "می‌نا")
    viewer._rename_speaker("A")
    viewer._save_changes()
    saved = json.loads((tmp_path / "test.json").read_text(encoding="utf8"))[0]
    assert saved["marked"] and saved["speaker"] == saved["words"][0]["speaker"] == "می‌نا"
    assert saved["words"][1] == old["words"][1] and viewer.segments[1] is other
    viewer._undo_edit()
    assert viewer.segments[0] == old and old["words"][0]["speaker"] == "A"


def test_rename_aborts_if_any_matching_cue_has_a_different_word_speaker(tmp_path, monkeypatch):
    viewer = _viewer(tmp_path)
    old = viewer.segments
    old.append(dict(old[0], words=[dict(old[0]["words"][0], speaker="王")]))
    monkeypatch.setattr(tv, "notify", lambda *a, **k: None)
    monkeypatch.setattr(tv, "ask_text", lambda *a, **k: "李")
    viewer._rename_speaker("A")
    assert viewer.segments is old and not viewer._dirty


def test_the_viewer_budgets_changed_text_even_with_few_rows(tmp_path):
    viewer = _viewer(tmp_path)
    # A few unbroken paragraphs can cost more than thousands of short lines.
    for n in range(11):
        revision = [{**viewer.segments[0], "text": str(n) + "می‌روم " * 300000}, viewer.segments[1]]
        assert viewer._apply_edit(revision, "Edit")
    depth = 0
    while viewer._edit_history.can_undo:
        viewer._undo_edit()
        depth += 1
    assert 1 <= depth < 11
    viewer._redo_edit()
    assert viewer._edit_history.can_undo
