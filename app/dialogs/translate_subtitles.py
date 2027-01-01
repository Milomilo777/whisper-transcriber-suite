"""A side-by-side subtitle editor. Only committed lines appear in the table."""
from __future__ import annotations

import queue
import sqlite3
import threading
import time
import tkinter as tk
import weakref
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk
from typing import Any

from app import rtl_layout, shortcuts
from app.dpi import px
from app.domain.languages import SUBTITLE_LANGUAGES, subtitle_language_label
from app.i18n import _, ngettext, one_row, reading_order
from app.theme import script_fonts, tokens
from app.widgets.reading_text import EditView, ReadingText, begins_rtl
from app.widgets.status_bar import clip_to_width
from core import distribution, offline, tinytranslate as tt
from core.paths import save_suggestion
from core.subtitle_translate import (
    Draft, IncompleteDraft, InvalidRow, InvalidTarget, SourceChanged, StaleDraft, UnsupportedFormat, last_target,
)
from core.writers.base import fmt_srt_time


def _worker(parent: tk.Misc, work: Callable[[], Any], done: Callable[[Any, Exception | None], None]) -> None:
    results: queue.SimpleQueue[tuple[Any, Exception | None]] = queue.SimpleQueue()

    def run() -> None:
        try:
            results.put((work(), None))
        except Exception as exc:
            results.put((None, exc))

    def poll() -> None:
        try:
            result = results.get_nowait()
        except queue.Empty:
            parent.after(20, poll)
        else:
            done(*result)

    try:
        threading.Thread(target=run, name="subtitle-draft", daemon=False).start()
    except RuntimeError as exc:
        done(None, exc)
        return
    parent.after(20, poll)


def _error(error: Exception) -> str:
    if isinstance(error, SourceChanged):
        return _("Could not read this subtitle track.")
    if isinstance(error, InvalidRow):
        return _("Check the text and times in subtitle {number}.", number=error.args[0])
    if isinstance(error, InvalidTarget):
        return _("Choose a language or enter a code such as es.")
    if isinstance(error, UnsupportedFormat):
        return _("Choose an SRT, VTT or transcript JSON file.")
    if isinstance(error, StaleDraft):
        return _("Another window changed this draft. Copy your text and reopen the draft.")
    if isinstance(error, IncompleteDraft):
        return _("The saved draft is incomplete. The app kept it for recovery.")
    if isinstance(error, sqlite3.Error):
        return _("Could not access the draft. Check free disk space and try again.")
    if isinstance(error, OSError):
        return _("Could not access the file. Check the folder permissions and free disk space.")
    if isinstance(error, RuntimeError):
        return _("Something went wrong.")
    return _("Check that every subtitle has text and valid start and end times.")


_pickers: weakref.WeakSet[tk.Toplevel] = weakref.WeakSet()


def dismiss_pickers(owner: tk.Misc) -> None:
    """Dismiss language prompts while the closing viewer waits for its player."""
    for picker in list(_pickers):
        if picker.master is owner or isinstance(owner, tk.Tk) and picker.tk is owner.tk:
            _pickers.discard(picker)
            if picker.winfo_exists():
                picker.destroy()


def open_translation(parent: tk.Misc, path: str = "", segments: list[dict] | None = None,
                     seek: Callable[[float], None] | None = None, *,
                     current: Callable[[], bool] | None = None, source: str | None = None) -> None:
    def closing() -> bool:
        node: tk.Misc | None = parent
        while node is not None:
            if node.__dict__.get("_closing"):
                return True
            node = node.master
        return not parent.winfo_exists()

    if closing():
        return
    title = _("Translate subtitles…")
    if not path:
        path = filedialog.askopenfilename(parent=parent, title=title,
                                          filetypes=[(_("Subtitles"), "*.srt *.vtt *.json")])
        if not path or closing():
            return
    picker = tk.Toplevel(parent)
    _pickers.add(picker)

    def active() -> bool:
        return not closing() and bool(picker.winfo_exists())

    picker.title(title)
    frame = ttk.Frame(picker, padding=16)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=_("Target language:")).pack(anchor="w")
    codes = {subtitle_language_label(name): tags.split(",")[0]
             for name, tags in SUBTITLE_LANGUAGES if tags}
    if not distribution.is_store_build():
        codes.update({_('Assamese'): 'as', _('Bashkir'): 'ba', _('Cantonese'): 'yue',
                      _('Odia'): 'or', _('Tatar'): 'tt', _('Turkmen'): 'tk'})
    choice = ttk.Combobox(frame, values=list(codes), width=30)
    choice.pack(fill="x", pady=8)
    ttk.Label(frame, wraplength=320, text=_(
        "Save creates a subtitle file without the original formatting.")).pack(anchor="w")
    snapshot = [dict(s) for s in segments] if segments is not None else None

    def loaded(draft: Draft, error: Exception | None) -> None:
        if not active():
            return
        if error:
            start.configure(state="normal")
            choice.configure(state="normal")
            messagebox.showerror(title, _error(error), parent=picker)
            return
        if draft.damaged:
            messagebox.showwarning(title, _("The old draft could not be read. It was kept at {path}.",
                                            path=str(draft.damaged)), parent=picker)
            if not active():
                return
        if draft.carried is not None:
            copied = ngettext("Copied {n} translation from an earlier draft.",
                              "Copied {n} translations from an earlier draft.", draft.carried)
            remaining = ngettext("{n} line still needs a translation.",
                                 "{n} lines still need a translation.", draft.empty)
            messagebox.showinfo(title, copied + "\n" + remaining, parent=picker)
            if not active():
                return
        picker.destroy()
        if not closing():
            Editor(parent, draft, seek, source)

    def load() -> None:
        if not active() or start.instate(["disabled"]):
            return
        value = choice.get().strip()
        code = codes.get(value, value.lower())
        start.configure(state="disabled")
        choice.configure(state="disabled")

        def read() -> Draft:
            if current and not current():
                raise SourceChanged
            return Draft.open(Path(path), code, segments=snapshot)

        _worker(picker, read, loaded)

    def restore(code: str, error: Exception | None) -> None:
        if not active():
            return
        if code and not choice.get():
            choice.set(next((name for name, tag in codes.items() if tag.lower() == code.lower()), code))
        start.configure(state="normal")

    start = ttk.Button(frame, text=_("Open"), command=load, style="Accent.TButton", state="disabled")
    start.pack(anchor="e", pady=(12, 0))
    picker.bind("<Return>", lambda event: load())
    picker.bind("<Escape>", lambda event: picker.destroy())
    rtl_layout.mirror_window(picker)
    choice.focus_set()
    _worker(picker, last_target, restore)


def _cell(text: str) -> str:
    text = " ".join(text[:300].split())
    return one_row(reading_order(text, rtl=begins_rtl(text)))


_editors: weakref.WeakSet[Editor] = weakref.WeakSet()


def defer_close(owner: tk.Misc, resume: Callable[[], None]) -> bool:
    """Close one child at a time. A failed keep cancels the whole close request."""
    for editor in list(_editors):
        if editor.master is owner or editor.app_root is owner:
            editor.close(resume, exiting=editor.app_root is owner)
            return True
    return False


class Editor(tk.Toplevel):
    def __init__(self, parent: tk.Misc, draft: Draft, seek: Callable[[float], None] | None = None,
                 source: str | None = None):
        super().__init__(parent)
        root: tk.Misc = parent
        while root.master is not None:
            root = root.master
        self.app_root = root
        self._closing = False
        self._after_close: Callable[[], None] | None = None
        self._exiting = False
        self._responding = False
        self.draft = draft
        self.busy = False
        self.current = draft.position
        self.title(_("Translate subtitles…") + f"  {draft.source.name} → {draft.target}")
        self.geometry(f"{min(900, self.winfo_screenwidth()-48)}x{min(560, self.winfo_screenheight()-96)}")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.status = tk.StringVar(self)
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 8))
        search = ttk.Entry(bar, width=1)
        search.pack(side="left", fill="x", expand=True)
        search.bind("<Return>", lambda event: self.find(search.get()))
        shortcuts.bind_shortcut(self, "f", search.focus_set)
        ttk.Button(bar, text=_("Find next"), command=lambda: self.find(search.get())).pack(side="left", padx=8)
        ttk.Button(bar, text=_("Next untranslated line"), command=lambda: self.find("")).pack(side="left")
        self.cancel: threading.Event | None = None
        if tt.language(draft.target) in tt.LANGUAGES and not distribution.is_store_build():
            self._machine_bar(body, source)
        footer = ttk.Frame(body)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        # Leave the whole row for translated warnings, even with long action labels.
        status = ttk.Label(footer, textvariable=self.status, width=1)
        status.pack(fill="x")
        status.bind("<Configure>", lambda event: status.configure(wraplength=max(1, event.width - 4)))
        ttk.Button(footer, text=_("Save"), command=self.save).pack(side="right")
        keep = _("Keep and continue ({shortcut})", shortcut=shortcuts.accel_text("Return"))
        ttk.Button(footer, text=keep, command=self.advance,
                   style="Accent.TButton").pack(side="right", padx=8)
        if hasattr(self, "fill"):
            self.clear_machine = ttk.Button(footer, text=_("Clear machine drafts"), command=self._clear_machine)
            self.clear_machine.pack(side="left")
        fields = ttk.Frame(body)
        fields.pack(side="bottom", fill="x", pady=(8, 0))
        self.original = ReadingText(fields, width=1, height=2, wrap="word", takefocus=False)
        self.original.pack(fill="x", pady=(0, 4))
        self.box = tk.Text(fields, width=1, height=2, wrap="word", undo=True)
        self.box.pack(fill="x")
        script_fonts.use_text_font(self.original)
        script_fonts.use_text_font(self.box)
        self.view = EditView(self.box)
        self.view.configure(height=2)
        shortcuts.bind_shortcut(self.box, "Return", self.advance)
        style = ttk.Style(self)
        foreground = tokens.themed(tokens.TEXT_MUTED)
        style.configure("Translation.Treeview", foreground=foreground)
        style.configure("Translation.Treeview.Heading", foreground=foreground)
        self.tree = tree = ttk.Treeview(body, style="Translation.Treeview", columns=("time", "source", "target"),
                                        show="headings", selectmode="browse", height=4)
        face = font.Font(root=tree, font=ttk.Style(tree).lookup("Treeview", "font"))
        clock_width = face.measure("⚠ 00:00:00,000") + 20
        for key, heading in (("time", _("Time")), ("source", _("Original")), ("target", _("Translation"))):
            tree.heading(key, text=heading)
            tree.column(key, width=clock_width if key == "time" else 180, stretch=key != "time",
                        minwidth=clock_width if key == "time" else 50)
        scroll = ttk.Scrollbar(body, command=tree.yview)
        scroll.pack(side="right", fill="y")
        self._fit_pending = False

        @lru_cache(maxsize=128)
        def preview(raw: str, width: int, tag: str) -> str:
            spec = tree.tag_configure(tag, "font") if tag else ""

            def measure(s: str) -> int:
                return int(tree.tk.call("font", "measure", spec or str(face), _cell(s)))

            return _cell(clip_to_width(" ".join(raw.split()), width, measure))

        self._preview = preview

        def scrolled(first: float, last: float) -> None:
            scroll.set(first, last)
            self._fit_later()

        tree.configure(yscrollcommand=scrolled)
        tree.bind("<Configure>", self._fit_later)
        tree.bind("<ButtonRelease-1>", self._fit_later)
        tree.pack(fill="both", expand=True)
        tree.bind("<<TreeviewSelect>>", self._selected)
        if seek:
            tree.bind("<Double-1>", lambda event: self._seek(event, seek))
        rtl_layout.mirror_window(self)
        self._populate(0)
        self._show()
        _editors.add(self)

    def _machine_bar(self, parent: ttk.Frame, source: str | None) -> None:
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(0, 8))
        names = {tt.language(tags.split(",")[0]): subtitle_language_label(name)
                 for name, tags in SUBTITLE_LANGUAGES if tags}
        names.update({"as": _("Assamese"), "ba": _("Bashkir"), "yue": _("Cantonese"),
                      "or": _("Odia"), "tt": _("Tatar"), "tk": _("Turkmen")})
        target = tt.language(self.draft.target)
        self.sources = {names[t]: t for t in tt.LANGUAGES if t != target}
        ttk.Label(row, text=_("From")).pack(side="left")
        self.origin = ttk.Combobox(row, state="readonly", values=sorted(self.sources), width=12)
        self.origin.pack(side="left", fill="x", expand=True, padx=8)
        saved = next((line.machine for line in self.draft.lines if line.machine), "")
        lang = saved or tt.language(source or "")
        if lang in names and lang != target:
            self.origin.set(names[lang])
        ttk.Label(row, text=_("To {language}", language=names[target])).pack(side="left")
        self.fill = ttk.Button(row, text=_("Translate missing lines"), command=self._translate)
        self.fill.pack(side="right")
        ttk.Label(row, text=_("TinyTranslate · Telegram")).pack(side="right", padx=8)

    def _clear_machine(self) -> None:
        def cleared(unused: Any, error: Exception | None) -> None:
            self.busy = False
            self.box.configure(state="normal")
            if error:
                messagebox.showerror(_("Could not save the draft"), _error(error), parent=self)
                return
            self._show()
            self._refresh(0)

        def confirm() -> None:
            if self._closing:
                return
            if not any(line.machine for line in self.draft.lines):
                self.status.set(_("No machine drafts."))
                return
            if messagebox.askyesno(_("Clear machine drafts"),
                    _("Clear all machine drafts? Lines you wrote, edited or kept will stay."),
                    parent=self, default="no"):
                self.busy = True
                self.box.configure(state="disabled")
                _worker(self, self.draft.clear_machine,
                        lambda result, error: self._respond(cleared, result, error))

        if not self.busy and not self._closing:
            self._keep(self.current, confirm)

    def _translate(self) -> None:
        if self.cancel:
            self.cancel.set()
            return
        if self.busy or self._closing:
            return
        source = self.sources.get(self.origin.get())
        if not source:
            self.origin.focus_set()
            self.status.set(_("Choose the original language."))
            return
        self._keep(self.current, lambda: self._start_translation(source))

    def _start_translation(self, source: str) -> None:
        if self._closing:
            return
        if not self.draft.empty:
            self.status.set(_("No untranslated lines."))
            return
        if any(line.machine and line.machine != source for line in self.draft.lines):
            self.status.set(_("Keep or clear the existing machine drafts first."))
            return
        self.busy = True
        self.cancel = stop = threading.Event()
        self.box.configure(state="disabled")
        self.origin.configure(state="disabled")
        self.fill.configure(text=_("Cancel"))
        target = self.draft.target
        updates: queue.SimpleQueue[str] = queue.SimpleQueue()

        def poll() -> None:
            if self.cancel is stop:
                while not updates.empty():
                    self.status.set(updates.get())
                self.after(100, poll)

        def finish(unused: Any, error: Exception | None) -> None:
            self.cancel = None
            self.busy = False
            self.fill.configure(text=_("Translate missing lines"))
            self.origin.configure(state="readonly")
            self.box.configure(state="normal")
            self._show()
            self._refresh(0)
            if error and not stop.is_set():
                if isinstance(error, tt.Unavailable):
                    if offer := getattr(self.app_root, "offer_js_runtime", None):
                        offer()  # The install button is otherwise there for a YouTube link only.
                    message = _("TinyTranslate needs Deno. Install it on the Download tab.")
                elif isinstance(error, offline.OfflineModeError):
                    message = _("Work offline is on. Missing files: {files}", files=", ".join(needed))
                elif isinstance(error, RuntimeError):
                    message = _("TinyTranslate stopped. Check the download and try again.")
                else:
                    message = _error(error)
                messagebox.showerror(_("Translate subtitles…"), message, parent=self)
            elif self.draft.empty and not self.draft.lines[self.current].machine:
                self.status.set(ngettext("{n} line still needs a translation.",
                                         "{n} lines still need a translation.", self.draft.empty))

        needed: list[str] = []

        def check() -> tuple[Path, list[str], bool]:
            root = tt.folder()
            return root, tt.missing(root, source, target), offline.is_offline()

        def checked(result: tuple[Path, list[str], bool], error: Exception | None) -> None:
            if error or stop.is_set():
                finish(None, error)
                return
            root, missing, disconnected = result
            needed.extend(missing)
            if missing:
                size = sum(tt.files(source, target)[key][0] for key in missing)
                if disconnected:
                    finish(None, offline.OfflineModeError("TinyTranslate"))
                    return
                if not messagebox.askyesno(
                        _("Translate subtitles…"),
                        _("Download TinyTranslate · Telegram ({size} MB) to translate on this computer?",
                          size=f"{size / 1e6:.1f}") + "\n\n" + "Dmytro Karaush · Apache-2.0\n" +
                        tt.PROJECT + "\n" + str(root), parent=self, default="no"):
                    finish(None, None)
                    return

            if stop.is_set():
                finish(None, None)
                return

            def work() -> None:
                tt.install(root, source, target, needed, stop,
                           lambda n, total: updates.put(f"TinyTranslate · {n * 100 // total}%"))
                started = time.monotonic()

                def progress(n: int, total: int) -> None:
                    seconds = int((time.monotonic() - started) * (total - n) / n)
                    updates.put(f"TinyTranslate · {n} / {total} · ~{seconds // 60}:{seconds % 60:02d}")

                tt.run(root, self.draft, source, stop, progress)

            _worker(self, work, finish)

        self.status.set(_("TinyTranslate · Telegram"))
        poll()
        _worker(self, check, checked)

    def _refresh(self, start: int) -> None:
        end = min(start + 50, len(self.draft.lines))
        for i in range(start, end):
            if self.tree.exists(str(i)):
                self._row(i)
        if end < len(self.draft.lines):
            self.after(1, self._refresh, end)

    def destroy(self) -> None:
        if self.cancel:
            self.cancel.set()
        _editors.discard(self)
        super().destroy()

    def _seek(self, event: tk.Event, seek: Callable[[float], None]) -> None:
        row = self.tree.identify_row(event.y)
        if row:
            seek(self.draft.lines[int(row)].start)

    def _populate(self, start: int) -> None:
        stop = min(start + 100, len(self.draft.lines))
        for i in range(start, stop):
            if not self.tree.exists(str(i)):
                self._row(i)
        if stop < len(self.draft.lines):
            self.after(1, self._populate, stop)

    def _row(self, i: int) -> None:
        line = self.draft.lines[i]
        mark = "⚠ " if self.draft.copied(i) or self.draft.warning(i) else ""
        if line.machine:
            mark = "✎ " if line.translation and not mark else "⚠ "
        time = mark + fmt_srt_time(line.start)
        values = (time, _cell(line.prefix + line.original), _cell(line.translation))
        tags = script_fonts.tree_row_tags(self.tree, *values, language=self.draft.target)
        if self.tree.exists(str(i)):
            self.tree.item(str(i), values=values, tags=tags)
            self._fit_later()
        else:
            self.tree.insert("", i, iid=str(i), values=values, tags=tags)

    def _fit_later(self, event: tk.Event | None = None) -> None:
        if not self._fit_pending:
            self._fit_pending = True
            self.after_idle(self._fit_visible)

    def _fit_visible(self) -> None:
        # Tk clips the right edge, which loses the beginning of Persian.
        # Fit logical prefixes before shaping, only for the rows on screen.
        self._fit_pending = False
        tree = self.tree
        rows = dict.fromkeys(tree.identify_row(y) for y in range(0, tree.winfo_height(), 8))
        for iid in rows:
            if not iid:
                continue
            line = self.draft.lines[int(iid)]
            tags = tree.item(iid, "tags")
            for column, raw in (("source", line.prefix + line.original), ("target", line.translation)):
                width = int(tree.column(column, "width")) - px(14)
                shown = self._preview(raw[:300], width, tags[0] if tags else "")
                if tree.set(iid, column) != shown:
                    tree.set(iid, column, shown)

    def _select(self) -> None:
        iid = str(self.current)
        if not self.tree.exists(iid):
            self._row(self.current)
        if self.tree.selection() != (iid,):
            self.tree.selection_set(iid)
        self.tree.focus(iid)
        self.tree.see(iid)

    def _show(self) -> None:
        self.current = self.draft.position
        self._select()
        line = self.draft.lines[self.current]
        self.original.configure(state="normal")
        self.original.clear_text()
        text = line.prefix + line.original
        rtl = begins_rtl(line.original)
        self.original.add_text(reading_order(text, rtl=rtl), text, rtl=rtl)
        self.original.configure(state="disabled")
        self.box.delete("1.0", "end")
        self.box.insert("1.0", line.translation)
        self.box.edit_reset()
        self.view.follow()
        self.box.focus_set()
        details = [f"{self.current + 1} / {len(self.draft.lines)}"]
        if line.machine:
            details[0] += " · " + (_("Machine draft") if line.translation else _("Translation failed. Edit this line."))
        if self.draft.copied(self.current):
            details.append(_("This line matches the source. Check the translation."))
        if self.draft.warning(self.current):
            details.append(_("Too long to read in time"))
        self.status.set("\n".join(details))

    def _selected(self, event: tk.Event) -> None:
        selection = self.tree.selection()
        if selection and int(selection[0]) != self.current:
            if self.busy:
                self._select()
            else:
                self._keep(int(selection[0]))

    def _respond(self, action: Callable[..., None], *args: Any) -> None:
        # File dialogs can run the close timer before the next write starts.
        # Keep the owner alive through the entire reply, including a retry.
        previous = self._responding
        self._responding = True
        try:
            action(*args)
        finally:
            self._responding = previous

    def _keep(self, destination: int, after: Callable[[], None] | None = None,
              *, closing: bool = False, accept: bool = False) -> None:
        if self.busy:
            return
        old = self.current
        text = self.box.get("1.0", "end-1c")
        if destination == old and text == self.draft.lines[old].translation and not (
                accept and self.draft.lines[old].machine):
            if after:
                self._respond(after)
            return
        self.busy = True
        self.box.configure(state="disabled")

        def kept(result: Any, error: Exception | None) -> None:
            self.busy = False
            self.box.configure(state="normal")
            if error:
                self._select()
                if closing and after:
                    if messagebox.askyesno(
                        _("Discard changes?"),
                        _error(error) + "\n\n" + _("Discard your changes to this line and close?"),
                        parent=self, default="no",
                    ):
                        after()
                    else:
                        self._closing = False
                        self._after_close = None
                        self._exiting = False
                        self.box.focus_set()
                else:
                    messagebox.showerror(_("Could not save the draft"), _error(error), parent=self)
                return
            for i in (old - 1, old, old + 1):
                if self.tree.exists(str(i)):
                    self._row(i)
            self._show()
            if after:
                after()

        def write() -> None:
            if self.draft.lines[old].machine and not accept:
                self.draft.keep(old, text, destination, accept=False)
            else:
                self.draft.keep(old, text, destination)

        _worker(self, write,
                lambda result, error: self._respond(kept, result, error))

    def advance(self, event: tk.Event | None = None) -> str:
        self._keep(min(self.current + 1, len(self.draft.lines) - 1), accept=True)
        return "break"

    def find(self, query: str) -> None:
        def search() -> None:
            index = self.draft.find(query)
            if index is None:
                self.status.set(_("No match"))
            else:
                self._keep(index)

        self._keep(self.current, search)

    def close(self, resume: Callable[[], None] | None = None, *, exiting: bool = False) -> None:
        # An app exit includes closing the viewer. Continue only the widest
        # request, even if a line was already being kept for a narrower one.
        if resume is not None and (self._after_close is None or (exiting and not self._exiting)):
            self._after_close = resume
            self._exiting = exiting
        if self._closing:
            return
        self._closing = True
        if self.cancel:
            self.cancel.set()

        def finish() -> None:
            continuation, self._after_close = self._after_close, None
            self.destroy()
            if continuation:
                continuation()

        def flush() -> None:
            if self.busy or self._responding:
                self.after(25, flush)
            else:
                self._keep(self.current, finish, closing=True)

        flush()

    def save(self) -> None:
        self._keep(self.current, self._confirm)

    def _confirm(self) -> None:
        if any(line.machine and line.translation for line in self.draft.lines) and not messagebox.askyesno(
                _("Translate subtitles…"), _("Save unreviewed machine drafts?"), parent=self, default="no"):
            return
        missing = self.draft.empty
        if missing and not messagebox.askyesno(
            _("Translate subtitles…"),
            ngettext("Keep the original text for {n} untranslated line?",
                     "Keep the original text for {n} untranslated lines?", missing),
            parent=self, default="no",
        ):
            return
        ext = self.draft.source.suffix.lower()
        if ext == ".json":
            ext = ".srt"
        name = self.draft.source.stem + "." + self.draft.target + ext
        if name != self.draft.suggested_name:
            self._save_as(bool(missing))
        else:
            self._publish(bool(missing))

    def _save_as(self, originals: bool, *, snapshot: bool = False) -> None:
        name = self.draft.suggested_name
        if snapshot:
            stem, language, extension = name.rsplit(".", 2)
            name = save_suggestion("snapshot-" + stem, f".{language}.{extension}")
        other = filedialog.asksaveasfilename(parent=self, title=_("Save As..."), initialfile=name,
                                             defaultextension=Path(name).suffix)
        if other:
            self._publish(originals, Path(other), snapshot=snapshot)

    def _publish(self, originals: bool, destination: Path | None = None, *, snapshot: bool = False) -> None:
        self.busy = True
        self.box.configure(state="disabled")

        def saved(path: Path, error: Exception | None) -> None:
            self.busy = False
            self.box.configure(state="normal")
            if isinstance(error, SourceChanged):
                if messagebox.askyesno(
                    _("Translate subtitles…"),
                    _("The original file changed or is unavailable. Reopen it for the latest version. "
                      "Save a copy with the earlier text and times?"),
                    parent=self, default="no",
                ):
                    self._save_as(originals, snapshot=True)
            elif error:
                messagebox.showerror(_("Could not save subtitles"), _error(error), parent=self)
                if isinstance(error, OSError):
                    self._save_as(originals, snapshot=snapshot)
            else:
                self.status.set(_("Saved {name}", name=path.name))

        _worker(self, lambda: self.draft.save(use_original=originals, destination=destination,
                                              snapshot=snapshot, allow_machine=True),
                lambda path, error: self._respond(saved, path, error))
