"""Choose individual downloads from a flat playlist or channel lookup."""
from __future__ import annotations

from collections.abc import Callable
import logging
import math
import os
from queue import Empty, SimpleQueue
import shutil
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import TYPE_CHECKING

from app import i18n, rtl_layout
from app.dpi import place_over, px, scaled_size
from app.i18n import _, ngettext, pgettext
from app.services.download_service import _warn_folder
from app.services.playlist_service import MAX_SELECTED, VideoKey, downloaded, initial_selection, select_visible
from app.theme import script_fonts
from app.theme.bidi_display import ltr_base
from app.widgets.tabs import clock_length, elide_middle
from core._threads import safe_thread
from core.config import parse_download_rate_limit
from core.paths import typed_folder
from core.playlist import MAX_SHOWN, Entry

if TYPE_CHECKING:
    from app.app import App

logger = logging.getLogger(__name__)


def _selected_length(entries: list[Entry], selected: set[int]) -> str:
    if not selected:
        return ""
    known = [d for i in selected if (d := entries[i].duration) and 0 < d < math.inf]
    if not known:
        return _("Length unknown")
    try:
        seconds = int(math.fsum(known))
    except OverflowError:
        seconds = sum(int(d) for d in known) + int(math.fsum(d % 1 for d in known))
    hours, rest = divmod(seconds, 3600)
    clock = f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if seconds else _("<1 s")
    if seconds and i18n.rtl_marks():
        clock = i18n.LRE + clock + i18n.PDF
    label = _("Selected length {time}", time=clock)
    missing = len(selected) - len(known)
    if missing:
        label += " · " + ngettext("{n} unknown length", "{n} unknown lengths", missing)
    return i18n.display(label)


class PlaylistDialog(tk.Toplevel):
    def __init__(self, app: App, title: str, entries: list[Entry]) -> None:
        super().__init__(app)
        self.app = app
        self.entries = entries[:MAX_SHOWN]
        self.selected: set[int] = set()
        self.done: set[VideoKey] = set()
        self.missing: dict[VideoKey, int] = {}
        self.ready = self.busy = False
        self.title(elide_middle(title, 90) if title else _("Choose videos"))
        self.transient(app)
        width, height = scaled_size(self, 800, 540)
        self.geometry(f"{width}x{height}")
        place_over(self, app, width, height)
        self.search = tk.StringVar(self)
        self.mode = tk.StringVar(self, "Audio")
        self.auto = tk.BooleanVar(self, True)
        self.folder = tk.StringVar(self, app.download_folder_var.get())
        self.space = tk.StringVar(self)
        self.count = tk.StringVar(self, _("Checking history…"))
        self.free = ""
        body = ttk.Frame(self, padding=px(10))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)

        def line(index: int) -> ttk.Frame:
            frame = ttk.Frame(body)
            frame.grid(row=index, column=0, sticky="ew", pady=px(2))
            return frame

        top = line(0)
        ttk.Label(top, text=_("Search")).pack(side="left")
        search = ttk.Entry(top, textvariable=self.search)
        search.pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(top, text=_("Select all"), command=self.select_all).pack(side="left")
        ttk.Button(top, text=_("Clear selection"), command=self.clear).pack(side="left")
        ttk.Label(line(1), text=_("The list shows up to {shown} videos. Choose up to {limit} at a time.",
                                  shown=MAX_SHOWN, limit=MAX_SELECTED)).pack(side="left")
        table = ttk.Frame(body)
        table.grid(row=2, column=0, sticky="nsew")
        self.tree = tree = ttk.Treeview(table, show="headings", selectmode="browse",
                                       columns=("tick", "name", "duration", "section", "saved"))
        scroll = ttk.Scrollbar(table, command=tree.yview)
        scroll.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(fill="both", expand=True)
        for col, label, size in (("tick", "✓", 38), ("name", _("Title"), 300),
                                 ("duration", _("Length"), 88), ("section", _("Section"), 100),
                                 ("saved", _("Status"), 160)):
            tree.heading(col, text=label)
            tree.column(col, width=px(size), minwidth=px(30), stretch=col == "name",
                        anchor="center" if col in ("tick", "duration") else "w")
        tree.bind("<ButtonRelease-1>", self._click)
        tree.bind("<space>", self._key)
        tree.bind("<Return>", self._key)
        target = line(3)
        field = ttk.Entry(target, textvariable=self.folder, state="readonly")
        rtl_layout.keep_ltr(field)
        field.pack(side="left", fill="x", expand=True)
        ttk.Button(target, text=_("Browse"), command=self._browse).pack(side="right")
        options = line(4)
        for value, label in (("Audio", pgettext("download mode", "Audio")),
                             ("Audio and video", pgettext("download mode", "Audio and video"))):
            ttk.Radiobutton(options, text=label, value=value, variable=self.mode).pack(side="left")
        ttk.Label(options, textvariable=self.space).pack(side="left", padx=6)
        ttk.Checkbutton(line(5), text=_("Auto-transcribe after download"), variable=self.auto).pack(side="left")
        self.captions = tk.BooleanVar(self, False)
        ttk.Checkbutton(line(6), text=_("Use the creator’s subtitles when available and skip the recording download"),
                        variable=self.captions).pack(side="left")
        actions = line(7)
        ttk.Label(actions, textvariable=self.count).pack(side="left")
        self.add = ttk.Button(actions, text=_("Add to queue"), style="Accent.TButton",
                              command=self.submit, state="disabled")
        self.add.pack(side="right")
        ttk.Button(actions, text=_("Cancel"), command=self.destroy).pack(side="right", padx=6)
        self.bind("<Escape>", lambda event: self.destroy())
        self.search.trace_add("write", lambda *_args: self.render())
        self.mode.trace_add("write", lambda *_args: self._space())
        self.grab_set()
        search.focus_set()
        self._lookup(self.folder.get(), initial=True)

    def _browse(self) -> None:
        folder = filedialog.askdirectory(parent=self)
        if folder:
            self.folder.set(folder)
            self.free = ""
            self._space()
            self._lookup(folder, initial=False)

    def _space(self) -> None:
        self.space.set(self.free if self.mode.get() != "Audio" else "")

    def _run_check(self, worker: Callable[[], Callable[[], None]], name: str) -> None:
        # Every request owns one result. The shared progress queue can drop
        # callbacks when full, leaving Add disabled for the entire dialog.
        result: SimpleQueue[Callable[[], None]] = SimpleQueue()

        def poll() -> None:
            if not self.winfo_exists() or getattr(self.app, "_closing", False):
                return
            try:
                finish = result.get_nowait()
            except Empty:
                self.app.after(50, poll)
            else:
                finish()

        safe_thread(lambda: result.put(worker()), name=name)
        self.app.after(50, poll)

    def _lookup(self, folder: str, *, initial: bool) -> None:
        request = self._space_request = object()

        def worker() -> Callable[[], None]:
            done: set[VideoKey] = set()
            missing: dict[VideoKey, int] = {}
            if initial and self.app.history is not None:
                try:
                    done = downloaded(self.app.history, self.entries, missing)
                except Exception:
                    logger.exception("Playlist history unavailable")
            try:
                path = typed_folder(folder)
                while not os.path.exists(path) and os.path.dirname(path) != path:
                    path = os.path.dirname(path)
                free = _("{size} GB free", size=f"{shutil.disk_usage(path).free / 1e9:.1f}")
            except (OSError, ValueError):
                free = _("Free space unknown")

            def finish() -> None:
                if self._space_request is request and folder == self.folder.get():
                    self.free = free
                    self._space()
                if initial:
                    self.done = done
                    self.missing = missing
                    self.selected = initial_selection(self.entries, done)
                    self.ready = True
                    self.render()

            return finish

        self._run_check(worker, "playlist-history")

    def render(self) -> None:
        if not self.ready:
            return
        from app.widgets.tabs import missing_parts_text

        query = self.search.get().strip().casefold()
        tree = self.tree
        tree.delete(*tree.get_children())
        for i, e in enumerate(self.entries):
            if query and query not in (e.title + " " + e.section).casefold():
                continue
            tree.insert("", "end", iid=str(i), values=(
                "☑" if i in self.selected else "☐", ltr_base(e.title),
                clock_length(e.duration) if e.duration and 0 < e.duration < math.inf else "", e.section,
                _("Already downloaded") if (e.site, e.id) in self.done else
                missing_parts_text(count) if (count := self.missing.get((e.site, e.id))) else "",
            ), tags=script_fonts.tree_row_tags(tree, e.title))
        self._update_count()

    def _update_count(self) -> None:
        count = ngettext("{n} video, {selected} selected", "{n} videos, {selected} selected",
                         len(self.entries), selected=len(self.selected))
        length = _selected_length(self.entries, self.selected)
        self.count.set(count + "\n" + length if length else count)
        self.add.configure(state="normal" if self.selected and not self.busy else "disabled")

    def select_all(self) -> None:
        select_visible(self.selected, map(int, self.tree.get_children()))
        self.render()

    def clear(self) -> None:
        self.selected.clear()
        self.render()

    def toggle(self, index: int) -> None:
        if index in self.selected:
            self.selected.remove(index)
        elif len(self.selected) < MAX_SELECTED:
            self.selected.add(index)
        self.tree.set(str(index), "tick", "☑" if index in self.selected else "☐")
        self._update_count()

    def _click(self, event: tk.Event) -> None:
        if self.tree.identify_region(event.x, event.y) == "cell":
            row = self.tree.identify_row(event.y)
            if row:
                self.toggle(int(row))

    def _key(self, event: tk.Event) -> str:
        if row := self.tree.focus():
            self.toggle(int(row))
        return "break"

    def submit(self) -> None:
        if self.busy or not self.selected:
            return
        app = self.app
        try:
            rate = parse_download_rate_limit(app.download_rate_limit_var.get())
        except ValueError as error:
            messagebox.showwarning(_("Invalid download speed"), str(error), parent=self)
            return
        folder = self.folder.get()
        try:
            folder = typed_folder(folder)
        except OSError as exc:
            _warn_folder(app, folder, exc)
            return
        entries = [self.entries[i] for i in sorted(self.selected)]
        mode, auto = self.mode.get(), self.auto.get()
        captions = self.captions.get()
        formats = tuple(app.app_config.get("output_formats") or ["srt"])
        output = app.output_format_var.get()
        if mode == "Audio":
            output = output if output in ("mp3", "m4a", "aac", "opus", "flac", "wav") else "mp3"
        elif output not in ("mp4", "mkv", "webm"):
            output = "mp4"
        language = app._selected_transcribe_language()
        translate = bool(app.app_config.get("translate_to_english") and not app._translate_unsupported_reason())
        self.busy = True
        self._update_count()

        def finish(error: OSError | None) -> None:
            self.busy = False
            self._update_count()
            if error:
                _warn_folder(app, folder, error)
                return
            if app.download_service.enqueue_entries(
                entries, mode=mode, output=output, folder=folder, rate=rate,
                auto_transcribe=auto, language=language, translate=translate,
                captions_first=captions, caption_formats=formats,
            ):
                self.destroy()

        def prepare() -> Callable[[], None]:
            error: OSError | None = None
            try:
                os.makedirs(folder, exist_ok=True)
            except (OSError, ValueError, RecursionError) as exc:
                # Invalid or deeply nested paths can fail before mkdir itself.
                error = exc if isinstance(exc, OSError) else OSError(str(exc))
            return lambda: finish(error)

        self._run_check(prepare, "playlist-folder")
