"""An optional, non-modal reader for accepted segments from the file worker."""
from __future__ import annotations

import os
import time
import tkinter as tk
from tkinter import ttk
from typing import Any

from app import i18n, rtl_layout
from app.domain.draft_text import Cue, plain_text
from app.i18n import _
from app.theme import fonts, script_fonts, tokens
from app.widgets.notice import dock_notices, notify
from app.widgets.reading_text import ReadingText, begins_rtl


class DraftBox(ttk.Frame):
    def __init__(self, parent: tk.Misc, *, compact: bool = False):
        super().__init__(parent)
        self.compact = compact
        self.scrollbar = ttk.Scrollbar(self)
        self.scrollbar.pack(side="right", fill="y")
        self.text = self._reader()
        self._show(self.text)
        self.count = 0
        self.lines: list[Cue] | None = None
        self.pending = False
        self._loading: Any = None
        self.bind("<Map>", lambda _event: self._resume())
        self._language: str | None = None
        self._timer: str | None = None
        self._back: ReadingText | None = None
        self._width = 0

    def _reader(self) -> ReadingText:
        reader = ReadingText(self, height=4 if self.compact else 20, width=1 if self.compact else 70,
                             wrap="word", font=fonts.font(self, "body"), state="disabled")
        reader.tag_configure("clock", foreground=tokens.themed(tokens.TEXT_MUTED))
        reader.on_reflow(self._resize)
        return reader

    def _show(self, reader: ReadingText) -> None:
        self.scrollbar.configure(command=reader.yview)
        reader.on_scroll = self.scrollbar.set
        reader.pack(fill="both", expand=True)

    @property
    def reflowing(self) -> bool:
        return self._timer is not None

    def _cancel_resize(self) -> None:
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        if self._back is not None:
            self._back.destroy()
            self._back = None

    def _resize(self) -> None:
        # Tk updates native line metrics asynchronously. Never call Text sync
        # here. Linux shaping needs its own slices, with the current reader
        # kept live for scrolling, selection and incoming text until the swap.
        rows = self.text.shaped
        if not rows or rows.fits():
            if self.reflowing:
                self._cancel_resize()
            return
        width = self.text.winfo_width()
        if self.reflowing and self._width == width:
            return
        self._cancel_resize()
        self._width = width
        self._timer = self.after(60, self._rebuild)

    def _rebuild(self, count: int = 0) -> None:
        old = self.text
        if self._back is None:
            self._back = self._reader()
            self._back.place(in_=old, relwidth=1, relheight=1, bordermode="outside")
            self._back.lower(old)
            self._timer = self.after(5, self._rebuild)
            return
        new = self._back
        if new.winfo_width() != self._width or old.winfo_width() != self._width:
            self._cancel_resize()
            self._resize()
            return
        count = self._fill(new, count, self.count)
        if count < self.count:
            self._timer = self.after(4, self._rebuild, count)
            return
        before, after = old.shaped, new.shaped
        if not before or not after or not after.fits():
            self._cancel_resize()
            self._resize()
            return
        follow = old.yview()[1] == 1.0
        top = before.top()
        focused = old.focus_get() is old
        self._timer = self._back = None
        self.text = new
        new.place_forget()
        self._show(new)
        after.select(before.anchor, before.caret)
        old.destroy()
        if follow:
            new.see("end")
        else:
            new.yview(after.index(top))
        if focused:
            new.focus_set()

    def _fill(self, reader: ReadingText, count: int, limit: int) -> int:
        if not self.lines or count >= limit:
            return count
        reader.configure(state="normal")
        try:
            start = reader.index("end-1c")
            deadline = time.perf_counter() + .008
            for seconds, _, text in self.lines[count:min(limit, count + 150)]:
                if not self.compact:
                    mins, sec = divmod(int(seconds), 60)
                    stamp = f"{mins // 60:02}:{mins % 60:02}:{sec:02}  "
                    reader.add_text(stamp, stamp, "clock")
                rtl = begins_rtl(text)
                shown = i18n.reading_order(text, rtl) if rtl and reader.shaped is None else text
                reader.add_text(shown + "\n", text + "\n", rtl=rtl)
                count += 1
                if time.perf_counter() >= deadline:
                    break
            script_fonts.tag_script_lines(reader, start, "end", language=self._language)
        finally:
            reader.configure(state="disabled")
        return count

    def _resume(self) -> None:
        if self._loading is not None and self.winfo_viewable():
            self.sync(self._loading)

    def sync(self, job: Any) -> None:
        lines = getattr(job, "draft_cues", None)
        if lines is self.lines and (not lines or self.pending or self.count == len(lines)):
            return
        follow = self.text.yview()[1] == 1.0
        if lines is not self.lines:
            self._cancel_resize()
            self._loading = None
            self.text.configure(state="normal")
            self.text.clear_text()
            self.text.configure(state="disabled")
            self.lines = lines
            self.count = 0
            follow = True
        if not lines:
            return
        self._language = getattr(job, "language", None)
        self.count = self._fill(self.text, self.count, len(lines))
        if follow:
            self.text.see("end")
        self._loading = job if self.count < len(lines) else None
        if self._loading is not None and not self.pending:
            self.pending = True

            def more() -> None:
                self.pending = False
                self._resume()

            # Start the delay after Tk has painted the current slice. Otherwise
            # a slow redraw can run straight into the next insertion timer.
            self.after_idle(lambda: self.after(8, more))


class ReadAlongWindow(tk.Toplevel):
    def __init__(self, app: Any, job: Any):
        super().__init__(app)
        self.job = job
        self.title(_("Read along") + " — " + os.path.basename(job.file_path))
        actions = ttk.Frame(self)
        actions.pack(side="bottom", fill="x", padx=tokens.SPACE_SM, pady=tokens.SPACE_SM)
        dock_notices(self, "pack", side="bottom", fill="x", after=actions)
        ttk.Button(actions, text=_("Copy all"), command=self.copy_all).pack(side="right")
        ttk.Button(actions, text=_("Save As..."), command=self.save_as).pack(side="right")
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

    def save_as(self) -> None:
        from tkinter import filedialog
        from app.dialogs import viewer_exports

        text = plain_text(self.job)
        if not text:
            return
        path = filedialog.asksaveasfilename(
            parent=self, title=_("Save As..."), initialfile="draft.txt", defaultextension=".txt",
            filetypes=[(_("Text file"), "*.txt")], confirmoverwrite=False)
        if not path:
            return
        if not path.lower().endswith(".txt"):
            path += ".txt"
        try:
            viewer_exports.write_atomically(path, text.encode("utf-8"), create_only=True)
        except FileExistsError:
            notify(self, _("That file already exists. Choose another name."), "warning")
        except (OSError, ValueError, viewer_exports.ChangedWhileBuilding):
            notify(self, _("Could not save the transcript"), "warning")
        else:
            notify(self, _("Saved {name}", name=os.path.basename(path)), "success")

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
