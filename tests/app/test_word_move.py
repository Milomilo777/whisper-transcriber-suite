import json
from types import SimpleNamespace

import pytest

from app.dialogs import timed_words as tw


def cue(start, *labels):
    return dict(start=start, end=start + len(labels), text=" ".join(labels),
                words=[dict(start=start+i, end=start+i+0.9, word=w, probability=0.1*i)
                       for i, w in enumerate(labels)])


@pytest.mark.parametrize("label", ["می‌گوید", "نعم", "你好", "ไทย", "đúng", "yes"])
def test_move(label):
    rows = [cue(0, label, label), cue(2.5, label, "ok")]
    for previous in (True, False):
        result = tw.move(rows, previous)
        assert [len(r["words"]) for r in result] == ([3, 1] if previous else [1, 3])
        assert json.loads(json.dumps(result))[0]["end"] == (3.4 if previous else 0.9)
        assert result[1]["start"] == (3.5 if previous else 1)
        assert sum([r["words"] for r in result], []) == rows[0]["words"] + rows[1]["words"]


@pytest.mark.parametrize("patch", [dict(marked=True), dict(speaker="B"), dict(language="fr"),
                                  dict(translation="yes"), dict(start=2.501), dict(text="wrong"),
                                  dict(words=[]), dict(text="a\nb")])
def test_refuse(patch):
    with pytest.raises(ValueError):
        tw.move([cue(0, "a", "b"), {**cue(2.501, "a", "b"), "start": 2.5, **patch}], True)
    with pytest.raises(ValueError):
        tw.move([cue(0, "a"), cue(1, "b")], False)


def test_an_instant_word_does_not_forbid_the_move():
    rows = [cue(0, "in", "the", "middle"), cue(3, "of", "it")]
    rows[0]["words"][1]["end"] = 1
    result = tw.move(rows, False)
    assert [r["text"] for r in result] == ["in the", "middle of it"]
    # Alone it would leave a line without any length.
    rows = [dict(cue(0, "the", "end")), cue(2, "of", "it")]
    rows[0]["words"][0]["end"] = 0
    with pytest.raises(ValueError):
        tw.move(rows, False)


def test_filter_and_revision():
    rows = [cue(0, "a", "b"), cue(2, "c", "d")]
    edits = []
    viewer = SimpleNamespace(segments=rows, filtered_indices=[0, 1],
                             _apply_edit=lambda result, label: edits.append(result))
    menu = SimpleNamespace(add_command=lambda **kw: commands.append(kw["command"]))
    commands = []
    tw.add_moves(viewer, menu, 0)
    command, = commands
    viewer.filtered_indices = [0]
    command()
    viewer.filtered_indices = [0, 1]
    viewer.segments = rows[:]
    command()
    assert not edits
    viewer.segments = rows
    command()
    assert edits == [tw.move(rows, False)]


def test_undo_and_reopen():
    from app.dialogs.transcript_viewer import TranscriptViewer
    from app.dialogs.viewer_exports import segments_from_json
    from core.writers.json_writer import write

    editor = TranscriptViewer.__new__(TranscriptViewer)
    editor._dirty = False
    editor._active_segment_idx = editor._find_dialog = editor._row_menu = None
    editor._populate_listbox = lambda: None
    editor.language = "en"
    editor.segments = rows = [cue(0, "a", "b"), cue(2, "c", "d")]
    editor._apply_edit(tw.move(rows, True), "move")
    saved = segments_from_json(write(editor.segments))
    assert [len(r["words"]) for r in saved] == [3, 1]
    editor._undo_edit()
    assert editor.segments == rows


def test_decimal_gap_and_conflicting_label():
    first = cue(0, "a")
    first["end"] = first["words"][0]["end"] = .61
    second = cue(1.11, "b", "c")
    assert tw.move([first, second], True)
    second["words"][0]["speaker"] = "X"
    with pytest.raises(ValueError):
        tw.move([first, second], True)


def test_shared_mark_and_metadata():
    with pytest.raises(ValueError):
        tw.move([dict(cue(0, "a", "b"), marked=True), dict(cue(2, "c"), marked=True)], False)
    with pytest.raises(ValueError):
        tw.move([cue(0, "a", "b"), dict(cue(2, "c"), audio_track=2)], False)
