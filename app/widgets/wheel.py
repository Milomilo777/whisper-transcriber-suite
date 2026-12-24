"""Mouse-wheel binding that lives only while the pointer is inside a subtree.

``<Leave>`` fires on a widget with detail ``Inferior`` when the pointer
moves onto one of the widget's OWN children, and between siblings inside
the subtree — a leave handler that unconditionally ``unbind_all`` kills
the wheel exactly over the content, the place the pointer usually is.
``app/widgets/notice.py`` pioneered the ``winfo_containing`` guard for
hover; this module is the same idea for scrolling panels.
"""
from __future__ import annotations

import sys
import tkinter as tk
from typing import Any, Callable

_SEQUENCES = ("<MouseWheel>", "<Button-4>", "<Button-5>")


class WheelSteps:
    """Scroll units of each wheel event for one scrolled area; positive is down.

    Windows reports 120 per notch, and less than that per event from precision
    touchpads and high-resolution wheels: the parts add up until they make a
    unit. macOS reports units already; X11 sends one Button-4/5 per notch.
    """

    def __init__(self) -> None:
        self._rest = 0

    def __call__(self, event: "tk.Event[Any]") -> int:
        num = getattr(event, "num", None)
        if num in (4, 5, 8, 9):  # Tk 9 reports <Button-4> and <Button-5> as 8 and 9
            return -1 if num in (4, 8) else 1
        notch = 1 if sys.platform == "darwin" else 120
        delta = -int(event.delta)
        if delta * self._rest < 0:
            self._rest = 0  # turned round: the old part must not delay the new way
        self._rest += delta
        steps = int(self._rest / notch)  # toward zero, in both directions
        self._rest -= steps * notch
        return steps


def pointer_inside(widget: tk.Misc) -> bool:
    """True when the pointer is over *widget* or one of its descendants."""
    try:
        x, y = widget.winfo_pointerxy()
        under = widget.winfo_containing(x, y)
    except (tk.TclError, KeyError):  # KeyError: over a window of Tk itself, such as an open list
        return False
    path = str(widget)
    found = str(under) if under is not None else ""
    return found == path or found.startswith(path + ".")


def bind_wheel_while_inside(
    canvas: tk.Canvas,
    scroll: Callable[["tk.Event[Any]"], None],
    *anchors: tk.Misc,
) -> None:
    """``bind_all`` the wheel sequences while the pointer is inside *canvas*.

    *scroll* receives every wheel event (all three sequences); it turns them
    into scroll units with its own :class:`WheelSteps`. *anchors* are
    additional widgets (the scrolled content frame and its like) whose
    ``<Enter>``/``<Leave>`` crossings must not drop the binding; the guard
    always tests the *canvas* subtree, which contains them.
    """
    # Tkinter registers a fresh Python command on each bind_all and
    # unbind_all only removes its script. Reuse one script per panel.
    def scroll_page(event: "tk.Event[Any]") -> None:
        if ".popdown" not in str(event.widget):  # an open list of a Combobox scrolls by itself
            scroll(event)

    canvas.bind("<<PanelWheel>>", scroll_page)
    script = canvas.bind("<<PanelWheel>>")

    def enter(_e: Any) -> None:
        for seq in _SEQUENCES:
            canvas.tk.call("bind", "all", seq, script)

    def release(_e: Any) -> None:
        for seq in _SEQUENCES:
            if canvas.bind_all(seq) == script:
                canvas.unbind_all(seq)

    def leave(_e: Any) -> None:
        # A Leave onto a child of the subtree (detail Inferior) or between
        # its siblings is not leaving: keep the wheel until the pointer is
        # truly outside the canvas.
        if pointer_inside(canvas):
            return
        release(_e)

    canvas.bind("<Destroy>", release, add="+")
    for widget in (canvas, *anchors):
        widget.bind("<Enter>", enter)
        widget.bind("<Leave>", leave)
