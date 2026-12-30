"""The viewer works on logical cues even when the list is filtered or reordered."""
from __future__ import annotations

import io
import json
from unittest.mock import MagicMock

import pytest

from app.dialogs import transcript_viewer as tv
from core import segment_ops
from core.writers import docx_writer, json_writer


@pytest.fixture
def viewer(monkeypatch):
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v._w = ".viewer"
    v._reading_enabled = MagicMock()
    v._reading_enabled.get.return_value = False
    v.tree = MagicMock()
    v.segments = [
        {"start": 0, "end": 1, "text": "one", "speaker": "A", "marked": True},
        {"start": 1, "end": 2, "text": "two", "speaker": "A", "marked": True,
         "words": [{"start": 1, "end": 2, "word": "two", "probability": 0.9}], "translation": "二"},
        {"start": 2, "end": 3, "text": "three", "speaker": "B"},
    ]
    v._find_dialog = None
    v.filtered_indices = [0]
    v._dirty = False
    v._populate_listbox = MagicMock()
    v._show_speaker_column = MagicMock()
    v.clipboard_clear = MagicMock()
    v.clipboard_append = MagicMock()
    v.clipboard_get = lambda: v.clipboard_append.call_args.args[0].replace("\n", "\r\n")
    v._can_join_next = lambda idx: False
    v.media_path = None
    monkeypatch.setattr(tv, "notify", MagicMock())
    return v


def test_marked_menu_checks_current_marks_on_open(viewer, monkeypatch):
    viewer.master = None
    widgets = MagicMock()
    monkeypatch.setattr(tv, "tk", widgets)
    monkeypatch.setattr(tv, "ttk", MagicMock())
    monkeypatch.setattr(tv.script_fonts, "use_text_font", lambda _w: None)
    viewer._build_reading_controls(MagicMock(), MagicMock())
    menu = widgets.Menu.return_value
    menu.add_command.assert_any_call(label="Copy all marked lines with times", command=viewer._copy_marked_lines)
    post = widgets.Menu.call_args.kwargs["postcommand"]
    post()
    menu.entryconfigure.assert_any_call(menu.index.return_value, state="normal")
    viewer.segments = [{"marked": 1}]
    post()
    menu.entryconfigure.assert_any_call(menu.index.return_value, state="disabled")


def test_copy_includes_filtered_unsaved_lines_in_logical_order(viewer):
    text = "\u200fمی\u200cرود\xa0امروز\r\nمرحبا\u200e"
    viewer.segments[0].update(start=3672.5, end=3673, text=text)
    viewer.segments[1].pop("speaker")
    viewer.segments[2]["marked"] = 1
    viewer._apply_cue_text(1, "Xin chào 🌐", "edit")
    revision = viewer.segments
    viewer._copy_marked_lines()
    viewer.clipboard_append.assert_called_once_with(
        "[01:01:12] A: \u200fمی\u200cرود\xa0امروز\nمرحبا\u200e\n[00:00:01] Xin chào 🌐")
    tv.notify.assert_called_once_with(viewer, "Copied.", "success")
    assert viewer.segments is revision and viewer._dirty


@pytest.mark.parametrize("update", [
    {"start": None}, {"start": True}, {"start": -1}, {"start": "NaN"}, {"start": "bad"},
    {"end": "inf"}, {"end": 0}, {"end": 1}, {"end": False}, {"end": 1e308},
])
def test_malformed_marked_clock_preserves_clipboard(viewer, update):
    viewer.segments[1].update(update)
    viewer._copy_marked_lines()
    viewer.clipboard_clear.assert_not_called()
    assert tv.notify.call_args.args[-1] == "warning"


def test_no_marks_preserves_clipboard(viewer):
    viewer.segments = [{"marked": 1}, {"marked": "true"}]
    viewer._copy_marked_lines()
    viewer.clipboard_clear.assert_not_called()


def test_copy_after_split_and_join_at_scale(viewer):
    first, second = segment_ops.split_viewer_cue(
        {"start": 0, "end": 2, "text": "one two", "marked": True}, 3)
    viewer.segments = [first, second] + [
        {"start": i, "end": i + 1, "text": str(i), "marked": True} for i in range(2, 4002)
    ]
    viewer._copy_marked_lines()
    rows = viewer.clipboard_append.call_args.args[0].splitlines()
    assert len(rows) == 4001 and rows[0] == "[00:00:00] one" and rows[-1] == "[01:06:41] 4001"
    viewer.segments = [segment_ops.join_viewer_cues(first, second)]
    viewer._copy_marked_lines()
    assert viewer.clipboard_append.call_args.args[0] == "[00:00:00] one two"


@pytest.mark.parametrize("failure", ["locked", "truncated"])
def test_marked_copy_requires_verified_clipboard(viewer, failure):
    if failure == "locked":
        viewer.clipboard_clear.side_effect = tv.tk.TclError("busy")
    else:
        viewer.clipboard_get = lambda: "partial"
    viewer._copy_marked_lines()
    tv.notify.assert_called_once_with(viewer, "Could not copy the transcript.", "warning")


def _speaker_action(viewer, lines):
    menu = MagicMock()
    viewer.tree.selection.return_value = tuple(map(str, lines))
    viewer._add_line_commands(menu, lines)
    return next(call.kwargs for call in menu.add_command.call_args_list
                if call.kwargs["label"] == "Change speaker on this line…")


def test_speaker_only_changes_selected_line_through_undo_and_json(viewer, monkeypatch):
    before = viewer.segments
    prompt = MagicMock(return_value=" B ")
    monkeypatch.setattr(tv, "ask_text", prompt)
    item = _speaker_action(viewer, [1])
    assert item["state"] == "normal"
    item["command"]()
    assert prompt.call_args.kwargs["initial"] == "A"
    assert viewer.segments[0] is before[0] and viewer.segments[2] is before[2]
    assert viewer.segments[1] == {**before[1], "speaker": "B"}
    assert before[1]["speaker"] == "A" and viewer._dirty
    viewer._restore_edit(False)
    assert viewer.segments is before and not viewer._dirty
    viewer._restore_edit(True)
    reopened = json.loads(json_writer.write(viewer.segments, audio_path="", preserve_metadata=True))
    assert reopened[1] == viewer.segments[1]
    assert [p.speaker for p in segment_ops.reading_paragraphs(reopened)] == ["A", "B"]


@pytest.mark.parametrize("name", ["می\u200cنا", "مینا", "منى", "小明"])
def test_speaker_save_failure_then_retry_and_reopen(viewer, tmp_path, monkeypatch, name):
    path = tmp_path / "جلسه ۱.json"
    original = json_writer.write(viewer.segments, preserve_metadata=True)
    path.write_bytes(original.encode())
    viewer.json_path = str(path)
    viewer._confirm_legacy_exports = False
    viewer._scan_siblings = MagicMock()
    viewer._queue_exports = MagicMock()
    viewer._load_segments()
    monkeypatch.setattr(tv, "ask_text", lambda *a, **kw: name)
    _speaker_action(viewer, [1])["command"]()
    assert path.read_bytes() == original.encode()
    with monkeypatch.context() as patch:
        patch.setattr(tv, "show_error", MagicMock())
        patch.setattr(tv, "_write_text_atomically", MagicMock(side_effect=OSError("full")))
        viewer._save_changes()
        tv.show_error.assert_called_once()
    assert viewer._dirty and path.read_bytes() == original.encode()
    viewer._queue_exports.assert_not_called()
    viewer._save_changes()
    assert not viewer._dirty
    viewer._queue_exports.assert_called_once_with(path.read_text("utf-8"))
    viewer._load_segments()
    assert [s["speaker"] for s in viewer.segments] == ["A", name, "B"]
    docx = pytest.importorskip("docx")
    document = docx.Document(io.BytesIO(docx_writer.write_bytes(viewer.segments)))
    assert [p.runs[1].text for p in document.paragraphs[-3:]] == ["A: ", name + ": ", "B: "]


@pytest.mark.parametrize("lines", [[], [0, 1], [0], [1]])
def test_no_relabel_for_multiple_missing_or_word_level_speakers(viewer, lines):
    viewer.segments[0].pop("speaker")
    viewer.segments[1]["words"][0]["speaker"] = "A"
    assert _speaker_action(viewer, lines)["state"] == "disabled"


@pytest.mark.parametrize("answer", [None, "", "  ", " A ", "A\nB", "A\rB", "A\u2028B", "A\n"])
def test_cancel_blank_unchanged_or_multiline_speaker_leaves_revision_alone(viewer, monkeypatch, answer):
    original = viewer.segments
    monkeypatch.setattr(tv, "ask_text", lambda *a, **kw: answer)
    _speaker_action(viewer, [1])["command"]()
    assert viewer.segments is original and not viewer._dirty


@pytest.mark.parametrize("when", ["menu", "prompt", "record"])
def test_stale_speaker_prompt_cannot_change_new_revision(viewer, monkeypatch, when):
    item = _speaker_action(viewer, [1])
    if when == "menu":
        viewer.segments = viewer.segments[:]

    def prompt(*args, **kwargs):
        assert when != "menu"
        if when == "prompt":
            viewer.segments = viewer.segments[:]
        else:
            viewer.segments[1] = viewer.segments[1].copy()
        return "new"

    monkeypatch.setattr(tv, "ask_text", prompt)
    item["command"]()
    assert not viewer._dirty and viewer.segments[1]["speaker"] == "A"


def test_line_speaker_word_labels_survive_undo_reopen_and_rename(viewer, monkeypatch):
    before = viewer.segments
    cue = before[1]
    cue["text"] = "one two three"
    cue["words"] = [
        {"word": "one", "start": 1, "end": 1.3, "speaker": " A ", "probability": 0.9},
        {"word": "two", "start": 1.3, "end": 1.6},
        {"word": "three", "start": 1.6, "end": 2, "speaker": "A"},
    ]
    answers = iter(["می‌نا", "王"])
    monkeypatch.setattr(tv, "ask_text", lambda *a, **kw: next(answers))
    viewer._change_line_speaker(before, 1, cue, "A")
    changed = viewer.segments[1]
    assert changed["speaker"] == "می‌نا"
    assert changed["words"] == [{**cue["words"][0], "speaker": "می‌نا"},
                                cue["words"][1], {**cue["words"][2], "speaker": "می‌نا"}]
    viewer._restore_edit(False)
    assert viewer.segments is before
    assert [w.get("speaker") for w in cue["words"]] == [" A ", None, "A"]
    viewer._restore_edit(True)
    viewer.segments = json.loads(json_writer.write(viewer.segments, preserve_metadata=True))
    viewer._rename_speaker("می‌نا")
    assert [s["speaker"] for s in viewer.segments] == ["A", "王", "B"]
    assert [w.get("speaker") for w in viewer.segments[1]["words"]] == ["王", None, "王"]


def test_line_speaker_rejects_mixed_words_even_when_called_directly(viewer, monkeypatch):
    before = viewer.segments
    cue = before[1]
    cue["words"] = [{"word": "a", "speaker": "A"}, {"word": "b", "speaker": "منى"}]
    monkeypatch.setattr(tv, "ask_text", lambda *a, **kw: "منى")
    viewer._change_line_speaker(before, 1, cue, "A")
    assert viewer.segments is before and not viewer._dirty
    assert cue["speaker"] == "A"
    assert [w["speaker"] for w in cue["words"]] == ["A", "منى"]
    tv.notify.assert_called_once_with(viewer, "The words and the line have different speakers. Nothing was renamed.",
                                      "warning")


def _turn(v, index=0):
    menu = MagicMock()
    v.tree.selection.return_value = (str(index),)
    v._add_line_commands(menu, [index])
    return next((c.kwargs for c in menu.add_command.call_args_list
                 if "consecutive lines" in c.kwargs["label"]), None)


@pytest.mark.parametrize("name", ["می‌نا", "مینا", "小明"])
def test_turn(viewer, monkeypatch, name):
    from core.convert import parse_to_segments

    rows = parse_to_segments("site/example/color.srt")
    viewer.segments = rows
    for row, label in zip(rows, [" A ", "A", "B", "A", "", "A", ""]):
        if label:
            row.update(speaker=label, words=[dict(word=row["text"], speaker=label,
                                                  start=row["start"], end=row["end"])])
    rows[1]["translation"] = "二"
    assert not _turn(viewer)
    viewer.filtered_indices = list(range(len(rows)))
    assert not any(_turn(viewer, i) for i in range(1, len(rows)))
    item = _turn(viewer)
    assert item["label"] == "Change speaker on 2 consecutive lines"
    monkeypatch.setattr(tv, "ask_text", MagicMock(return_value=name))
    item["command"]()
    tv.ask_text.assert_called_once()
    assert all(row["speaker"] == row["words"][0]["speaker"] == name for row in viewer.segments[:2])
    assert viewer.segments[1]["translation"] == "二"
    assert all(a is b for a, b in zip(rows[2:], viewer.segments[2:]))
    saved = json_writer.write(viewer.segments, preserve_metadata=True)
    assert json.loads(saved) == viewer.segments
    viewer._restore_edit(False)
    assert viewer.segments is rows and rows[1]["words"][0]["speaker"] == "A"


@pytest.mark.parametrize("case", ["revision", "identity", "filter", "mixed", None, " A ", " ", "a\nb"])
def test_turn_abort(viewer, monkeypatch, case):
    viewer.filtered_indices = [0, 1]

    def prompt(*args, **kwargs):
        if case == "revision":
            viewer.segments = viewer.segments.copy()
        if case == "identity":
            viewer.segments[1] = viewer.segments[1].copy()
        if case == "filter":
            viewer.filtered_indices = [0]
        if case == "mixed":
            viewer.segments[1]["words"][0]["speaker"] = "علی"
        return case

    monkeypatch.setattr(tv, "ask_text", prompt)
    _turn(viewer)["command"]()
    assert not viewer._dirty and [r["speaker"] for r in viewer.segments] == ["A", "A", "B"]
    if case == "mixed":
        tv.notify.assert_called_once()

def test_confirmed_speakers_share_undo(viewer):
    before = viewer.segments
    assert viewer._apply_speaker_names({0:"می‌نا",1:"می‌نا",2:"王"})
    assert [x["speaker"] for x in viewer.segments] == ["می‌نا","می‌نا","王"]
    assert viewer._dirty
    viewer._undo_edit()
    assert viewer.segments is before
    viewer._redo_edit()
    assert viewer.segments[2]["speaker"] == "王"


@pytest.mark.parametrize("name", ["می‌نا", "عَلِيّ", "汉字", "ไทย", "Việt", "Mina"])
def test_suggested_names_preserve_other_speakers(viewer, name):
    before = viewer.segments
    words = [{"speaker": " A "}, {"speaker": "B"}, {"word": "ok"}]
    before[1]["words"] = words
    assert not viewer._apply_speaker_names({0:name,1:name})
    assert viewer.segments is before
    assert viewer._apply_speaker_names({0:name,1:name}, preserve_foreign=True)
    assert viewer.segments[1]["speaker"] == name
    assert viewer.segments[1]["words"] == [{"speaker":name}, words[1], words[2]]
    viewer._undo_edit()
    assert viewer.segments is before and words[0]["speaker"] == " A "
