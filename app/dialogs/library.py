"""Optional folder scope in Search."""
from __future__ import annotations

import json
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from threading import Event
from tkinter import filedialog, messagebox, ttk
from typing import TYPE_CHECKING, Callable

from app import rtl_layout
from app.dpi import px
from app.i18n import _, ngettext
from app.theme.bidi_display import ltr_base
from core import library_index as lib

if TYPE_CHECKING:
    from .search_dialog import SearchDialog


def prepare_hit(hit: lib.Hit):
    """Import subtitle cues in memory. Save may create JSON, never replace the subtitle."""
    from .transcript_viewer import PreparedTranscript, prepare_transcript

    path = hit.json_path
    side = hit.pair.side
    source = str(hit.pair.media)
    target = path + ".json"
    if Path(target).is_file():  # An earlier Save wrote the corrections here. Never hide them.
        return target, replace(prepare_transcript(target, None), media=source, linked=True, library=True)
    if side.suffix.lower() == ".json":
        prepared = prepare_transcript(path, None)
        if prepared.raw.decode("utf-8-sig").lstrip().startswith("["):
            return path, replace(prepared, media=source, linked=True, library=True)
        raw = prepared.raw
    else:
        raw = side.read_bytes()
    imported = json.dumps(lib.segments(side, raw), ensure_ascii=False).encode()
    return target, PreparedTranscript(imported, None, target, None, [], True, source, None, library=True)


class LibraryBar:
    def __init__(self, dialog: SearchDialog, parent: ttk.Frame) -> None:
        self.dialog = dialog
        self.scope: lib.Scope | None = None
        self.scan = lib.Scan()
        self.cancel = Event()
        self.busy = False
        self.enabled = tk.BooleanVar(dialog)
        bar = ttk.Frame(parent)
        bar.pack(fill="x", pady=(0, 6))
        self.add_btn = ttk.Button(bar, text=_("Add library folder"), command=self._choose)
        self.add_btn.grid(row=0, column=0)
        self.folder = ttk.Checkbutton(bar, variable=self.enabled, command=self._switch)
        self.folder.grid(row=0, column=1, sticky="ew", padx=6)
        bar.columnconfigure(1, weight=1)
        self.forget_btn = ttk.Button(bar, text=_("Forget folder"), command=self._forget)
        self.forget_btn.grid(row=0, column=2)
        self.cancel_btn = ttk.Button(bar, text=_("Cancel"), command=lambda: self.cancel.set())
        self.cancel_btn.grid(row=0, column=3)
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=px(80))
        self.progress.grid(row=0, column=4, padx=4)
        self.summary = ttk.Frame(bar)
        self.summary.grid(row=1, columnspan=5, sticky="ew", pady=4)
        self.count = ttk.Label(self.summary)
        self.count.pack(side="left")
        self.queue_btn = ttk.Button(self.summary, text=_("Add to queue"), command=self._queue)
        self.queue_btn.pack(side="left", padx=8)
        self.details = ttk.Frame(bar)
        self.details.grid(row=2, columnspan=5, sticky="ew", pady=4)
        self.skipped = ttk.Treeview(self.details, columns=("reason", "file"), show="headings", height=3)
        rtl_layout.keep_ltr(self.skipped)
        self.skipped.heading("file", text=_("Skipped files and folders"), anchor="w")
        self.skipped.heading("reason", text=_("Reason"), anchor="w")
        self.skipped.column("reason", width=px(160), stretch=False)
        self.skipped.column("file", stretch=False)
        vertical = ttk.Scrollbar(self.details, command=self.skipped.yview)
        horizontal = ttk.Scrollbar(self.details, orient="horizontal", command=self.skipped.xview)
        self.skipped.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        vertical.pack(side="right", fill="y")
        horizontal.pack(side="bottom", fill="x")
        self.skipped.pack(fill="both", expand=True)
        self._state(False)
        self.add_btn.state(["disabled"])

    def _state(self, busy: bool) -> None:
        self.busy = busy
        for widget in (self.add_btn, self.folder, self.forget_btn, self.dialog._reindex_btn):
            widget.state(["disabled" if busy else "!disabled"])
        for widget, visible in ((self.add_btn, not self.scope), (self.folder, self.scope),
                                (self.forget_btn, self.scope), (self.cancel_btn, busy),
                                (self.summary, self.active() and self.scan.missing and not busy),
                                (self.details, self.active() and self.scan.skipped and not busy),
                                (self.progress, busy)):
            if visible:
                widget.grid()
            else:
                widget.grid_remove()
        if busy:
            self.progress.start()
        else:
            self.progress.stop()

    def loaded(self, scope: lib.Scope | None) -> None:
        if scope != self.scope:
            self.scan = lib.Scan()
            self.skipped.delete(*self.skipped.get_children())
        self.scope = scope
        self.folder.configure(text=ltr_base(str(scope.root)) if scope else "")
        if not scope:
            self.enabled.set(False)
        self._state(False)

    def active(self) -> lib.Scope | None:
        return self.scope if self.enabled.get() else None

    def _switch(self) -> None:
        self._state(False)
        self.dialog._skipped = ""
        self.dialog._run_search()

    def _begin(self, *, clear: bool = True) -> None:
        self.cancel = Event()
        self._state(True)
        d = self.dialog
        d._search_seq += 1
        if clear:
            d.tree.delete(*d.tree.get_children())
            d._hits = []
        d.status_var.set(_("Indexing…") if clear else _("Searching…"))

    def _failed(self, error: Exception) -> None:
        self._state(False)
        self.dialog.status_var.set(_("Indexing failed: {error}", error=_("Try again")))

    def _choose(self) -> None:
        root = filedialog.askdirectory(parent=self.dialog, mustexist=True)
        if root:
            self._begin()

            def add() -> Callable[[], None]:
                scope = lib.add(Path(root))
                return lambda: self._added(scope)

            self.dialog._run_worker("library-add", add, self._failed)

    def _added(self, scope: lib.Scope) -> None:
        self.loaded(scope)
        self.enabled.set(True)
        if self.cancel.is_set():
            self.dialog.status_var.set("")
        else:
            self.refresh(scope)

    def _forget(self) -> None:
        scope = self.scope
        if not scope:
            return
        self._begin()
        self.cancel_btn.grid_remove()

        def forget() -> Callable[[], None]:
            lib.forget(scope)
            return finish

        def finish() -> None:
            self.loaded(None)
            self._switch()

        self.dialog._run_worker("library-forget", forget, self._failed)

    def refresh(self, scope: lib.Scope) -> None:
        self._begin()

        def scan() -> Callable[[], None]:
            found = lib.refresh(scope, self.cancel)
            return lambda: finish(found)

        def finish(found: lib.Scan) -> None:
            self.scan = found if not self.cancel.is_set() else lib.Scan()
            self.count.configure(text=ngettext("{n} file without transcript", "{n} files without transcript",
                                               len(self.scan.missing)))
            reasons = {"unreadable": _("Unreadable"), "untimed": _("No times")}
            self.skipped.delete(*self.skipped.get_children())
            width = 440
            for i, (path, reason) in enumerate(self.scan.skipped.items()):
                name = str(path.relative_to(scope.root)) if path != scope.root else str(path)
                self.skipped.insert("", "end", iid=str(i), values=(reasons[reason], ltr_base(name)))
                width = max(width, len(name) * 14)
            self.skipped.column("file", width=px(width), minwidth=px(width), stretch=True)
            self._switch()

        self.dialog._run_worker("library-scan", scan, self._failed)

    def _queue(self) -> None:
        selected = {str(item.media): item for item in self.scan.missing}
        if selected and messagebox.askyesno(
            _("Add files"),
            ngettext("Add {n} file to the queue? Each one becomes its own transcription job.",
                     "Add {n} files to the queue? Each one becomes its own transcription job.", len(selected)),
            parent=self.dialog, default="no",
        ):
            cache: dict[Path, tuple[int, set[Path]]] = {}
            getattr(self.dialog.master, "_bulk_enqueue")(
                list(selected), folder=True, still_selected=lambda path: lib.still_missing(selected[path], cache))

    def open(self, hit: lib.Hit) -> None:
        from .transcript_viewer import open_viewer
        scope = self.active()
        if self.busy or not scope:
            return
        self._begin(clear=False)

        def check() -> Callable[[], None]:
            if self.cancel.is_set() or not lib.verify(scope, hit):
                return changed
            path, prepared = prepare_hit(hit)
            if not lib.ready(hit.pair):
                return changed
            source = str(hit.pair.media)

            def show() -> None:
                # Close the delivery gap after the worker returns.
                if not lib.unchanged(hit.pair):
                    changed()
                    return
                self._state(False)
                self.dialog.status_var.set("")
                if not self.cancel.is_set():
                    open_viewer(self.dialog._master_window, path,
                                initial_seek_seconds=hit.start_seconds, initial_segment_index=hit.segment_index,
                                media_path=source, search_hit=hit, allow_media_guess=False, output_paths=[],
                                prepared=prepared)
            return show

        def changed() -> None:
            self._state(False)
            self.dialog.tree.delete(*self.dialog.tree.get_children())
            self.dialog._hits = []
            self.dialog.status_var.set("" if self.cancel.is_set() else _("Files changed. Refresh."))

        self.dialog._run_worker("library-open", check, lambda e: changed())
