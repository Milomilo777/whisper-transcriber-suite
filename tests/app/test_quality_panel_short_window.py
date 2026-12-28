"""The Subtitle Quality buttons stay visible when the viewer is short (real Tk geometry)."""
from types import SimpleNamespace
import tkinter as tk
from tkinter import ttk

from app.dialogs import transcript_viewer as tv


def test_apply_break_buttons_stay_inside_a_short_panel():
    root = tk.Tk()
    root.geometry("+-4000+-4000")  # mapped (real geometry) but off screen
    try:
        viewer = SimpleNamespace(_refresh_quality=lambda: None, _on_qc_select=lambda event: None)
        parent = ttk.Frame(root, width=360, height=380)
        parent.pack_propagate(False)
        parent.pack()
        tv.TranscriptViewer._build_quality_panel(viewer, parent)
        viewer._qc_preview_var.set("Suggested break:\nThe quick brown fox jumps\nover the lazy dog")
        viewer._qc_detail_var.set("Cue 12: line too long (52 characters, limit 42).")
        root.update()
        bottom = parent.winfo_height()
        for button in (viewer._qc_apply_break_btn, viewer._qc_more_btn):
            row = button.master
            assert row.winfo_ismapped() or row.winfo_y() >= 0
            assert row.winfo_y() + row.winfo_height() <= bottom, "Apply buttons pushed out of the panel"
            assert row.winfo_height() > 0
        assert viewer._qc_more_btn.winfo_ismapped()
        assert viewer._qc_bulk.entrycget(0, "label") == "Apply all line breaks"
        assert viewer._qc_bulk.entrycget(1, "label") == "Split long subtitles"
        assert viewer._qc_bulk.entrycget(0, "state") == "disabled"
        assert viewer._qc_bulk.entrycget(1, "state") == "normal"
        # The findings list gives up the room, not the buttons.
        assert viewer._qc_tree.master.winfo_y() < viewer._qc_apply_break_btn.master.winfo_y()
    finally:
        root.destroy()
