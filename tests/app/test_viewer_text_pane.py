"""The transcript keeps its room in the viewer, whatever the panels beside it ask for."""
from __future__ import annotations

import json
import tkinter as tk
from tkinter import ttk

import pytest

from app import rtl_layout
from app.dialogs import transcript_viewer as tv


@pytest.mark.parametrize("right_to_left", [False, True])
@pytest.mark.parametrize("wanted", [None, 2000, 20000])
def test_a_wide_panel_leaves_the_transcript_its_room(tmp_path, monkeypatch, wanted, right_to_left) -> None:
    """A font measured three times too wide made the AI panel ask for 2006 pixels: no text was left."""
    try:
        root = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    root.app_config = {"viewer_reading_view": False}  # type: ignore[attr-defined]
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, "no player in this test"))
    monkeypatch.setattr(rtl_layout, "active", lambda: right_to_left)
    build = tv.TranscriptViewer._build_ai_panel

    def with_a_wide_font(self, parent) -> None:
        build(self, parent)
        if wanted:
            ttk.Frame(parent, width=wanted, height=1).pack()

    monkeypatch.setattr(tv.TranscriptViewer, "_build_ai_panel", with_a_wide_font)
    path = tmp_path / "talk.json"
    path.write_text(json.dumps([{"start": 0, "end": 3, "text": "One line."}]), encoding="utf-8")
    viewer = tv.TranscriptViewer(root, str(path))
    try:
        viewer.update()
        body = viewer.nametowidget(viewer.nametowidget(viewer.tree.winfo_parent()).winfo_parent())
        assert isinstance(body, ttk.PanedWindow)
        share = viewer.tree.winfo_width() / body.winfo_width()
        # The usual split is only corrected below a quarter; a corrected one is far above a third.
        assert (1 / 3 if wanted else 1 / 4) < share < 3 / 4
        assert viewer.tree.winfo_ismapped() and viewer._right_notebook.winfo_width() > body.winfo_width() / 4
        # The divider is still the user's: a narrow transcript stays as it was left.
        body.sashpos(0, body.winfo_width() - 100 if right_to_left else 100)
        viewer.update()
        assert viewer.tree.winfo_width() <= 100
    finally:
        viewer._dirty = False
        viewer._on_close()
        root.destroy()
