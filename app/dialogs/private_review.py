"""Offline review in the transcript viewer. No normal export side effects."""
from __future__ import annotations

import os
import tkinter as tk
from collections.abc import Callable
from queue import Empty, SimpleQueue
from threading import Event, Thread
from tkinter import filedialog, ttk
from typing import Any

from app import rtl_layout
from app.dialogs import viewer_exports
from app.dpi import place_over, px
from app.i18n import _
from app.theme import script_fonts, tokens
from app.widgets.grab import take_grab_over
from app.widgets.notice import notify
from app.widgets.reading_text import ReadingText, begins_rtl
from core.private_text import Review, TooMany, scan

Source = tuple[str, viewer_exports.FileStamp]
_PAGE = 4096
_STEP = _PAGE - 512


def _name(source: Source) -> str:
    # A same-stem text file could be mistaken for a synchronized export on a later Save.
    stem = os.path.splitext(os.path.basename(source[0]))[0]
    return "Transcript copy.txt" if stem.casefold() == "transcript" else "Transcript.txt"


def publish(folder: str, preview: str, source: Source) -> None:
    """No source-derived name, metadata, replacement, or history registration."""
    target = os.path.join(folder, _name(source))
    stamp = viewer_exports.write_atomically(target, preview.encode("utf-8"), create_only=True, source=source)
    if viewer_exports.file_stamp(target) != stamp:
        raise OSError("Copy verification failed")


def _worker(job: Callable[[], Any], results: SimpleQueue[Any]) -> None:
    # Never pass an exception (or its traceback and locals) to the UI or logger.
    try:
        results.put(job())
    except TooMany:
        results.put(TooMany)
    except viewer_exports.ChangedWhileBuilding:
        results.put(viewer_exports.ChangedWhileBuilding)
    except Exception:
        results.put(Exception)


class PrivateReview(tk.Toplevel):
    def __init__(self, parent: tk.Toplevel, text: str, source: Source, current: Callable[[], bool]):
        super().__init__(parent)
        self.title(_("Review private details"))
        self.transient(parent)
        self.source = source
        self.current = current
        self.stop = Event()
        self.busy = self.saving = False
        self.timer: str | None = None
        self.review: Review | None = None
        self.preview: str | None = None
        self.offset = 0
        self.length = 0
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda e: self._cancel())
        body = ttk.Frame(self, padding=tokens.SPACE_MD)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=_("This can miss private details, so check the whole copy."),
                  wraplength=px(500)).pack(anchor="w")

        find = ttk.Frame(body)
        find.pack(fill="x", pady=tokens.SPACE_SM)
        self.term = ttk.Entry(find, exportselection=False)
        self.term.pack(side="left", expand=True, fill="x")
        self.term.bind("<Return>", lambda e: self._search())
        self.search = ttk.Button(find, text=_("Search"), command=self._search)
        self.search.pack(side="left")
        self.mark = ttk.Button(find, text=_("Mark selection"), command=self._mark)
        self.mark.pack(side="left")

        footer = ttk.Frame(body)
        footer.pack(side="bottom", fill="x", pady=(tokens.SPACE_SM, 0))
        self.cancel = ttk.Button(footer, text=_("Cancel"), command=self._cancel)
        self.cancel.pack(side="right")
        self.save = ttk.Button(footer, text=_("Save text copy"), command=self._save, style="Accent.TButton")
        self.save.pack(side="right", padx=tokens.SPACE_SM)
        self.toggle = ttk.Button(footer, text=_("Preview"), command=self._toggle)
        self.toggle.pack(side="right")
        self.status = ttk.Label(footer, width=1, wraplength=px(200))
        self.status.pack(side="left", fill="x", expand=True)

        row = ttk.Frame(body)
        row.pack(side="bottom", fill="x", pady=(tokens.SPACE_SM, 0))
        self.prev = ttk.Button(row, text=_("Previous"), command=lambda: self._show(self.offset - _STEP))
        self.prev.pack(side="left")
        self.page = ttk.Label(row)
        self.page.pack(side="left", padx=tokens.SPACE_XS)
        self.next_page = ttk.Button(row, text=_("Next"), command=lambda: self._show(self.offset + _STEP))
        self.next_page.pack(side="left")
        self.keep = ttk.Button(row, text=_("Keep"), command=lambda: self._decide(False))
        self.keep.pack(side="right")
        self.hide = ttk.Button(row, text=_("Hide"), command=lambda: self._decide(True))
        self.hide.pack(side="right")
        self.hide_all = ttk.Button(row, text=_("Hide all"), command=self._hide_all)
        self.hide_all.pack(side="right")
        self.count = ttk.Label(row)
        self.count.pack(side="right", padx=tokens.SPACE_SM)
        scroll = ttk.Scrollbar(body)
        scroll.pack(side="right", fill="y")
        self.box = ReadingText(body, width=58, height=12, wrap="word", takefocus=True,
                               exportselection=False, copy=lambda value: None, padx=tokens.SPACE_SM)
        script_fonts.use_text_font(self.box)
        self.box.on_scroll = scroll.set
        scroll.configure(command=self.box.yview)
        self.box.tag_configure("match", underline=True, background=tokens.themed(tokens.ROW_ACTIVE))
        self.box.pack(fill="both", expand=True)
        for field in (self.term, self.box):
            for event in ("<<Copy>>", "<<Cut>>"):
                field.bind(event, lambda e: "break")
        self.box.bind("<Tab>", lambda e: self._focus_next())
        rtl_layout.mirror_window(self)
        place_over(self, parent)
        take_grab_over(parent, self)
        self.term.focus_set()
        stop = self.stop
        self._run(lambda: Review(text, stop), self._ready)

    def _focus_next(self) -> str:
        if target := self.box.tk_focusNext():
            target.focus_set()
        return "break"

    def destroy(self) -> None:
        self.stop.set()
        if self.timer:
            self.after_cancel(self.timer)
        self.review = None
        self.preview = None
        self.current = lambda: False
        self.box.configure(state="normal")
        self.box.clear_text()
        # Release per-widget shaping/measurement caches even if something keeps
        # a reference to this closed dialog.
        del self.box
        super().destroy()

    def _cancel(self) -> None:
        if not self.saving:
            self.destroy()

    def _run(self, job: Callable[[], Any], done: Callable[[Any], None]) -> None:
        results: SimpleQueue[Any] = SimpleQueue()
        self.busy = True
        self.status.configure(text=_("Saving…") if self.saving else _("Searching…"))
        self._buttons()

        def poll() -> None:
            try:
                result = results.get_nowait()
            except Empty:
                self.timer = self.after(25, poll)
                return
            self.timer = None
            saving = self.saving
            self.busy = self.saving = False
            self.status.configure(text="")
            if result is viewer_exports.ChangedWhileBuilding:
                self._changed()
            elif result is Exception or result is TooMany:
                if result is TooMany and self.review:
                    self.status.configure(text=_("Narrow your search."))
                elif saving:
                    self.status.configure(text=_("Try another folder."))
                else:
                    self.status.configure(text=_("Review unavailable."))
                self._buttons()
            else:
                done(result)

        Thread(target=_worker, args=(job, results), daemon=not self.saving).start()
        poll()

    def _ready(self, review: Review) -> None:
        self.review = review
        self._advance()

    def _buttons(self) -> None:
        review = self.review
        editing = self.preview is None
        pending = bool(review and review.pending)
        first, last = review.pending[0] if review and review.pending else (0, self.length)
        ready = not self.busy and review is not None
        for control, enabled in (
            (self.term, editing and ready), (self.search, editing and ready),
            (self.mark, editing and ready), (self.hide, pending and ready),
            (self.keep, pending and ready), (self.hide_all, pending and ready), (self.toggle, ready and not pending),
            (self.save, ready and not editing), (self.cancel, not self.saving),
            (self.prev, ready and self.offset > first),
            (self.next_page, ready and self.offset + _PAGE < last),
        ):
            control.state(["!disabled" if enabled else "disabled"])

    def _advance(self) -> None:
        assert self.review
        offset = self.review.pending[0][0] if self.review.pending else self.offset
        last = max(0, (len(self.review.text) - _PAGE + _STEP - 1) // _STEP)
        self._show(min(last, offset // _STEP) * _STEP)

    def _show(self, offset: int) -> None:
        assert self.review
        text = self.preview if self.preview is not None else self.review.text
        self.length = len(text)
        self.offset = offset
        pending = self.review.pending
        block = text[offset:offset + _PAGE]
        self.box.configure(state="normal")
        self.box.clear_text()
        self.box.add_text(block, block, rtl=begins_rtl(block))
        self.box.configure(state="disabled")
        self.box.yview_moveto(0)
        if pending:
            a, b = pending[0]
            low, high = max(0, a - offset), min(b - offset, len(block))
            if self.box.shaped:
                self.box.shaped.highlight("match", low, high)
                index = self.box.shaped.index(low)
            else:
                index = f"1.0+{low}c"
                self.box.tag_add("match", index, f"1.0+{high}c")
            self.box.see(index)
        pages = 1 + max(0, (len(text) - _PAGE + _STEP - 1) // _STEP)
        self.page.configure(text=_("{page} / {total}", page=offset // _STEP + 1, total=pages))
        self.count.configure(text=str(len(pending)) if pending else "")
        self.toggle.configure(text=_("Preview") if self.preview is None else _("Back"))
        self._buttons()

    def _search(self) -> None:
        if self.busy or not self.review or self.preview is not None:
            return
        word = self.term.get().strip()
        if not word:
            return
        text, stop = self.review.text, self.stop
        self.term.delete(0, "end")

        def found(matches: list[tuple[int, int]]) -> None:
            assert self.review
            if not matches:
                self.status.configure(text=_("No match"))
            self.review.add(matches)
            self._advance()

        self._run(lambda: scan(text, word, stop), found)

    def _mark(self) -> None:
        assert self.review
        if self.box.shaped:
            a, b = self.box.shaped.selected()
        elif selected := self.box.selected():
            size = min(_PAGE, len(self.review.text) - self.offset)
            a, b = (min(size, len(self.box.get("1.0", pos))) for pos in selected)
        else:
            return
        if a < b:
            self.review.add([(self.offset + a, self.offset + b)])
            self._advance()

    def _decide(self, hide: bool) -> None:
        assert self.review
        self.review.decide(hide)
        self._advance()

    def _hide_all(self) -> None:
        assert self.review
        self.review.hide_all()
        self._advance()

    def _toggle(self) -> None:
        assert self.review
        self.status.configure(text="")
        if self.preview is not None:
            self.preview = None
            self._show(0)
        elif self.term.get().strip():
            self._search()
        else:
            self._run(self.review.preview, self._preview)

    def _preview(self, text: str) -> None:
        self.preview = text
        self.status.configure(text=_name(self.source))
        self._show(0)

    def _changed(self) -> None:
        notify(self.master, _("Transcript changed. Review again."), "warning")
        self.destroy()

    def _save(self) -> None:
        assert self.preview is not None
        folder = filedialog.askdirectory(parent=self, title=_("Save text copy"), mustexist=True)
        if not folder or self.stop.is_set():
            return
        if not self.current():
            self._changed()
            return
        preview, source = self.preview, self.source
        self.saving = True

        def saved(result: None) -> None:
            notify(self.master, _("Saved {name}", name=_name(source)))
            self.destroy()

        self._run(lambda: publish(folder, preview, source), saved)
