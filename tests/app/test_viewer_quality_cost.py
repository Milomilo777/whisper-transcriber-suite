"""Opening a long transcript should not build the hidden quality report."""
import json
import tkinter as tk

from app.dialogs import transcript_viewer as tv


def test_large_viewer_checks_latest_text_when_quality_is_requested(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, ""))
    cues = [{"start": i, "end": i + 1, "text": str(i)} for i in range(1000)]
    path = tmp_path / "timed.json"
    path.write_text(json.dumps(cues), encoding="utf-8")
    root = tk.Tk()
    try:
        viewer = tv.TranscriptViewer(root, str(path))
        root.update()
        assert viewer._qc_pending and viewer._qc_snapshot is None
        assert len(viewer.tree.get_children()) == len(cues)
        viewer._apply_edit([*cues[:-1], dict(cues[-1], text="second version")], "Edit")
        assert viewer._qc_snapshot is None
        viewer._qc_suggestion_for_cue(999)
        assert viewer._qc_snapshot[1][-1]["text"] == "second version"
        viewer._undo_edit()
        assert viewer._qc_pending
        notebook = viewer._right_notebook
        notebook.select(viewer._qc_tree.master.master)
        root.update()
        assert viewer._qc_tree.winfo_ismapped()
        assert not viewer._qc_pending and viewer._qc_snapshot[1][-1]["text"] == "999"
        viewer._apply_edit([*cues[:-1], dict(cues[-1], start=997)], "Overlap")
        assert any(issue.code == "overlap" and issue.index == 999 for issue in viewer._qc_issues)
    finally:
        root.destroy()


def test_quality_finding_translates_before_display(monkeypatch):
    cues = [{"start": 0, "end": 1, "text": "می‌روم " * 12}]
    issue = next(i for i in tv.subtitle_qc.check_segments(cues) if i.code == "line_too_long")
    monkeypatch.setattr(tv, "_", lambda key, **kw: "ترجمه " + key.format(**kw))
    assert tv._quality_message(issue).startswith("ترجمه ")
    assert str(issue.value) in tv._quality_message(issue)
    assert tv._quality_message(tv.dataclasses.replace(issue, code="future")) == issue.message

def test_quality_panel_translates_finding(tmp_path, monkeypatch):
    monkeypatch.setenv("WTS_PROFILE_DIR", str(tmp_path))
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, ""))
    path = tmp_path / "گفتار.json"
    path.write_text(json.dumps([{"start": 0, "end": 1, "text": "می‌روم " * 12}]), encoding="utf-8")
    root = tk.Tk()
    try:
        viewer = tv.TranscriptViewer(root, str(path))
        monkeypatch.setattr(tv, "_", lambda key, **kw: "ترجمه " + key.format(**kw))
        viewer._qc_snapshot = None
        viewer._refresh_quality()
        assert viewer._qc_tree.get_children()
        for row in viewer._qc_tree.get_children():
            assert viewer._qc_tree.item(row, "values")[-1].startswith("ترجمه ")
    finally:
        root.destroy()
