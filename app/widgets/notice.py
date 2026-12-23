"""Quiet notices: short, non-blocking messages that replace pure-information message boxes.

A notice appears along the bottom edge of a window, hides itself after a few seconds, stays
while the mouse is over it and never takes the keyboard focus. Use it only for text that needs
no decision ("saved", "copied", "nothing found"); questions, errors that need action, consent and
data-loss warnings stay dialogs.

``notify(widget, text)`` is the one entry point. Each top-level window gets its own
``NoticeHost`` the first time it is asked, so a transcript viewer shows its notices in its own
window. The notice is laid out with ``place`` over the bottom edge, so it works with any layout
manager the window already uses; a window with controls there gives it a row of its own with
``dock_notices``. A new "info" or "success" notice takes the place of the one on
screen, because the newest result is the one the person is waiting for. A warning neither replaces
a notice nor is replaced: it waits its turn, and what comes while it shows waits too. At most
``MAX_QUEUE`` notices are held, and of several waiting results only the newest is kept.

Keyboard: ``Ctrl+.`` dismisses the notice on screen from anywhere in the window; Tab reaches the
close button (Enter/Space/Escape close it there). Escape alone is not bound on the window,
because windows already use it for "cancel" and "close".
"""
from __future__ import annotations

import logging
import sys
import tkinter as tk
from collections import deque
from tkinter import ttk
from typing import Any, Deque, Literal

from app import rtl_layout
from app.i18n import plain
from app.widgets.wheel import pointer_inside
from app.theme import tokens

logger = logging.getLogger(__name__)

MAX_QUEUE = 3
BASE_MS = 4000
PER_CHAR_MS = 40
MAX_MS = 9000
LEAVE_GRACE_MS = 1500  # how long a notice lingers after the pointer leaves it
REPAINT_MS = 60  # macOS: re-place a new notice this long after showing it
DISMISS_SEQUENCE = "<Control-period>"

Kind = Literal["info", "success", "warning"]
_ACCENT = {
    "info": tokens.LINK,
    "success": tokens.SUCCESS_TEXT,
    "warning": tokens.WARNING_TEXT,
}
_HOST_ATTR = "_wts_notice_host"
_DOCK_ATTR = "_wts_notice_dock"
_WRAP_MIN = 220


def duration_ms(text: str) -> int:
    """How long a notice stays: a few seconds, a little longer for longer text."""
    return min(MAX_MS, BASE_MS + PER_CHAR_MS * len(text))


def dock_notices(window: tk.Misc, manager: Literal["pack", "grid"], **options: Any) -> None:
    """Show the notices of ``window`` in its layout (``pack`` / ``grid`` with these options, ``in_``
    included) instead of over its bottom edge, so that they cover nothing."""
    setattr(window, _DOCK_ATTR, (manager, options))


class NoticeHost:
    """The notice area of one top-level window."""

    def __init__(self, window: tk.Misc) -> None:
        self.window = window
        self.pending: Deque[tuple[str, Kind]] = deque()
        self.current: tuple[str, Kind] | None = None
        self._after_id: str | None = None
        self._repaint_id: str | None = None
        self._hovered = False
        self._expired_while_hovered = False

        turned = rtl_layout.mirrored(window)  # already, so the strip has to be turned round here
        self.frame = ttk.Frame(window, padding=(8, 0, 0, 0) if turned else (0, 0, 8, 0))
        self._accent = tk.Frame(self.frame, width=4, bg=tokens.themed(_ACCENT["info"]))
        self._accent.pack(side="left", fill="y")
        ttk.Separator(self.frame, orient="horizontal").place(x=0, y=0, relwidth=1)
        self._text = tk.StringVar(master=self.frame, value="")
        self.label = ttk.Label(self.frame, textvariable=self._text, anchor="w", justify="left")
        self.label.pack(side="left", fill="x", expand=True, padx=(tokens.SPACE_SM, tokens.SPACE_SM),
                        pady=tokens.SPACE_SM)
        self.close_button = ttk.Button(self.frame, text="×", width=3, command=self.dismiss,
                                       takefocus=True)
        self.close_button.pack(side="right", pady=tokens.SPACE_XS)
        self.frame.bind("<Configure>", self._rewrap, add="+")
        for widget in (self.frame, self.label, self._accent, self.close_button):
            widget.bind("<Enter>", self._on_enter, add="+")
            widget.bind("<Leave>", self._on_leave, add="+")
        for sequence in ("<Escape>", "<Return>", "<KP_Enter>"):
            self.close_button.bind(sequence, self._on_escape, add="+")
        window.bind(DISMISS_SEQUENCE, self._on_dismiss_key, add="+")
        if turned:
            rtl_layout.mirror_tree(self.frame)
        # Tk deletes a destroyed window's commands but keeps its after()
        # events: a pending timer would fire into a deleted command.
        self.frame.bind("<Destroy>", self._on_destroy, add="+")

    # ------------------------------------------------------------------ state
    @property
    def visible(self) -> bool:
        return self.current is not None

    @property
    def queued(self) -> int:
        """Notices held: the one on screen plus those waiting."""
        return len(self.pending) + (1 if self.current is not None else 0)

    def post(self, text: str, kind: Kind = "info") -> None:
        text = " ".join(text.split())
        if not text:
            return
        if kind not in _ACCENT:
            kind = "info"
        if self.current is None or (
                "warning" not in (kind, self.current[1]) and self.current != (text, kind)):
            self._cancel_timer()
            self._show((text, kind))
            return
        if self.current == (text, kind):
            # the same message again: one notice, but it stays a little longer and on top
            self.frame.lift()
            if not self._hovered:
                self._arm_timer(duration_ms(text))
            return
        if (text, kind) in self.pending:
            return
        if kind != "warning":
            for waiting in [item for item in self.pending if item[1] != "warning"]:
                self.pending.remove(waiting)
        while self.queued >= MAX_QUEUE:
            self.pending.popleft()
        self.pending.append((text, kind))

    def discard(self, text: str, kind: Kind) -> None:
        """Withdraw one message using the same identity as post's duplicate check."""
        item: tuple[str, Kind] = (" ".join(text.split()), kind)
        if item in self.pending:
            self.pending.remove(item)
        if self.current == item:
            self.dismiss()

    def dismiss(self) -> None:
        """Close the notice on screen and show the next waiting one, if any."""
        self._cancel_timer()
        self.current = None
        self._hovered = False
        self._expired_while_hovered = False
        if self.pending:
            self._show(self.pending.popleft())
        else:
            try:
                # Unmapping leaves keyboard focus on the hidden close button.
                # Only return our own focus; never take it from another widget.
                if str(self.window.tk.call("focus")) == str(self.close_button):
                    self.window.focus_set()
            except tk.TclError:
                pass  # the window may already be closing
            self._take_away()

    # ---------------------------------------------------------------- display
    def _show(self, item: tuple[str, Kind]) -> None:
        text, kind = item
        self.current = item
        self._text.set(text)
        self._accent.configure(bg=tokens.themed(_ACCENT[kind]))
        self._expired_while_hovered = False
        self._put()
        self._arm_timer(duration_ms(text))
        if sys.platform == "darwin":
            # Tk/aqua often leaves a freshly placed frame as a blank strip until
            # something repaints it; placing it again once it is mapped does.
            self._cancel_repaint()
            self._repaint_id = self.window.after(REPAINT_MS, self._repaint)

    def _put(self) -> None:
        manager, options = getattr(self.window, _DOCK_ATTR, None) or (
            "place", {"relx": 0.0, "rely": 1.0, "anchor": "sw", "relwidth": 1.0})
        getattr(self.frame, manager)(**options)
        self.frame.lift()  # above its siblings; lifting never moves the keyboard focus

    def _take_away(self) -> None:
        manager, _options = getattr(self.window, _DOCK_ATTR, None) or ("place", {})
        getattr(self.frame, f"{manager}_forget")()

    def _repaint(self) -> None:
        self._repaint_id = None
        if self.current is None:
            return
        self._take_away()
        self._put()
        self.frame.update_idletasks()

    def _cancel_repaint(self) -> None:
        if self._repaint_id is not None:
            try:
                self.window.after_cancel(self._repaint_id)
            except tk.TclError:
                logger.debug("notice repaint already gone", exc_info=True)
            self._repaint_id = None

    def _rewrap(self, event: "tk.Event[tk.Misc]") -> None:
        room = int(event.width) - self.close_button.winfo_reqwidth() - 40
        self.label.configure(wraplength=rtl_layout.wrap_width(max(_WRAP_MIN, room)))

    # ------------------------------------------------------------------ timer
    def _arm_timer(self, ms: int) -> None:
        self._cancel_timer()
        self._after_id = self.window.after(ms, self._on_timeout)

    def _cancel_timer(self) -> None:
        if self._after_id is not None:
            try:
                self.window.after_cancel(self._after_id)
            except tk.TclError:
                logger.debug("notice timer already gone", exc_info=True)
            self._after_id = None

    def _on_destroy(self, event: "tk.Event[tk.Misc]") -> None:
        if event.widget is self.frame:
            self._cancel_timer()
            self._cancel_repaint()

    def _on_timeout(self) -> None:
        self._after_id = None
        if self._hovered:
            self._expired_while_hovered = True  # hide as soon as the pointer leaves
            return
        self.dismiss()

    # --------------------------------------------------------- pointer + keys
    def _on_enter(self, *_args: object) -> None:
        self._hovered = True
        self._cancel_timer()

    def _on_leave(self, *_args: object) -> None:
        # <Leave> also fires when the pointer moves between the notice's own
        # children. The shared pointer_inside() (app/widgets/wheel.py, lifted
        # from this very check) keeps the hover while the pointer is still
        # inside the frame.
        if pointer_inside(self.frame):
            return
        self._hovered = False
        if self.current is None:
            return
        if self._expired_while_hovered:
            self.dismiss()
        elif self._after_id is None:
            self._arm_timer(LEAVE_GRACE_MS)

    def _on_escape(self, *_args: object) -> str | None:
        return self._on_dismiss_key()

    def _on_dismiss_key(self, *_args: object) -> str | None:
        if self.current is None:
            return None  # nothing to dismiss: let the window handle the key as before
        self.dismiss()
        return "break"


def host_for(widget: tk.Misc) -> NoticeHost:
    """The ``NoticeHost`` of the top-level window that holds ``widget`` (made on first use)."""
    window = widget.winfo_toplevel()
    host = getattr(window, _HOST_ATTR, None)
    if host is None:
        host = NoticeHost(window)
        setattr(window, _HOST_ATTR, host)
    return host


def discard_notice(widget: tk.Misc, text: str, kind: Kind) -> None:
    """Withdraw a notice in this window without creating a host on first success."""
    try:
        host = getattr(widget.winfo_toplevel(), _HOST_ATTR, None)
        if host is not None:
            host.discard(text, kind)
    except tk.TclError:
        logger.debug("notice window already closing", exc_info=True)


def notify(widget: tk.Misc, text: str, kind: Kind = "info") -> None:
    """Show ``text`` as a quiet notice in the window that holds ``widget``.

    Never raises for a window that is already being destroyed (the notice is simply lost, and
    the line goes to the log so the message is not silently dropped).
    """
    try:
        host_for(widget).post(text, kind)
    except tk.TclError:
        logger.info("notice not shown (window closing): %s", plain(str(text)))
