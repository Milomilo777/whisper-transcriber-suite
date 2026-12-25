"""Pump Tk events in tests without hanging on macOS.

With a withdrawn root window, Tk's ``update()`` enters Cocoa's blocking window loop when a
transient dialog with a scrolling body is never mapped; pumping only timer and idle events avoids it.
"""
from __future__ import annotations

import sys
import time
import tkinter as tk
from typing import Any

from tests.timing import HANG_TIMEOUT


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


def wait_for_scan(root: tk.Misc, app: Any) -> None:
    """Pump until the Live tab's device scan, which runs beside the window, has filled the lists."""
    deadline = time.monotonic() + HANG_TIMEOUT
    while app._live_scanning:
        assert time.monotonic() < deadline, "the device scan did not end"
        pump(root)
        time.sleep(0.01)
