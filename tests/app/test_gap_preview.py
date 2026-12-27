from unittest.mock import Mock
from core import subtitle_qc as qc
from app.dialogs import transcript_viewer as tv


def test_short_gaps():
    def plan(end=1, start=1, **kw):
        return qc.gap_repairs([dict(text="Hello", start=0, end=end, **kw),
                               dict(start=start, end=3, text="Next")], qc.QcLimits())[0]
    assert plan() == plan(.918) == {0: .917}
    assert plan(.916, .916) == {0: .833}
    assert not plan(.917) and not plan(1.001) and not plan(.915, .915)
    assert not plan(float("nan")) and not plan(locked=True) and not plan(translation="")
    assert not plan(speaker="می‌گوید" * 4)
    for word, stop in [("Hello", .918), ("old", .5), ("Hello", float("nan"))]:
        assert not plan(words=[dict(word=word, start=0, end=stop)])
    assert plan(words=[dict(word="Hello", start=0, end=.917)])


def test_recheck_and_copy(monkeypatch):
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.segments = [dict(start=i, end=i+1, text="سلام") for i in range(3)]
    v.language = "en"
    v._qc_profiles = {}
    v._qc_language_var = Mock()
    v._apply_edit = Mock()
    v._refresh_quality = Mock()
    choose = Mock(return_value=[1])
    monkeypatch.setattr(tv, "_choose_gaps", choose)
    v._preview_gaps()
    rows = v._apply_edit.call_args.args[0]
    assert rows[0] is v.segments[0] and rows[1]["end"] == 1.917 and v.segments[1]["end"] == 2
    assert not qc.gap_repairs(rows, qc.QcLimits())[0].get(1)
    choose.return_value = []
    v._preview_gaps()
    choose.return_value = [0]
    v._qc_language_var.get.side_effect = ["en", "zh"]
    v._preview_gaps()
    v._apply_edit.assert_called_once()


def test_gap_roundtrip():
    rows = [dict(start=0, end=.917, text="One"), dict(start=1, end=2, text="Two")]
    assert not any(i.code == "gap_too_small" for i in qc.check_segments(rows))


def test_gap_revision_and_undo(monkeypatch):
    from tests.app.test_viewer_line_breaks import _make_viewer
    original = [dict(start=i, end=i+1, text="你好") for i in range(2)]
    v = _make_viewer(original)
    v._qc_profiles = {}
    v._qc_language_var = Mock()
    v._refresh_quality = Mock()
    monkeypatch.setattr(tv, "_choose_gaps", lambda *args: [0])
    v._preview_gaps()
    assert v.segments[0]["end"] == .917
    v._undo_edit()
    assert v.segments == original
    monkeypatch.setattr(tv, "_choose_gaps", lambda *args: setattr(v, "segments", original.copy()) or [0])
    v._preview_gaps()
    assert v.segments == original


def test_gap_picker_on_virtual_display():
    import os
    import pytest
    if not os.environ.get("DISPLAY"):
        pytest.skip("Needs a virtual display")
    root = tv.tk.Tk()
    try:
        def widgets(w):
            yield w
            for child in w.winfo_children():
                yield from widgets(child)

        def choose():
            dialog = next(w for w in widgets(root) if isinstance(w, tv.simpledialog.Dialog))
            dialog.tree.selection_set("1")
            dialog.ok()

        root.after(150, choose)
        root.after(4000, root.destroy)
        assert tv._choose_gaps(root, [{"end": 1}, {"end": 2}], {0: .917, 1: 1.917}, 3) == [1]
    finally:
        root.destroy()
