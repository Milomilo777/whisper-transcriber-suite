"""SearchDialog — full-text search across every saved transcript.

Wires up core.search (FTS5, with an optional semantic layer the search
module already knows how to fall back from — this dialog only ever
passes ``embedder=None``, keyword search, so it needs no extra
dependency) to a small results list. Selecting a result opens
app.dialogs.transcript_viewer.TranscriptViewer seeked to that segment.

Reindexing walks history.db and re-reads any transcript JSON that's
new or changed since the last index (core.search.index_file's
mtime+size check) — cheap and safe to re-run every time this dialog
opens.
"""
from __future__ import annotations

import logging
import os
import tkinter as tk
from collections.abc import Callable
from functools import partial
from queue import Empty, SimpleQueue
from tkinter import ttk
from typing import Any

from app import rtl_shaping
from app.dialogs.library import LibraryBar
from app.dpi import place_over, px, scaled_size
from app.i18n import _, ngettext, pgettext
from app.theme import script_fonts
from app.theme import tokens
from app.theme.bidi_display import ltr_base
from core import library_index as lib
from core.writers.base import is_rtl_text

#: Rows of one search; "100+ results" says that there are more.
_SHOWN_MAX = 100

logger = logging.getLogger(__name__)

# A match further into its line than this is shown from shortly before it.
_MATCH_LEAD = 40


def _fmt_hms(seconds: float) -> str:
    try:
        s = max(0, int(seconds))
    except (OverflowError, ValueError):
        # NaN / Infinity from a hand-edited transcript or an older index.
        s = 0
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def text_from_match(text: str, query: str) -> str:
    """``text`` starting shortly before the first searched word, so that a long line shows
    the match in its column; unchanged when the word is near the start (or not found)."""
    from core.search import find_folded_span

    # The same folding as the search itself: a hit can be spelled unlike the query.
    found = [span[0] for word in query.split() if (span := find_folded_span(text, word.strip('"*')))]
    if not found or min(found) <= _MATCH_LEAD:
        return text
    start = text.rfind(" ", 0, min(found) - _MATCH_LEAD // 2) + 1
    return f"… {text[start:]}" if start else text


class SearchDialog(tk.Toplevel):
    """Modal-ish (non-blocking) search window over every saved transcript."""

    # Transient, but usable beside the main window (app/mac_native.py).
    _non_modal = True
    _skipped = ""

    def __init__(self, master: "tk.Tk | tk.Toplevel") -> None:
        super().__init__(master)
        self.title(_("Search transcripts"))
        width, height = scaled_size(self, 820, 520)
        self.geometry(f"{width}x{height}")
        self.minsize(width, height)
        self.transient(master)
        place_over(self, master, width, height)

        # tkinter types self.master as the generic Misc, not Tk | Toplevel —
        # keep the correctly-typed constructor arg around for open_viewer().
        self._master_window: "tk.Tk | tk.Toplevel" = master
        self._hits: list[Any] = []  # core.search.SearchHit, kept parallel to the tree rows
        self._closing = False

        # Monotonic counter so an out-of-order background search
        # completion (query B's worker finishes before query A's) can't
        # overwrite a newer result with a stale one.
        self._search_seq = 0

        self._build_widgets()
        self._entry.focus_set()
        self.bind("<Escape>", lambda _e: self._on_close())
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._reindex()

    # -- widgets ---------------------------------------------------------

    def _build_widgets(self) -> None:
        self._worker_timers: set[str] = set()
        outer = ttk.Frame(self, padding=8)
        outer.pack(fill="both", expand=True)

        topbar = ttk.Frame(outer)
        topbar.pack(fill="x", pady=(0, 6))
        ttk.Label(topbar, text=_("Search:")).pack(side="left")
        self.query_var = tk.StringVar()
        entry = self._entry = ttk.Entry(topbar, textvariable=self.query_var, width=40)
        entry.pack(side="left", padx=(4, 4))
        entry.bind("<Return>", lambda _e: self._run_search())
        ttk.Button(topbar, text=pgettext("button", "Search"), command=self._run_search).pack(side="left")
        self._reindex_btn = ttk.Button(
            topbar, text=_("Refresh"), command=self._reindex
        )
        self._reindex_btn.pack(side="left", padx=(12, 0))
        self.status_var = tk.StringVar(value=_("Indexing…"))

        self.library = LibraryBar(self, outer)
        tree_frame = ttk.Frame(outer)
        cols = ("file", "time", "text")
        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings")
        self.tree.heading("file", text=pgettext("column", "File"))
        self.tree.heading("time", text=pgettext("column", "Time"))
        self.tree.heading("text", text=pgettext("column", "Match"))
        self.tree.column("file", width=px(220), anchor="w")
        self.tree.column("time", width=px(70), anchor="w")
        self.tree.column("text", width=px(460))
        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)
        self.tree.bind("<Double-Button-1>", lambda _e: self._open_selected())
        self.tree.bind("<Return>", lambda _e: self._open_selected())
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._sync_open_button())

        btns = ttk.Frame(outer)
        btns.pack(side="bottom", fill="x")
        tree_frame.pack(fill="both", expand=True, pady=(0, 6))
        ttk.Label(btns, textvariable=self.status_var, foreground=tokens.themed(tokens.TEXT_MUTED)).pack(
            side="right"
        )
        self._open_btn = ttk.Button(
            btns, text=_("Open at result"), command=self._open_selected, state="disabled",
        )
        self._open_btn.pack(side="left")

    def _sync_open_button(self) -> None:
        self._open_btn.state(["!disabled"] if self.tree.selection() else ["disabled"])

    # -- thread-safe UI updates -------------------------------------------

    def _run_worker(
        self, name: str, work: Callable[[], Callable[[], None]],
        failed: Callable[[Exception], None],
    ) -> None:
        from core._threads import safe_thread

        # Deliver promptly through the app when possible. The timer also
        # drains this private queue if the shared callback queue is full.
        poster = getattr(self.master, "post_to_main", None)
        result: SimpleQueue[Callable[[], None]] = SimpleQueue()
        delivered = False

        def worker() -> None:
            try:
                result.put(work())
            except Exception as error:
                result.put(partial(failed, error))
            if callable(poster):
                poster(poll)

        def schedule() -> None:
            def tick() -> None:
                self._worker_timers.discard(timer)
                poll()

            timer = self.after(50, tick)
            self._worker_timers.add(timer)

        def poll() -> None:
            nonlocal delivered
            if delivered or not self._can_update():
                return
            try:
                finish = result.get_nowait()
            except Empty:
                schedule()
                return
            delivered = True
            finish()

        try:
            safe_thread(worker, name=name)
        except (RuntimeError, OSError) as error:
            failed(error)
            return
        schedule()

    def _can_update(self) -> bool:
        if self._closing:
            return False
        try:
            return bool(self.winfo_exists())
        except tk.TclError:
            return False  # the root window has also been destroyed

    # -- indexing ----------------------------------------------------------

    def _reindex(self) -> None:
        # Single flight: a second pass while one runs would only repeat the work.
        if getattr(self, "_reindexing", False):
            return
        if (bar := getattr(self, "library", None)) and (scope := bar.active()):
            if not bar.busy:
                bar.refresh(scope)
            return
        if bar:
            bar.folder.state(["disabled"])
            bar.forget_btn.state(["disabled"])
        self._reindexing = True
        self._reindex_btn.state(["disabled"])
        self.status_var.set(_("Indexing…"))

        def _worker() -> Callable[[], None]:
            from core import search as _search
            stats = _search.ReindexStats()
            _search.reindex_all_history(stats=stats)
            scope = lib.current() if bar else None

            def finish() -> None:
                if bar:
                    bar.loaded(scope)
                self._finish_reindex("", missing_json=stats.missing_json)
            return finish

        def failed(error: Exception) -> None:
            if bar:
                bar.loaded(bar.scope)
            logger.warning("Transcript reindex failed: %s", error)
            self._finish_reindex(_("Indexing failed: {error}", error=error), failed=True)

        self._run_worker("search-reindex", _worker, failed)

    def _finish_reindex(self, message: str, *, failed: bool = False, missing_json: int = 0) -> None:
        if not self._can_update():
            return
        self._reindexing = False
        self._reindex_btn.state(["!disabled"])
        self._skipped = _("{count} skipped (no JSON)", count=missing_json) if missing_json else ""
        self.status_var.set(message or self._skipped)
        if failed:
            # A pending search can still finish against the previous index.
            self._search_seq += 1
            self.tree.delete(*self.tree.get_children())
            self._hits = []
            return
        # Re-run whatever query is already typed so a reindex (the
        # "Refresh" button, a fresh transcription that just finished,
        # or — since this dialog's own reindex is asynchronous — a query
        # the user typed and submitted WHILE the very first,
        # dialog-opening reindex was still in flight) is reflected
        # without the user re-typing it.
        if (self.query_var.get() or "").strip():
            self._run_search()

    # -- search --------------------------------------------------------------

    def _run_search(self) -> None:
        bar = getattr(self, "library", None)
        scope = bar.active() if bar else None
        if bar and bar.busy and not getattr(self, "_reindexing", False):
            return
        query = (self.query_var.get() or "").strip()
        self._search_seq += 1
        seq = self._search_seq
        self.tree.delete(*self.tree.get_children())
        self._hits = []
        if not query:
            self.status_var.set(self._skipped)
            return
        self.status_var.set(_("Searching…"))

        def _worker() -> Callable[[], None]:
            from core import search as _search
            hits = (list(lib.search(scope, query, _SHOWN_MAX + 1)) if scope else
                    _search.search(query, limit=_SHOWN_MAX + 1, passages=True))
            return lambda: self._finish_search(hits, None, seq)

        self._run_worker("search-query", _worker, lambda e: self._finish_search([], str(e), seq))

    def _finish_search(self, hits: list[Any], error: str | None, seq: int) -> None:
        if not self._can_update():
            return
        if seq != self._search_seq:
            # A newer search has since been started (the user kept
            # typing/hit Search again); this worker's result is stale —
            # discard it rather than let a slow, older query overwrite
            # the row list a faster, newer query already populated.
            return
        if error:
            self.status_var.set(_("Search failed: {error}", error=error))
            return
        more = len(hits) > _SHOWN_MAX
        hits = self._hits = hits[:_SHOWN_MAX]
        query = self.query_var.get()
        for i, hit in enumerate(hits):
            name = os.path.basename(hit.json_path)
            if isinstance(hit, lib.Hit) and self.library.scope:
                name = str(hit.pair.media.relative_to(self.library.scope.root))
            self.tree.insert(
                "", "end", iid=str(i),
                values=(ltr_base(name), _fmt_hms(hit.start_seconds),
                        rtl_shaping.screen(text_from_match(hit.text, query), is_rtl_text(hit.text))),
                tags=script_fonts.tree_row_tags(self.tree, name, hit.text),
            )
        count = ngettext("{n} result", "{n} results", len(hits))
        if more:
            count = count.replace(str(_SHOWN_MAX), f"{_SHOWN_MAX}+")
        partial = hits and getattr(hits[0], "passage", False)
        self.tree.heading("text", text=_("Passages matching some words") if partial else pgettext("column", "Match"))
        self.status_var.set(" · ".join(filter(None, (count, self._skipped))))

    # -- opening a result ---------------------------------------------------

    def _open_selected(self) -> None:
        item = self.tree.focus()
        if not item:
            return
        try:
            idx = int(item)
        except ValueError:
            return
        if idx < 0 or idx >= len(self._hits):
            return
        hit = self._hits[idx]
        if isinstance(hit, lib.Hit):
            self.library.open(hit)
            return
        if not os.path.isfile(hit.json_path):
            from tkinter import messagebox
            messagebox.showerror(
                _("Transcript missing"),
                _("That transcript's JSON file no longer exists:\n{path}", path=hit.json_path),
                parent=self,
            )
            return
        from app.dialogs.transcript_viewer import open_viewer
        history = getattr(self._master_window, "history", None)
        source = None
        if history is not None:
            try:
                source = history.media_for_transcript(hit.json_path)
            except Exception:
                logger.warning("Could not look up the recording for a Search result", exc_info=True)
        open_viewer(
            self._master_window, hit.json_path,
            initial_seek_seconds=hit.start_seconds,
            initial_segment_index=hit.segment_index, search_hit=hit,
            media_path=source, allow_media_guess=False,
        )

    def _on_close(self) -> None:
        self._closing = True
        self.destroy()

    def destroy(self) -> None:
        if bar := getattr(self, "library", None):
            bar.cancel.set()
        for timer in getattr(self, "_worker_timers", ()):
            self.after_cancel(timer)
        super().destroy()


def open_search_dialog(master: "tk.Tk | tk.Toplevel") -> None:
    # Forget must clear every visible library snippet, including pending results.
    for child in master.winfo_children():
        if isinstance(child, SearchDialog) and not child._closing:
            child.deiconify()
            child.lift()
            child._entry.focus_set()
            return
    SearchDialog(master)
