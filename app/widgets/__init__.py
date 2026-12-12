"""Shared Tk widget helpers."""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    import tkinter as tk


class WidgetResult:
    """Deliver one worker result even if the main callback queue is full.

    Create on the Tk thread. Only post() runs on the worker.
    """

    def __init__(self, widget: tk.Misc, post_to_main: Callable[[Callable[[], None]], None]) -> None:
        self._widget = widget
        self._host = widget.winfo_toplevel()
        self._post = post_to_main
        self._done = False
        self._ready: Callable[[], None] | None = None
        self._timer: str | None = self._host.after(500, self._poll)

    def post(self, callback: Callable[[], None]) -> None:
        self._ready = callback
        self._post(self._deliver)

    def cancel(self) -> None:
        self._done = True
        if self._timer is not None:
            self._host.after_cancel(self._timer)
            self._timer = None

    def _poll(self) -> None:
        self._timer = None
        if self._ready is None and self._widget.winfo_exists():
            self._timer = self._host.after(500, self._poll)
        else:
            self._deliver()

    def _deliver(self) -> None:
        callback, self._ready = self._ready, None
        if callback is not None and not self._done:
            self.cancel()
            if self._widget.winfo_exists():
                callback()
