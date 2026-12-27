"""Review a folder addition before handing its paths to the ordinary batch checks."""
from __future__ import annotations

import logging
import threading
import tkinter as tk
from queue import Empty, SimpleQueue
from tkinter import ttk
from typing import TYPE_CHECKING, Any, Callable

from app import rtl_layout
from app.domain.speed_text import duration_text
from app.dpi import place_over, px
from app.i18n import _, ngettext
from app.services.folder_scan import MAX_FILES, ScanResult, is_local_file, scan
from app.theme.bidi_display import ltr_base
from app.theme.tokens import SPACE_SM, SPACE_LG
from app.widgets.error_dialog import show_error
from app.widgets.grab import take_grab_over
from app.widgets.platform import pack_dialog_buttons
from core.task_settings import output_template_for_preflight
from core.watcher import media_duration

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from app.app import BatchChoices


def _count(n: int) -> str:
    return ngettext("{n} recording", "{n} recordings", n)


class FolderDialog(tk.Toplevel):
    def __init__(self, app: Any, stop: threading.Event) -> None:
        super().__init__(app)
        self.title(_("Add a folder"))
        self.transient(app)
        self.app = app
        self.stop = stop
        self.choices: BatchChoices | None = None
        self.result: ScanResult | None = None
        self.include = tk.BooleanVar(self, True)
        self.skip = tk.BooleanVar(self, True)
        self.durations: dict[str, float] = {}
        self._list_after: str | None = None
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda event: self.destroy())
        self.bind("<Destroy>", lambda event: stop.set() if event.widget is self else None)
        body = ttk.Frame(self, padding=px(SPACE_LG))
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(4, weight=1)
        gap = px(SPACE_SM)
        self.summary = ttk.Label(body, text=_("Checking files…"), wraplength=px(470))
        self.summary.grid(row=0, column=0, sticky="ew", pady=(0, gap))
        self.subfolders = ttk.Checkbutton(body, variable=self.include, command=self.refresh)
        self.skip_done = ttk.Checkbutton(body, variable=self.skip, command=self.refresh)
        self.subfolders.grid(row=1, column=0, sticky="w")
        self.skip_done.grid(row=2, column=0, sticky="w")
        self.subfolders.grid_remove()
        self.skip_done.grid_remove()
        self.warning = ttk.Label(body, wraplength=px(470))
        self.warning.grid(row=3, column=0, sticky="ew")
        # An unbounded path column must scroll inside the list instead of
        # making the whole dialog (including its buttons) wider than the display.
        self.listing = ttk.Frame(body, width=px(496), height=px(160))
        self.listing.grid_propagate(False)
        self.listing.grid(row=4, column=0, sticky="nsew", pady=gap)
        self.listing.columnconfigure(0, weight=1)
        self.listing.rowconfigure(0, weight=1)
        self.skipped = ttk.Treeview(self.listing, columns=("path",), show="headings", height=6)
        rtl_layout.keep_ltr(self.skipped)
        self.skipped.heading("path", text=_("Skipped files and folders"), anchor="w")
        self.skipped.column("path", width=px(480), stretch=False)
        ybar = ttk.Scrollbar(self.listing, command=self.skipped.yview)
        xbar = ttk.Scrollbar(self.listing, orient="horizontal", command=self.skipped.xview)
        self.skipped.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        self.skipped.grid(row=0, column=0, sticky="nsew")
        ybar.grid(row=0, column=1, sticky="ns")
        xbar.grid(row=1, column=0, sticky="ew")
        actions = ttk.Frame(body)
        actions.grid(row=5, column=0, sticky="ew")
        self.add = ttk.Button(actions, text=_("Add to queue"), command=self.submit,
                              style="Accent.TButton", state="disabled")
        self.cancel = ttk.Button(actions, text=_("Cancel"), command=self.destroy)
        pack_dialog_buttons(self.add, self.cancel)
        place_over(self, app)
        take_grab_over(app, self)
        self.cancel.focus_set()

    def show_result(self, result: ScanResult) -> None:
        self.result = result
        if result.nested:
            self.subfolders.configure(text=_("Include recordings in subfolders ({count})", count=len(result.nested)))
            self.subfolders.grid()
        if result.done:
            self.skip_done.grid()
        self.refresh()
        self._read_lengths(result.selected())

    def refresh(self) -> None:
        result = self.result
        if result is None:
            return
        include, skip = self.include.get(), self.skip.get()
        done = [p for p in result.files if p in result.done and (include or p not in result.nested)]
        self.skip_done.configure(text=_("Skip files with a transcript ({count})", count=len(done)))
        selected = result.selected(include, skip)
        self.add.configure(state="normal" if selected else "disabled")
        self._summary(selected)
        warnings = []
        available = len(result.files) - (0 if include else len(result.nested))
        if not skip and available > MAX_FILES:
            warnings.append(_("Only the first {count} recordings will be added.", count=MAX_FILES))
        elif result.capped:
            warnings.append(_("The scan stopped early. Choose smaller folders to see all files."))
        if result.history_failed:
            warnings.append(_("Could not check History."))
        if result.unavailable:
            warnings.append(_("Skipped links, online-only files or items that could not be checked."))
        if result.marked:
            warnings.append(ngettext("Skipped {n} marked folder", "Skipped {n} marked folders", result.marked))
            warnings.append(_("To skip a folder, put a .wts-skip file in it."))
        self.warning.configure(text="\n".join(warnings))
        skipped = (done if skip else []) + result.unavailable
        if self._list_after is not None:
            self.after_cancel(self._list_after)
            self._list_after = None
        self.skipped.delete(*self.skipped.get_children())
        if skipped:
            # A finished library can be much larger than one addition.
            def append(start: int = 0) -> None:
                self._list_after = None
                for path in skipped[start:start + 100]:
                    self.skipped.insert("", "end", values=(ltr_base(path),))
                if start + 100 < len(skipped):
                    self._list_after = self.after(10, append, start + 100)

            append()
            self.skipped.column("path", width=px(max(480, max(map(len, skipped)) * 14)))
            self.listing.grid()
        else:
            self.listing.grid_remove()

    def _summary(self, selected: list[str]) -> None:
        if selected and all(p in self.durations for p in selected):
            length = duration_text(sum(self.durations[p] for p in selected))
            text = ngettext("{n} recording, {length} of audio", "{n} recordings, {length} of audio",
                            len(selected), length=length)
        else:
            text = _count(len(selected))
        self.summary.configure(text=text)

    def _read_lengths(self, paths: list[str]) -> None:
        # A cold network probe can take seconds. The button is already live.
        stop = self.stop
        messages: SimpleQueue[tuple[str, float | None]] = SimpleQueue()

        def worker() -> None:
            for path in paths:
                if stop.is_set():
                    return
                try:
                    length = media_duration(path) if is_local_file(path) else None
                except Exception:
                    length = None
                messages.put((path, length))

        remaining = len(paths)

        def poll() -> None:
            nonlocal remaining
            if stop.is_set():
                return
            before = remaining
            while remaining:
                try:
                    path, seconds = messages.get_nowait()
                except Empty:
                    break
                if seconds and seconds > 0:
                    self.durations[path] = seconds
                remaining -= 1
            if before != remaining and self.result is not None:
                self._summary(self.result.selected(self.include.get(), self.skip.get()))
            if remaining:
                self.after(200, poll)

        try:
            threading.Thread(target=worker, daemon=True, name="folder-lengths").start()
        except RuntimeError:
            return
        self.after(200, poll)

    def submit(self) -> None:
        if self.result is None:
            return
        paths = self.result.selected(self.include.get(), self.skip.get())
        self.destroy()
        if paths and not self.app._closing:
            self.app._bulk_enqueue(paths, folder=True, choices=self.choices)


def add_folder(app: Any, folders: list[str], *, dropped: bool = False,
               files: list[str] | None = None, choices: BatchChoices | None = None,
               current: Callable[[], bool] = lambda: True) -> None:
    """Scan on a worker. A plain dropped folder needs no new decision."""
    if app._closing or not folders:
        return
    from app.app import batch_choices

    choices = choices or batch_choices(app)
    stop = threading.Event()
    history = getattr(app, "history", None)
    config = dict(getattr(app, "app_config", {}))
    if choices:
        config.update(language=None if choices.pair else choices.language,
                      translate_to_english=choices.translate and not choices.translation_warning,
                      output_filename_template=choices.template)
    window = None if dropped and len(folders) == 1 and not files else FolderDialog(app, stop)
    counts: SimpleQueue[int] = SimpleQueue()

    def poll() -> None:
        if stop.is_set() or window is None or window.result is not None:
            return
        latest = None
        while not counts.empty():
            latest = counts.get()
        if latest is not None:
            window.summary.configure(text=_count(latest))
        window.after(150, poll)

    def work() -> ScanResult | None:
        try:
            config["output_filename_template"] = output_template_for_preflight(config)
            return scan(folders, files=files or (), history=history, config=config,
                        progress=counts.put, cancelled=stop.is_set)
        except Exception:
            logger.exception("Could not check a folder addition")
            return None

    def done(result: ScanResult | None) -> None:
        if stop.is_set() or app._closing:
            return
        if result is None:
            if window:
                window.destroy()
            show_error(app, _("Error"), _("Could not check the files or folders."))
            return
        if result.unreadable or result.too_long:
            from app.app import _report_too_long, _report_unreadable

            _report_unreadable(app, result.unreadable)
            _report_too_long(app, result.too_long)
            if stop.is_set() or app._closing:
                return
        needs_review = result.capped or result.unavailable or result.marked
        if not result.files and not (result.unavailable or result.marked):
            if window:
                window.destroy()
            if not result.unreadable and not result.too_long:
                show_error(app, _("Cannot transcribe these files"), _("None of the chosen files is audio or video."))
            return
        simple = not (result.done or result.nested or result.history_failed or needs_review)
        submitted = choices._replace(template=config["output_filename_template"]) if choices else None
        if window is None and config.get("transcribe_backend") == app.app_config.get("transcribe_backend"):
            if len(result.files) == 1 and not needs_review:
                from app.app import _pick_dropped_file

                if current():
                    _pick_dropped_file(app, result.files[0])
                return
            if simple:
                app._bulk_enqueue(result.files, folder=True, choices=submitted)
                return
        review = window or FolderDialog(app, stop)
        review.choices = submitted
        review.show_result(result)

    if window:
        poll()
    app._run_input_check(work, done)
