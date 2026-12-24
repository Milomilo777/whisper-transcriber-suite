"""First start of the Store edition: what the usage statistics are, with their switch.

The window opens before an install id exists and before anything is sent
(``core.config.STATISTICS_NOTICE_DUE``). Its switch starts on. Only Continue is an answer;
closing the window, or Escape, answers nothing: statistics stay off and the window comes
back at the next start.
"""
from __future__ import annotations

import tkinter as tk
import webbrowser
from tkinter import ttk
from typing import Any, Callable

from app.dpi import place_over, px
from app.i18n import _
from app.theme import fonts, tokens


class StatisticsNotice(tk.Toplevel):
    """Modal; ``on_done`` gets the switch after Continue, None when the window is closed."""

    def __init__(self, master: Any, policy_url: str, *, on_done: Callable[[bool | None], None]) -> None:
        super().__init__(master)
        self._on_done = on_done
        self._policy_url = policy_url
        try:
            self._build(master)
        except Exception:
            self.destroy()  # no empty window behind: the caller goes on without an answer
            raise

    def _build(self, master: Any) -> None:
        self.title(_("Usage statistics"))
        self.transient(master)
        self.resizable(False, False)
        self.protocol("WM_DELETE_WINDOW", lambda: self._close(None))
        self.bind("<Escape>", lambda _e: self._close(None))
        body = ttk.Frame(self, padding=px(18))
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=_("Usage statistics"), font=fonts.font(body, "title")).pack(anchor="w")
        ttk.Label(body, wraplength=px(540), justify="left", text=_(
            "After each transcription, the app sends usage statistics to its developer to help "
            "improve it. Your recordings, their text and file names are not sent. You can turn "
            "this off here, or later in Help."
        )).pack(anchor="w", pady=(px(8), 0))
        for text in (
            _("What is sent: model, language, audio length, processing "
              "time, job status, word count, app version, OS name/version, "
              "CPU and memory size, and the two-letter country of the OS "
              "region setting; the payload never includes the file's name "
              "or folder, the computer name or an IP address"),
            _("Also a random install id made by the app; turning usage "
              "statistics off deletes it"),
            _("A failed model or video download sends only the kind of failure, "
              "the app version and the operating system"),
        ):
            ttk.Label(body, text=text, wraplength=px(540), justify="left",
                      foreground=tokens.themed(tokens.TEXT_MUTED)).pack(anchor="w", pady=(px(6), 0))
        self.policy_link = ttk.Label(
            body, text=_("Privacy policy"), cursor="hand2", takefocus=True,
            foreground=tokens.themed(tokens.LINK))
        fonts.link_font(self.policy_link, "body")
        self.policy_link.pack(anchor="w", pady=(px(10), 0))
        for event in ("<Button-1>", "<Return>", "<space>"):
            self.policy_link.bind(event, self._open_policy)
        self.switch_var = tk.BooleanVar(master=self, value=True)
        self.switch = ttk.Checkbutton(body, text=_("Usage statistics"), variable=self.switch_var)
        self.switch.pack(anchor="w", pady=(px(12), 0))
        self.continue_button = ttk.Button(
            body, text=_("Continue"), style="Accent.TButton", command=self._continue)
        self.continue_button.pack(anchor="e", pady=(px(14), 0))
        self.continue_button.bind("<Return>", lambda _e: self._continue())
        place_over(self, master)
        try:
            self.grab_set()
        except tk.TclError:
            pass  # a window that is not shown yet cannot take the grab
        self.continue_button.focus_set()

    def _open_policy(self, _event: object) -> str:
        webbrowser.open(self._policy_url)
        return "break"

    def _continue(self) -> None:
        self._close(bool(self.switch_var.get()))

    def _close(self, answer: bool | None) -> None:
        self.destroy()
        self._on_done(answer)
