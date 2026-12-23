"""A disclosure: one clickable header line ("▸ More options") that shows or hides a body.

Generic, so a tab can hide its rarely used options behind it (the Transcribe tab first; the
Download tab is next). The open/closed state lives in a config key the caller names, so it
survives a restart; the caller saves the config when ``on_toggle`` runs.

Keyboard: the header takes focus with Tab and toggles on Return, space or a click; while it
has the focus its text is underlined, since a ``ttk.Label`` draws no focus ring of its own.
Unlike ``app.widgets.tooltip.collapsible_section`` (a muted header for a Settings section),
this one is a widget with state, made for the main tabs.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from app.i18n import with_mark
from app.theme import fonts, tokens

CLOSED_MARK = "▸"
OPEN_MARK = "▾"


class Disclosure(ttk.Frame):
    """``Disclosure(parent, title, config=cfg, key="x_open")``; build the content with
    ``.body`` as its parent. ``config[key]`` (missing = closed) is read once at build and
    written on every toggle, then ``on_toggle`` runs. ``config`` may be a function that
    returns the dict, for an owner that replaces its config dict (App.app_config after a
    reload): the toggle then writes into the current one."""

    def __init__(
        self,
        parent: tk.Misc,
        title: str,
        *,
        config: "dict[str, Any] | Callable[[], dict[str, Any]]",
        key: str,
        on_toggle: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._config = config
        self._key = key
        self._on_toggle = on_toggle
        self._open = bool(self._current_config().get(key, False))
        self.header = ttk.Label(
            self, foreground=tokens.themed(tokens.LINK),
        )
        self.header.pack(anchor="w")
        self.body = ttk.Frame(self)
        make_link(self.header, self.toggle)
        self._render()

    def _current_config(self) -> dict[str, Any]:
        return self._config() if callable(self._config) else self._config

    @property
    def is_open(self) -> bool:
        return self._open

    def set_open(self, open_: bool, *, remember: bool = True) -> None:
        """Show or hide the body, record the state in the config and run ``on_toggle``
        (only when the state changed). ``remember=False`` shows or hides it for this
        session only: the config is left alone and ``on_toggle`` does not run (the
        Download tab opens itself when a time range is set, which is not a preference)."""
        open_ = bool(open_)
        if open_ == self._open:
            return
        self._open = open_
        self._render()
        if not remember:
            return
        self._current_config()[self._key] = open_
        if self._on_toggle is not None:
            self._on_toggle()

    def toggle(self) -> None:
        self.set_open(not self._open)

    def _render(self) -> None:
        self.header.configure(text=with_mark(OPEN_MARK if self._open else CLOSED_MARK, self._title))
        if self._open:
            self.body.pack(fill="x", pady=(6, 0))
        else:
            self.body.pack_forget()


def make_link(label: ttk.Label, action: Callable[[], object], role: fonts.Role = "body") -> ttk.Label:
    """Run ``action`` when ``label`` is clicked, or on Enter / Space while it has the focus
    (Tab reaches it; underlined then, ``fonts.link_font``)."""

    def activate(_event: object = None) -> str:
        action()
        return "break"

    label.configure(cursor="hand2", takefocus=True)
    for sequence in ("<Button-1>", "<Return>", "<KP_Enter>", "<space>"):
        label.bind(sequence, activate)
    fonts.link_font(label, role)
    return label
