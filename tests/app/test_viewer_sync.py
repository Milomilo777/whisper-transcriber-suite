"""Timing reference edits, from file selection through undo."""
import random
from unittest.mock import Mock

import pytest

from app.dialogs import transcript_viewer as tv


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    rng = random.Random(742)
    v = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    v._closing = v._dirty = False
    v._find_dialog = v._row_menu = v._active_segment_idx = None
    v._populate_listbox = lambda: None
    v._run_file_job = lambda work, name, done: (work(), done())
    v.segments = []
    start = 10
    for _ in range(30):
        end = start + rng.randint(1, 5)
        v.segments.append(dict(start=start, end=end, text="می‌روم", translation="我去",
                               words=[dict(word="می‌روم", start=start, end=end)]))
        start = end + rng.randint(1, 7)
    v.segments.reverse()
    path = tmp_path / "مرجع.srt"
    path.write_text(tv._render_sibling("srt", tv.segment_ops.shift(v.segments, -4.23)), encoding="utf8")
    monkeypatch.setattr(tv.filedialog, "askopenfilename", Mock(return_value=str(path)))
    monkeypatch.setattr(tv.messagebox, "askyesno", Mock(return_value=True))
    monkeypatch.setattr(tv, "notify", Mock())
    return v


def test_match_once_and_undo(viewer, monkeypatch):
    original = viewer.segments
    shift = Mock(wraps=tv.segment_ops.shift)
    monkeypatch.setattr(tv.segment_ops, "shift", shift)
    viewer._match_timing()
    tv.messagebox.askyesno.assert_called_once()
    assert "Shift 30 cues by -4.230 seconds?" in tv.messagebox.askyesno.call_args.args
    assert viewer.segments == shift._mock_wraps(original, -4.23)
    viewer._match_timing()
    tv.messagebox.askyesno.assert_called_once()
    shift.assert_called_once_with(original, -4.23)
    viewer._undo_edit()
    assert viewer.segments is original and not viewer._dirty


@pytest.mark.parametrize("when", ["picker", "worker", "confirm", "close", "cancel", "decline", "budget", "invalid"])
def test_discard_match(viewer, monkeypatch, when):
    original = viewer.segments
    shift = Mock(wraps=tv.segment_ops.shift)
    monkeypatch.setattr(tv.segment_ops, "shift", shift)
    if when == "picker":
        tv.filedialog.askopenfilename.return_value = ""
    if when == "confirm":
        def stale(*args, **kwargs):
            viewer.segments = original.copy()
            return True
        tv.messagebox.askyesno.side_effect = stale
    if when == "decline":
        tv.messagebox.askyesno.return_value = False
    if when == "budget":
        monkeypatch.setattr(tv.segment_ops.History, "_undo_bytes", staticmethod(lambda *a: 32 * 1024**2 + 1))
    if when == "invalid":
        tv.filedialog.askopenfilename.return_value += ".bad"

    def run(work, name, done):
        work()
        if when == "worker":
            viewer.segments = original.copy()
        if when == "close":
            viewer._closing = True
        if when == "cancel":
            viewer._match_timing()
        done()

    viewer._run_file_job = run
    viewer._match_timing()
    shift.assert_not_called()
    assert not viewer._dirty and viewer.segments == original
    assert tv.messagebox.askyesno.call_count == int(when in ("confirm", "decline"))


def test_menu_cancels_in_flight_match(viewer):
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    try:
        pending = []
        viewer._run_file_job = lambda work, name, done: pending.extend((work, done))
        viewer._build_quality_panel(root)
        menu = viewer._qc_bulk
        index = viewer._timing_index
        assert not viewer._qc_more_btn.instate(["disabled"])
        assert menu.entrycget(index, "label") == "Match timing to another subtitle file…"
        menu.invoke(index)
        assert menu.entrycget(index, "label") == "Cancel"
        menu.invoke(index)
        for step in pending:
            step()
        assert menu.entrycget(index, "label") == "Match timing to another subtitle file…"
        tv.messagebox.askyesno.assert_not_called()
    finally:
        root.destroy()

def test_unsafe_transform_does_not_blame_file(viewer, monkeypatch):
    from core import subtitle_sync
    monkeypatch.setattr(subtitle_sync, "fit", lambda *a, **kw: subtitle_sync.Fit(.96, -2))
    viewer.segments[0]["words"][0].update(start=42.012, end=42.013)
    viewer._match_timing()
    assert tv.notify.call_args.args[1] == "No reliable timing match. Nothing changed."
    assert not viewer._dirty
