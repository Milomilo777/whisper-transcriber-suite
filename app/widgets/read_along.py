"""An optional, non-modal reader for accepted segments from the file worker."""
from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import ttk
from typing import Any

from app import rtl_layout
from app.domain.draft_text import Cue, plain_text
from app.i18n import _
from app.theme import fonts, script_fonts, tokens
from app.widgets.notice import dock_notices, notify
from app.widgets.reading_text import ReadingText, begins_rtl


class DraftBox(ttk.Frame):
    def __init__(self, parent: tk.Misc, *, compact: bool = False):
        super().__init__(parent)
        self.compact = compact
        self.text = ReadingText(self, height=4 if compact else 20, width=1 if compact else 70,
                                wrap="word", font=fonts.font(self, "body"), state="disabled")
        self.text.tag_configure("clock", foreground=tokens.themed(tokens.TEXT_MUTED))
        scrollbar = ttk.Scrollbar(self, command=self.text.yview)
        scrollbar.pack(side="right", fill="y")
        self.text.on_scroll = scrollbar.set
        self.text.pack(fill="both", expand=True)
        self.count = 0
        self.lines: list[Cue] | None = None
        self.pending = False

    def sync(self, job: Any) -> None:
        lines = getattr(job, "draft_cues", None)
        if lines is self.lines and (not lines or self.count == len(lines)):
            return
        follow = self.text.yview()[1] >= 0.999
        self.text.configure(state="normal")
        try:
            if lines is not self.lines:
                self.text.clear_text()
                self.lines = lines
                self.count = 0
                follow = True
            if not lines:
                return
            start = self.text.index("end-1c")
            deadline = time.perf_counter() + .008
            for seconds, _, text in lines[self.count:self.count + 150]:
                if not self.compact:
                    mins, sec = divmod(int(seconds), 60)
                    stamp = f"{mins // 60:02}:{mins % 60:02}:{sec:02}  "
                    self.text.add_text(stamp, stamp, "clock")
                self.text.add_text(text + "\n", text + "\n", rtl=begins_rtl(text))
                self.count += 1
                if time.perf_counter() >= deadline:
                    break
            script_fonts.tag_script_lines(self.text, start, "end", language=getattr(job, "language", None))
            if follow:
                self.text.see("end")
        finally:
            self.text.configure(state="disabled")
        if self.count < len(lines) and not self.pending:
            self.pending = True

            def more() -> None:
                self.pending = False
                if self.winfo_viewable() and self.lines is lines:
                    self.sync(job)

            self.after(8, more)


class ReadAlongWindow(tk.Toplevel):
    def __init__(self, app: Any, job: Any):
        super().__init__(app)
        self.job = job
        self.title(_("Read along") + " — " + os.path.basename(job.file_path))
        actions = ttk.Frame(self)
        actions.pack(side="bottom", fill="x", padx=tokens.SPACE_SM, pady=tokens.SPACE_SM)
        dock_notices(self, "pack", side="bottom", fill="x", after=actions)
        ttk.Button(actions, text=_("Copy all"), command=self.copy_all).pack(side="right")
        self.open_button = ttk.Button(actions, text=_("Open transcript"),
                                      command=lambda: app._open_completed_draft(job))
        ttk.Label(actions, text=_("Draft. The text may change."), width=1).pack(
            side="left", expand=True, fill="x")
        self.box = DraftBox(self)
        self.box.pack(fill="both", expand=True)
        self.bind("<Escape>", lambda e: self.destroy())
        rtl_layout.mirror_window(self)
        self.after(20, self._tick)

    def _tick(self) -> None:
        self.box.sync(self.job)
        if self.job.status == "finished" and not getattr(self.job, "no_speech", False):
            if not self.open_button.winfo_manager():
                self.open_button.pack(**rtl_layout.pack_kw(self.open_button, side="right"))
        else:
            if self.open_button.winfo_manager():
                self.open_button.pack_forget()
        self.after(250, self._tick)

    def copy_all(self) -> None:
        # These are the original cues. Removing display wrappers here would
        # strip the author's own direction marks and nonbreaking spaces.
        text = plain_text(self.job).replace("\r\n", "\n")
        if not text:
            return
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
            if self.clipboard_get().replace("\r\n", "\n") == text:
                return
        except (tk.TclError, UnicodeError, ValueError):
            pass
        notify(self, _("Could not copy the transcript."), "warning")

    def destroy(self) -> None:
        if getattr(self.job, "draft_window", None) is self:
            self.job.draft_window = None
        super().destroy()


def open_draft(app: Any, job: Any) -> ReadAlongWindow:
    window = getattr(job, "draft_window", None)
    if window is None:
        window = job.draft_window = ReadAlongWindow(app, job)
    else:
        window.deiconify()
        window.lift()
    return window
