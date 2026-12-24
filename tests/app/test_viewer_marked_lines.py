"""Lines the user marked as important: the field, the files, the viewer."""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv
from core import convert, finish_hooks, segment_ops
from core.writers import WRITERS, get_writer
from tests.app.test_viewer_selected_line import viewer as window  # noqa: F401 - a real window

CUES = [
    {"start": 0.0, "end": 2.0, "text": "Hello there"},
    {"start": 2.0, "end": 4.0, "text": "سلام دنیا", "speaker": "Ana"},
    {"start": 4.0, "end": 6.0, "text": "The end"},
]


def test_a_mark_is_copy_on_write_and_can_be_taken_away():
    marked = segment_ops.mark(CUES, [1, 2])
    assert [c.get("marked") for c in marked] == [None, True, True]
    assert marked[0] is CUES[0] and "marked" not in CUES[1]
    assert segment_ops.mark(marked, [1, 2], False) == CUES


def test_only_json_and_markdown_change():
    marked = segment_ops.mark(CUES, [1])
    changed = {fmt for fmt in WRITERS
               if get_writer(fmt)(marked, "a.mp3") != get_writer(fmt)(CUES, "a.mp3")}
    assert changed == {"json", "md"}
    assert "\u2605 **00:00:02** _Ana:_" in get_writer("md")(marked, "a.mp3")


@pytest.mark.parametrize("value", [False, None, "yes", 1, {}])
def test_only_true_is_a_mark(value):
    odd = [{**CUES[0], "marked": value}]
    for fmt in ("json", "md"):
        assert get_writer(fmt)(odd, "") == get_writer(fmt)(CUES[:1], "")


def test_the_mark_survives_a_file_and_a_conversion(tmp_path):
    from core.writers import json_writer

    marked = segment_ops.mark(CUES, [1])
    path = tmp_path / "talk.json"
    path.write_text(json_writer.write(marked, preserve_metadata=True), encoding="utf-8")
    saved = json.loads(path.read_text("utf-8"))
    assert [c.get("marked") for c in saved] == [None, True, None]
    assert [c.get("marked") for c in convert.parse_to_segments(str(path))] == [None, True, None]


def test_the_note_reader_still_finds_the_line():
    line = next(x for x in get_writer("md")(segment_ops.mark(CUES, [1]), "").splitlines() if "Ana" in x)
    match = finish_hooks._MD_LINE.match(line)
    assert match and match[4] == "Ana" and match[5] == CUES[1]["text"]


def test_split_keeps_it_on_the_first_part_and_join_on_either():
    cue = segment_ops.mark(CUES, [0])[0]
    left, right = segment_ops.split_viewer_cue(cue, 5)
    assert left["marked"] is True and "marked" not in right
    for pair in ((left, right), ({**left, "marked": None}, {**right, "marked": True})):
        assert segment_ops.join_viewer_cues(*pair)["marked"] is True
    left.pop("marked")
    assert "marked" not in segment_ops.join_viewer_cues(left, right)


@pytest.fixture
def viewer():
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.segments = [dict(c) for c in CUES]
    v._dirty = False
    v._find_dialog = v.vlc_player = v._active_segment_idx = None
    v.tree = Mock()
    v.tree.cget.return_value = ("#all",)
    v.tree.selection.return_value = ("0", "2")
    v._reading_enabled = SimpleNamespace(get=lambda: False)
    v._populate_listbox = Mock()
    return v


def _key(**over):
    return SimpleNamespace(**{"keysym": "m", "keycode": 77, "state": 0, **over})


def _marks(viewer):
    return [i for i, cue in enumerate(viewer.segments) if cue.get("marked")]


def test_the_key_marks_unmarks_and_can_be_undone(viewer):
    assert viewer._on_mark_key(_key()) == "break"
    assert _marks(viewer) == [0, 2] and viewer._dirty
    viewer.tree.selection.return_value = ("0", "1")
    viewer._on_mark_key(_key(keysym="M", state=2))  # one of two is marked: mark both
    assert _marks(viewer) == [0, 1, 2]
    viewer._on_mark_key(_key())
    assert _marks(viewer) == [2]
    for wanted in ([0, 1, 2], [0, 2], []):
        viewer._undo_edit()
        assert _marks(viewer) == wanted
    assert viewer.segments == CUES and not viewer._dirty


def test_while_playing_the_spoken_line_is_marked(viewer):
    viewer.vlc_player = SimpleNamespace(is_playing=lambda: True)
    viewer._active_segment_idx = 1
    viewer._on_mark_key(_key())
    assert _marks(viewer) == [1]


@pytest.mark.parametrize("platform, state, marks", [
    ("win32", 0x8, True), ("win32", 0x4, False), ("win32", 0x20000, False),  # Num Lock, Ctrl, Alt
    ("darwin", 0x2, True), ("darwin", 0x8, False),  # Caps Lock, Command
    ("linux", 0x10, True), ("linux", 0x8, False),  # Num Lock, Alt
])
def test_a_shortcut_with_m_is_not_a_mark(viewer, monkeypatch, platform, state, marks):
    monkeypatch.setattr(tv.sys, "platform", platform)
    assert (viewer._on_mark_key(_key(state=state)) == "break") is marks
    assert _marks(viewer) == ([0, 2] if marks else [])


def test_another_key_passes(viewer):
    assert viewer._on_mark_key(_key(keysym="n", keycode=78)) is None and _marks(viewer) == []


@pytest.mark.skipif(sys.platform != "win32", reason="key codes of Windows")
def test_the_key_works_in_a_persian_keyboard_layout(viewer):
    assert viewer._on_mark_key(_key(keysym="Arabic_hamzaonyeh")) == "break" and _marks(viewer) == [0, 2]


def test_the_filter_shows_only_the_marked_lines(viewer, monkeypatch):
    del viewer._populate_listbox
    monkeypatch.setattr(tv.script_fonts, "tree_row_tags", lambda *_a, **_k: ())
    for name in ("_refresh_caption", "_refresh_quality", "_refresh_reading"):
        setattr(viewer, name, Mock())
    viewer.tree.get_children.return_value = ()
    viewer._cut_visible_rows = Mock()  # the stand-in list has no column to measure
    viewer.segments = segment_ops.mark(viewer.segments, [2])
    viewer._marked_only = SimpleNamespace(get=lambda: True)
    viewer._populate_listbox()
    assert viewer.filtered_indices == [2]
    assert viewer.tree.insert.call_args.kwargs["values"][0] == "\u2605 00:00:04"
    viewer._marked_only = SimpleNamespace(get=lambda: False)
    viewer._populate_listbox()
    assert viewer.filtered_indices == [0, 1, 2]


def test_marking_several_lines_moves_neither_playback_nor_the_selection(window, monkeypatch):
    seeks = []
    window._show_cue_list()
    window.tree.focus("0")
    window.tree.selection_set("0", "2")
    window.update()
    monkeypatch.setattr(window, "_seek_to", seeks.append)
    window._on_mark_key(_key())
    window.update()
    assert _marks(window) == [0, 2] and window.tree.selection() == ("0", "2") and seeks == []


def test_a_menu_opened_before_other_lines_came_marks_nothing(window):
    menu = tv.tk.Menu(window, tearoff=False)
    window._add_line_commands(menu, [1])
    window.segments = [{"start": 0.0, "end": 1.0, "text": "other"}, {"start": 1.0, "end": 2.0, "text": "lines"}]
    menu.invoke("Mark or unmark")
    assert _marks(window) == []
