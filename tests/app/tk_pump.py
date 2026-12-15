"""Pump Tk events in tests without hanging on macOS.

With a withdrawn root window, Tk's ``update()`` enters Cocoa's blocking window loop when a
transient dialog with a scrolling body is never mapped; pumping only timer and idle events avoids it.
"""
from __future__ import annotations

import sys
import tkinter as tk


def pump(root: tk.Misc, *, max_steps: int = 64) -> None:
    """Process pending Tk events; on macOS pump only timer and idle events, elsewhere call ``update()``."""
    if sys.platform != "darwin":
        root.update()
        return
    import _tkinter

    flags = _tkinter.TIMER_EVENTS | _tkinter.IDLE_EVENTS | _tkinter.DONT_WAIT
    for _ in range(max_steps):
        if not root.tk.dooneevent(flags):
            break
    root.update_idletasks()
