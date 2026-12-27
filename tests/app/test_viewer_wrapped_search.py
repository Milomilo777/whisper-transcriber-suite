"""Single-line viewer searches should still work after applying a QC suggestion."""
import json
import unicodedata
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv
from core import subtitle_qc
from core.search import replace_folded
from core.writers import json_writer


def test_hangul_cut_survives_suffix_edit_and_json_conversion():
    from core import convert, segment_ops

    cues = [{"start": 0, "end": 1, "text": "서"},
            {"start": 1, "end": 2, "text": "울에서", "hangul_continuation": "서울"}]
    edited = segment_ops.set_text(cues, 1, "울로")
    tv._set_segment_text(cues[1], "울로")
    assert cues == edited
    reopened = convert._parse_json(json_writer.write(cues), "edited.json")
    assert segment_ops.merge_with_next(reopened, 0)[0]["text"] == "서울로"
    assert segment_ops.reading_paragraphs(reopened)[0].text == "서울로"
    tv._set_segment_text(cues[1], "다른")
    assert "hangul_continuation" not in cues[1]
    reopened[0]["text"] = "다른"
    assert "hangul_continuation" not in json.loads(json_writer.write(reopened))[1]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("query_form", ["NFC", "NFD"])
def test_folded_replacement_requires_whole_hangul_syllables(form, query_form, monkeypatch):
    text = unicodedata.normalize(form, "한 하")
    needle = unicodedata.normalize(query_form, "하")
    expected = unicodedata.normalize(form, "한 X")
    assert replace_folded(text, needle, "X") == (expected, 1)
    dialog = tv.FindReplaceDialog.__new__(tv.FindReplaceDialog)
    dialog.viewer = Mock(segments=[{"text": text}])
    dialog.find_var = SimpleNamespace(get=lambda: needle)
    dialog.replace_var = SimpleNamespace(get=lambda: "X")
    dialog.case_var = SimpleNamespace(get=lambda: False)
    dialog.find_next = Mock()
    dialog.last_match_idx = dialog.last_match_pos = 0
    dialog.replace_current()
    dialog.viewer._apply_cue_text.assert_not_called()
    dialog.last_match_pos = text.index(" ") + 1
    dialog.replace_current()
    assert dialog.viewer._apply_cue_text.call_args.args[1] == expected
    monkeypatch.setattr(tv.messagebox, "showinfo", Mock())
    dialog.replace_all()
    assert dialog.viewer._apply_edit.call_args.args[0][0]["text"] == expected
    if form == query_form == "NFD":
        assert dialog._search(text, needle) == (0, 2)
        assert replace_folded(text, needle, "X", exact=True) == ("X\u11ab X", 2)


def _open_viewer(path, query=""):
    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.json_path = str(path)
    viewer._active_segment_idx = None
    viewer._closing = False
    viewer._find_dialog = None
    viewer.tree = Mock()
    viewer.tree.cget.return_value = ("#all",)
    viewer.tree.get_children.return_value = ()
    viewer.tree.yview.return_value = (0.0, 1.0)
    viewer._reading_enabled = SimpleNamespace(get=lambda: False)
    viewer.search_var = SimpleNamespace(get=lambda: query)
    viewer._tags_for = lambda index: ()
    viewer._load_segments()
    viewer._qc_issues = subtitle_qc.check_segments(viewer.segments)
    viewer._populate_listbox()
    return viewer


@pytest.fixture
def wrapped(tmp_path, monkeypatch):
    path = tmp_path / "meeting.json"
    # Only the separator in "final numbers" gives two lines of at most 42 characters.
    original = [
        {"start": 0, "end": 5,
         "text": "Please check that you have the final numbers from our last meeting on Friday."},
        {"start": 6, "end": 8, "text": "Check the final numbers."},
    ]
    path.write_text(json_writer.write(original), encoding="utf-8")
    viewer = _open_viewer(path, "final numbers")
    assert viewer.filtered_indices == [0, 1]
    suggestion = viewer._qc_suggestion_for_cue(0)
    assert suggestion is not None
    assert viewer._apply_cue_line_break(0, suggestion)
    viewer._undo_edit()
    assert viewer.filtered_indices == [0, 1]
    viewer._redo_edit()
    monkeypatch.setattr(tv, "notify", lambda *_: None)
    viewer._save_changes()
    assert not viewer._dirty
    assert "final\nnumbers" in json.loads(path.read_bytes())[0]["text"]
    return _open_viewer(path)


def test_replace_all_corrects_the_wrapped_occurrence_too(wrapped, monkeypatch):
    viewer = wrapped
    dialog = tv.FindReplaceDialog.__new__(tv.FindReplaceDialog)
    dialog.viewer = viewer
    dialog.find_var = SimpleNamespace(get=lambda: "final numbers")
    dialog.replace_var = SimpleNamespace(get=lambda: "totals")
    dialog.case_var = SimpleNamespace(get=lambda: False)
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **kw: None)
    dialog.replace_all()
    viewer._save_changes()
    with open(viewer.json_path, encoding="utf-8") as stream:
        saved = json.load(stream)
    assert [cue["text"] for cue in saved] == [
        "Please check that you have the totals from our last meeting on Friday.", "Check the totals."
    ]


@pytest.mark.parametrize("separator", ["\r\n", "\n", "\r"])
def test_find_then_replace_uses_original_offsets_and_keeps_other_breaks(separator):
    dialog = tv.FindReplaceDialog.__new__(tv.FindReplaceDialog)
    text = "Intro\r\nStra\u00dfe" + separator + "Zwei.\r\nSTRASSE Zwei."
    cues = [{"text": text}]

    def apply_edit(index, new_text, _label, *, manual):
        assert not manual
        cues[index]["text"] = new_text
        return True

    dialog.viewer = SimpleNamespace(segments=cues, _apply_cue_text=Mock(return_value=False))
    dialog._reveal = lambda idx: None
    dialog.find_var = SimpleNamespace(get=lambda: "STRASSE Zwei")
    dialog.replace_var = SimpleNamespace(get=lambda: "Replaced")
    dialog.case_var = SimpleNamespace(get=lambda: False)
    dialog._forget_match()
    assert dialog.find_next()
    assert dialog.last_match_pos == len("Intro\r\n")
    dialog.replace_current()
    assert cues[0]["text"] == text
    assert dialog.last_match_pos == len("Intro\r\n")
    dialog.viewer._apply_cue_text = apply_edit
    dialog.replace_current()
    assert cues[0]["text"] == "Intro\r\nReplaced.\r\nSTRASSE Zwei."
    assert dialog.last_match_pos == cues[0]["text"].index("STRASSE")


def test_wrapped_replace_folds_spelling_and_does_not_reflow_other_text():
    replace = tv.FindReplaceDialog._safe_replace
    text = "a\r\n\u0643\u064e\r\n\u06f2\n\u06a9 2\rz"
    assert replace(text, "\u06a9 2", "x", False) == "a\r\nx\nx\rz"
    assert replace(text, "\u06a9 2", "x", True) == "a\r\n\u0643\u064e\r\n\u06f2\nx\rz"
    assert replace("a\r\nb a b", "a b", "x", True) == "a\r\nb x"
    assert replace("a\r\nb a b", "a\r\nb", "x", False) == "x x"
    assert replace("a\r\nb a b", "a\r\nb", "x", True) == "x a b"


@pytest.mark.parametrize("all_matches", [True, False])
@pytest.mark.parametrize(("needle", "replacement", "expected"), [
    ("行く", "帰る", "北駅\nに帰る"),
    ("北", "南西", "南西駅\nに行く"),
    ("駅に", "口へ", "北口へ行く"),
    ("駅\r\nに", "側へ", "北側へ行く"),
])
def test_replace_preserves_unmatched_zero_space_wraps(
    tmp_path, monkeypatch, all_matches, needle, replacement, expected,
):
    from core.writers import srt, txt

    path = tmp_path / "wrapped.json"
    cue = {"text": "北駅に行く", "start": 0, "end": 4}
    wrapped = subtitle_qc.apply_line_break([cue], 0, ("北駅", "に行く"))
    path.write_text(json_writer.write(wrapped), encoding="utf-8")
    dialog = tv.FindReplaceDialog.__new__(tv.FindReplaceDialog)
    dialog.viewer = _open_viewer(path)
    dialog.find_var = SimpleNamespace(get=lambda: needle)
    dialog.replace_var = SimpleNamespace(get=lambda: replacement)
    dialog.case_var = SimpleNamespace(get=lambda: False)
    dialog._reveal = lambda idx: None
    dialog._forget_match()
    monkeypatch.setattr(tv.messagebox, "showinfo", lambda *a, **k: None)
    monkeypatch.setattr(tv, "notify", lambda *a: None)
    if all_matches:
        dialog.replace_all()
    else:
        assert dialog.find_next()
        dialog.replace_current()
    dialog.viewer._save_changes()
    saved = json.loads(path.read_bytes())
    assert saved[0]["text"] == expected
    assert expected in srt.write(saved)
    assert txt.write(saved).strip() == expected.replace("\n", "")
    assert not list(tv._segment_matches(wrapped[0], "駅に", 0, True))
