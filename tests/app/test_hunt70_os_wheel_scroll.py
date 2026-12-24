"""A precision touchpad scrolls the scrolled list: small wheel events add up."""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk
from typing import Iterator

import pytest

from app.widgets.tabs import capped_rows


@pytest.fixture
def root() -> Iterator[tk.Tk]:
    window = tk.Tk()
    try:
        yield window
    finally:
        window.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows wheel deltas")
def test_four_quarter_notches_scroll_one_row(root: tk.Tk) -> None:
    frame = ttk.Frame(root)
    frame.pack()

    def rows(parent: ttk.Frame) -> None:
        for number in range(20):
            ttk.Label(parent, text=f"file {number}").pack()

    capped_rows(frame, 20, rows)
    root.update()
    canvas = next(w for w in frame.winfo_children() if isinstance(w, tk.Canvas))
    start = canvas.canvasy(0)
    for _ in range(3):
        canvas.event_generate("<MouseWheel>", delta=-30)
    root.update()
    assert canvas.canvasy(0) == start, "a quarter notch moved a whole row"
    canvas.event_generate("<MouseWheel>", delta=-30)
    root.update()
    assert canvas.canvasy(0) > start
