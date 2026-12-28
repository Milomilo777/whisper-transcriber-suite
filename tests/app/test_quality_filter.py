from unittest.mock import Mock
from app.dialogs import transcript_viewer as tv


def test_visible_ids_and_bulk(monkeypatch):
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v._qc_issues = [tv.subtitle_qc.QcIssue(i, "line_too_long" if i % 2 else "reading_speed",
                    "warning", "", 45, 42, ("one", "two")) for i in range(10000)]
    v._qc_save_index = 5
    v._qc_code = "line_too_long"
    v._qc_tree = Mock()
    v._qc_tree.selection.return_value = ("3",)
    v._qc_tree.get_children.return_value = ()
    for name in ("filter", "detail_var", "preview_var", "apply_break_btn", "bulk"):
        setattr(v, "_qc_" + name, Mock())
    monkeypatch.setattr(tv.subtitle_qc, "check_segments", Mock(side_effect=AssertionError))
    v._render_quality(v._quality_key())
    assert [c.kwargs["iid"] for c in v._qc_tree.insert.call_args_list] == list(map(str, range(1, 10000, 2)))
    v._qc_tree.selection_set.assert_called_with("3")
    assert [x.index for x in v._visible_quality()] == list(range(1, 10000, 2))
    v._qc_issues = v._qc_issues[:1]
    v._qc_tree.selection.return_value = ()
    v._render_quality(v._quality_key())
    assert v._qc_code is None
    v._qc_filter.pack_forget.assert_called()


def test_restored_selection_expires():
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v._qc_issues = [tv.subtitle_qc.QcIssue(0, "empty_text", "warning", "", None, None)]
    v._qc_code = None
    v._qc_save_index = 5
    for name in ("tree", "filter", "detail_var", "preview_var", "apply_break_btn", "bulk"):
        setattr(v, "_qc_" + name, Mock())
    v._qc_tree.get_children.return_value = ()
    v._render_quality((0, "empty_text"))
    assert v._qc_restored == "0"
    v._qc_tree.after_idle.call_args.args[0]()
    assert v._qc_restored is None

def test_count_uses_one_embedding(monkeypatch):
    from app import i18n
    import sys

    monkeypatch.setattr(i18n, "_STATE", i18n._STATE)
    monkeypatch.setattr(i18n, "RTL_PLATFORMS", (sys.platform,))
    monkeypatch.setattr(i18n.rtl_shaping, "applies", lambda: False)
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v._qc_issues = [tv.subtitle_qc.QcIssue(i, code, "warning", "", 45, 42)
                    for i, code in enumerate(("line_too_long", "reading_speed"))]
    v._qc_code = None
    v._qc_save_index = 5
    for name in ("tree", "filter", "detail_var", "preview_var", "apply_break_btn", "bulk"):
        setattr(v, "_qc_" + name, Mock())
    v._qc_tree.get_children.return_value = ()
    for code in ("en", "fa", "ar", "he"):
        i18n.set_language(code)
        v._render_quality()
        label = v._qc_filter.configure.call_args.kwargs["values"][1]
        assert label.count(i18n.RLE) == label.count(i18n.PDF) == int(code != "en")
        assert i18n.plain(label) == i18n.plain(i18n._("{type} ({count})", type=i18n._("Long line"), count=1))
        if code != "en":
            assert label.startswith(i18n.RLE) and label.endswith(i18n.PDF)
