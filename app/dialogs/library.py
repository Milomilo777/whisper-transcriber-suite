"""Optional folder scope in Search. Only the user can accept a proposed pairing."""
from __future__ import annotations

import tkinter as tk
from dataclasses import replace
from pathlib import Path
from threading import Event
from tkinter import filedialog, ttk
from typing import TYPE_CHECKING, Callable

from app.dpi import place_over, px, scaled_size
from app.i18n import _, pgettext
from app.theme.bidi_display import ltr_base
from core import library_index as lib

if TYPE_CHECKING:
    from .search_dialog import SearchDialog


class Review(tk.Toplevel):
    def __init__(self, parent: SearchDialog, scope: lib.Scope, files: list[lib.Pair] | list[lib.File],
                 done: Callable[[list[int]], None]) -> None:
        super().__init__(parent)
        self.transient(parent)
        pairing = isinstance(files[0], lib.Pair)
        self.title(_("Matching pairs") if pairing else _("Missing transcripts"))
        w, h = scaled_size(self, 680, 390)
        self.geometry(f"{w}x{h}")
        place_over(self, parent, w, h)
        box = ttk.Frame(self, padding=8)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text=ltr_base(str(scope.root))).pack(fill="x")
        buttons = ttk.Frame(box)
        buttons.pack(side="bottom", fill="x", pady=6)
        columns = ("media", "side") if pairing else ("media",)
        tree = self.tree = ttk.Treeview(box, columns=columns, show="headings")
        tree.heading("media", text=pgettext("column", "File"))
        if pairing:
            tree.heading("side", text=_("Transcript JSON"))
        for i, file in enumerate(files):
            names = [str(file.media.relative_to(scope.root))]
            if isinstance(file, lib.Pair):
                names.append(str(file.side.relative_to(scope.root)))
            tree.insert("", "end", iid=str(i), values=tuple(map(ltr_base, names)))
        for column in columns:
            width = max(len(str(tree.set(row, column))) for row in tree.get_children())
            tree.column(column, width=px(max(300, width * 12)), stretch=True)
        horizontal = ttk.Scrollbar(box, orient="horizontal", command=tree.xview)
        vertical = ttk.Scrollbar(box, orient="vertical", command=tree.yview)
        tree.configure(xscrollcommand=horizontal.set, yscrollcommand=vertical.set)
        horizontal.pack(side="bottom", fill="x")
        vertical.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)

        def finish(rows: tuple[str, ...] = ()) -> None:
            self.destroy()
            done([int(row) for row in rows])

        self.accept = ttk.Button(buttons, text=_("Confirm pairs") if pairing else _("Add to queue"),
                                 command=lambda: finish(tree.selection()), state="disabled")
        self.accept.pack(side="right")
        tree.bind("<<TreeviewSelect>>", lambda e: self.accept.state(
            ["!disabled" if tree.selection() else "disabled"]))
        ttk.Button(buttons, text=_("Skip"), command=finish).pack(side="right", padx=6)
        ttk.Button(buttons, text=_("Select all"),
                   command=lambda: tree.selection_set(tree.get_children())).pack(side="left")
        self.protocol("WM_DELETE_WINDOW", finish)
        self.bind("<Escape>", lambda e: finish())
        self.grab_set()
        tree.focus_set()


class LibraryBar:
    def __init__(self, dialog: SearchDialog, parent: ttk.Frame) -> None:
        self.dialog = dialog
        self.scope: lib.Scope | None = None
        self.review: Review | None = None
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
        self._state(False)
        self.add_btn.state(["disabled"])

    def _state(self, busy: bool) -> None:
        self.busy = busy
        for widget in (self.add_btn, self.folder, self.forget_btn, self.dialog._reindex_btn):
            widget.state(["disabled" if busy else "!disabled"])
        for widget, visible in ((self.add_btn, not self.scope), (self.folder, self.scope),
                                (self.forget_btn, self.scope), (self.cancel_btn, busy),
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
        self.scope = scope
        self.folder.configure(text=ltr_base(str(scope.root)) if scope else "")
        if not scope:
            self.enabled.set(False)
        self._state(False)

    def active(self) -> lib.Scope | None:
        return self.scope if self.enabled.get() else None

    def _switch(self) -> None:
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
            return lambda: review(found)

        def review(found: lib.Scan) -> None:
            if self.cancel.is_set():
                finish(found)
            elif found.pending:
                self.review = Review(self.dialog, scope, found.pending, lambda rows: confirm(found, rows))
            else:
                missing(found)

        def confirm(found: lib.Scan, rows: list[int]) -> None:
            self.review = None

            def save() -> Callable[[], None]:
                count = lib.confirm(scope, [found.pending[i] for i in rows], self.cancel)
                found.skipped += len(rows) - count
                return lambda: missing(found)

            self.dialog._run_worker("library-save", save, self._failed)

        def missing(found: lib.Scan) -> None:
            if found.missing and not self.cancel.is_set():
                self.review = Review(self.dialog, scope, found.missing, lambda rows: queue(found, rows))
            else:
                finish(found)

        def queue(found: lib.Scan, rows: list[int]) -> None:
            self.review = None

            selected = {str(found.missing[i].media): found.missing[i] for i in rows}
            if selected and not self.cancel.is_set():
                getattr(self.dialog.master, "_bulk_enqueue")(
                    list(selected), folder=True, still_selected=lambda path: lib.still_missing(selected[path]))
            finish(found)

        def finish(found: lib.Scan) -> None:
            self._state(False)
            self.dialog._skipped = _("Skipped files and folders") if found.skipped else ""
            self.dialog._run_search()

        self.dialog._run_worker("library-scan", scan, self._failed)

    def open(self, hit: lib.Hit) -> None:
        from .transcript_viewer import open_viewer, prepare_transcript
        scope = self.active()
        if self.busy or not scope:
            return
        self._begin(clear=False)

        def check() -> Callable[[], None]:
            if not lib.verify(scope, hit, self.cancel):
                return changed
            prepared = prepare_transcript(hit.json_path, None)
            if not prepared.stamp or prepared.stamp[2] != hit.pair.side_hash or not lib.ready(hit.pair):
                return changed
            source = str(hit.pair.media)

            def show() -> None:
                # Close the delivery gap after the off-thread content checks.
                if not lib.ready(hit.pair):
                    changed()
                    return
                self._state(False)
                self.dialog.status_var.set("")
                if not self.cancel.is_set():
                    open_viewer(self.dialog._master_window, hit.json_path,
                                initial_seek_seconds=hit.start_seconds, initial_segment_index=hit.segment_index,
                                media_path=source, search_hit=hit, allow_media_guess=False, output_paths=[],
                                prepared=replace(prepared, media=source, linked=True))
            return show

        def changed() -> None:
            self._state(False)
            self.dialog.tree.delete(*self.dialog.tree.get_children())
            self.dialog._hits = []
            self.dialog.status_var.set("" if self.cancel.is_set() else _("Files changed. Refresh."))

        self.dialog._run_worker("library-open", check, lambda e: changed())
