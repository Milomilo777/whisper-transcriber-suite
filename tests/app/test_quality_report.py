from unittest.mock import Mock
from app.dialogs import transcript_viewer as tv


def test_visible_report(tmp_path, monkeypatch):
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v.segments = [dict(start=i, text="SENTINEL C:/private") for i in range(5000)]
    v.segments[0]["start"] = float("nan")
    v._qc_issues = [tv.subtitle_qc.QcIssue(i//2, "too_short" if i%2 else "too_long", "warning",
                    "SENTINEL", .5, 1) for i in range(10000)]
    v._qc_tree = Mock()
    v._qc_tree.get_children.return_value = tuple(map(str, range(9999, 0, -2)))
    v._qc_language_var = v._qc_limits_var = Mock()
    v._qc_language_var.get.return_value = "English"
    path = tmp_path / "گزارش.txt"
    ask = Mock(return_value=str(path))
    monkeypatch.setattr(tv.filedialog, "asksaveasfilename", ask)
    monkeypatch.setattr(tv, "show_error", Mock())
    monkeypatch.setattr(tv, "notify", Mock())
    v._save_quality()
    body = path.read_text(encoding="utf-8")
    assert "SENTINEL" not in body and "private" not in body and "nan" not in body
    assert [int(line.split()[0]) for line in body.splitlines()[2:]] == list(range(5000, 0, -1))
    path.write_bytes(b"old")
    v._save_quality()
    assert path.read_bytes() == b"old"
    ask.return_value = ""
    v._save_quality()
    ask.side_effect = lambda **kw: setattr(v._qc_tree.get_children, "return_value", ()) or str(path)
    v._save_quality()
    tv.notify.assert_called_once()
    tv.show_error.assert_called_once()
    v._qc_tree.get_children.return_value = ("1",)
    ask.side_effect = None
    ask.return_value = str(tmp_path / "disk.txt")
    monkeypatch.setattr(tv.viewer_exports, "write_atomically", Mock(side_effect=OSError("disk full")))
    v._save_quality()
    assert tv.show_error.call_count == 2
    tv.notify.assert_called_once()
    ask.side_effect = lambda **kw: setattr(v, "segments", []) or str(path)
    v._save_quality()
    assert tv.show_error.call_count == 2
