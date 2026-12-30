"""The Edit menu offers what the right-click menu offers, for the selected line."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv


class Menu:
    def __init__(self):
        self.rows = [("Undo", "normal", None), ("Redo", "normal", None),
                     ("Remove fillers", "normal", None), ("Check for missing words", "normal", None),
                     ("-", "", None)]

    def add_command(self, label, command, state="normal", accelerator=""):
        self.rows.append((label, state, command))

    def entryconfigure(self, *_a, **_k):
        pass

    def delete(self, first, _last):
        del self.rows[first:]

    def run(self, label):
        next(command for name, state, command in self.rows if name == label and state == "normal")()


@pytest.fixture
def viewer():
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.segments = [{"text": " one ", "speaker": "Ana"}, {"text": "two"}, {"text": "three"}]
    v.tree = Mock()
    v.tree.selection.return_value = ("1",)
    v._reading_enabled = SimpleNamespace(get=lambda: False)
    v._edit_menu = Menu()
    v.media_path = None
    v._can_join_next = lambda idx: idx < 2
    for name in ("_edit_cue_text", "_open_edit_timestamp", "_open_split_cue", "_join_next",
                 "_copy_to_clipboard", "_rename_speaker"):
        setattr(v, name, Mock())
    v._refresh_history_menu()
    return v


def test_every_command_acts_on_the_selected_line(viewer):
    menu = viewer._edit_menu
    for label, method in (("Edit text…", "_edit_cue_text"), ("Edit timestamp...", "_open_edit_timestamp"),
                          ("Split subtitle…", "_open_split_cue"), ("Join with next", "_join_next")):
        menu.run(label)
        getattr(viewer, method).assert_called_once_with(1)
    menu.run("Copy text")
    viewer._copy_to_clipboard.assert_called_once_with("two")


def test_the_menu_follows_the_selection(viewer):
    size = len(viewer._edit_menu.rows)
    viewer.tree.selection.return_value = ("0",)
    viewer._refresh_history_menu()
    assert len(viewer._edit_menu.rows) == size + 1
    labels = [r[0] for r in viewer._edit_menu.rows]
    assert len(labels) == len(set(labels))
    viewer._edit_menu.run("Rename 'Ana' (everywhere)...")
    viewer._rename_speaker.assert_called_once_with("Ana")
    viewer.tree.selection.return_value = ("2",)
    viewer._refresh_history_menu()
    assert dict((r[0], r[1]) for r in viewer._edit_menu.rows)["Join with next"] == "disabled"


def test_several_lines_are_copied_in_order(viewer):
    viewer.tree.selection.return_value = ("0", "2")
    viewer._refresh_history_menu()
    viewer._edit_menu.run("Copy text")
    viewer._copy_to_clipboard.assert_called_once_with("one\nthree")


@pytest.mark.parametrize("selected, reading", [((), False), (("0", "1"), False), (("9",), False), (("1",), True)])
def test_without_one_visible_line_the_commands_are_off(viewer, selected, reading):
    viewer.tree.selection.return_value = selected
    viewer._reading_enabled = SimpleNamespace(get=lambda: reading)
    viewer._refresh_history_menu()
    rows = viewer._edit_menu.rows
    assert [r[0] for r in rows[:2]] == ["Undo", "Redo"]
    several = len(selected) == 2 and not reading
    assert [name for name, state, _c in rows[4:] if state == "normal"] == (
        # Naming voices is about the whole transcript, not a line.
        ["Suggest names", *(["Copy text", "Mark or unmark"] if several else [])])

@pytest.mark.parametrize("metadata", [{"translation": "نعم"}, {"id": 0}, {"cue_id": "a"}, {}])
def test_regroup_menu_requires_editable_words(viewer, metadata):
    viewer.segments = [dict(start=i, end=i+1, text="می‌روم",
                            words=[dict(start=i, end=i+1, word="می‌روم")], **metadata) for i in range(2)]
    viewer.tree.selection.return_value = ("0", "1")
    viewer._refresh_history_menu()
    labels = [label for label, state, _ in viewer._edit_menu.rows if state == "normal"]
    assert ("Regroup selected lines…" in labels) == (not metadata)

def test_posted_menu_cannot_edit_another_row_after_background_split(viewer):
    from core.subtitle_split import split_long_cues

    viewer.segments = [dict(start=0, end=14, text="A longer sentence. " * 18),
                       dict(start=15, end=16, text="می‌روم"), dict(start=17, end=18, text="خانه")]
    viewer._refresh_history_menu()
    viewer.segments = split_long_cues(viewer.segments, "en").wrapped()
    assert len(viewer.segments) > 3
    for label in ("Edit text…", "Edit timestamp...", "Split subtitle…", "Join with next"):
        viewer._edit_menu.run(label)
    assert not any(method.called for method in (viewer._edit_cue_text, viewer._open_edit_timestamp,
                                                 viewer._open_split_cue, viewer._join_next))
