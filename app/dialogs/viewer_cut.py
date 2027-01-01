"""In-place transcript cutting. Workers do all disk and media operations."""
from __future__ import annotations

import errno
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Callable

from app import rtl_layout, rtl_shaping, shortcuts
from app.dialogs import media_audio, rough_files, viewer_exports, viewer_sound
from app.i18n import _, reading_order
from app.theme import script_fonts
from app.widgets.notice import notify
from app.widgets.reading_text import ReadingText, begins_rtl
from core.paths import windows_io_path
from core.rough_cut import PERSIAN_FILLERS


def open_cut(viewer: Any) -> None:
    if not viewer.media_path:
        notify(viewer, _("Media: (none found next to JSON)"), "warning")
        return
    if viewer._dirty or not viewer._disk_stamp:
        notify(viewer, _("Save the transcript first."), "warning")
        return
    if viewer.vlc_player and media_audio.playback_requested(viewer):
        media_audio.pause_transcript_audio(viewer)
    CutView(viewer)


class CutView(ttk.Frame):
    def __init__(self, viewer: Any):
        super().__init__(viewer, padding=8)
        self.viewer = viewer
        self.place(x=0, y=0, relwidth=1, relheight=1)
        self.lift()
        self.busy = self.closed = False
        self.job: rough_files.Job | None = None
        self.player: viewer_sound.Playback | None = None
        self.cleanup: Callable[[], None] | None = None
        self.undo: list[set[int]] = []
        self.spans: list[tuple[int, int]] = []
        self.strikes: set[int] = set()
        self.cancel = threading.Event()
        self.controls: list[ttk.Button] = []
        self.position = self.fraction = 0.
        self.bind("<Destroy>", self._destroyed)

        def row() -> ttk.Frame:
            frame = ttk.Frame(self)
            frame.pack(fill="x", pady=2)
            return frame

        def add(widget: Any, grow: bool = False) -> Any:
            widget.pack(**rtl_layout.pack_kw(self, side="left", padx=2, expand=grow, fill="x" if grow else "none"))
            return widget

        def button(frame: ttk.Frame, label: str, action: Callable, primary: bool = False) -> ttk.Button:
            b = ttk.Button(frame, text=label, command=action, style="Accent.TButton" if primary else "TButton")
            self.controls.append(b)
            return add(b)

        head = row()
        self.back = button(head, _("Back"), self._back)
        add(ttk.Label(head, text=_("Make a rough cut")))
        self.track = add(ttk.Label(head, width=1, anchor="center"), True)
        self.play = button(head, _("Play"), lambda: self._make(True))
        self.save = button(head, _("Save a copy"), lambda: self._make(False), True)
        helper = row()
        button(helper, _("Leave out filler words"), self._fillers)
        self.words = ttk.Entry(helper, width=12, exportselection=False)
        # "um" is a word in German and Portuguese: suggest only the list of the transcript's language.
        from app.dialogs.transcript_viewer import _filler_words_for, _language_code
        self.language = _language_code(viewer.language)
        self.words.insert(0, ", ".join(PERSIAN_FILLERS if self.language == "fa" else _filler_words_for(self.language)))
        add(self.words, True)
        pauses = row()
        button(pauses, _("Leave out long pauses"), self._pauses)
        self.length = ttk.Spinbox(pauses, from_=.25, to=3600, increment=.25, width=6)
        self.length.set("2")
        add(self.length)
        add(ttk.Label(pauses, text=_("seconds")))
        actions = row()
        button(actions, _("Leave out"), self._leave)
        button(actions, _("Restore"), lambda: self._change(self._ids(), True))
        self.undo_button = button(actions, _("Undo"), self._undo)
        self.count = add(ttk.Label(actions, width=1, anchor="center"), True)
        self.stop = add(ttk.Button(actions, text=_("Cancel"), command=self._cancel))
        self.stop.state(["disabled"])
        self.status = ttk.Label(self, anchor="center")
        self.status.pack(fill="x", pady=4)
        self.bar = ttk.Progressbar(self)
        self.bar.pack(fill="x")
        scroll = ttk.Scrollbar(self)
        scroll.pack(**rtl_layout.pack_kw(self, side="right", fill="y"))
        self.box = ReadingText(self, width=1, height=1, wrap="word", exportselection=False,
                               takefocus=True, padx=12, pady=8, spacing1=6, state="disabled")
        script_fonts.use_text_font(self.box)
        self.box.pack(fill="both", expand=True)
        self.box.on_scroll = scroll.set
        scroll.configure(command=self.box.yview)
        self.box.bind("<Delete>", self._leave)
        self.box.bind("<space>", lambda event: self._make(True))
        shortcuts.bind_shortcut(self.box, "z", self._undo)
        for widget in [*self.controls, self.stop, self.box, self.words, self.length, scroll]:
            widget.bindtags(tuple(t for t in widget.bindtags() if t != str(viewer)))
            widget.bind("<Escape>", self._back)
        self.box.bind("<Tab>", lambda event: self._focus(self.back))
        self.back.bind("<Shift-Tab>", lambda event: self._focus(self.box))
        if self.tk.call("tk", "windowingsystem") == "x11":
            self.back.bind("<ISO_Left_Tab>", lambda event: self._focus(self.box))
        self.box.focus_set()
        self.media = viewer.media_path
        path = Path(windows_io_path(viewer.json_path))
        source = Path(windows_io_path(self.media))
        self.rows = viewer.segments
        args = source, path, viewer._disk_stamp, viewer._export_source, viewer._chosen_audio_track(), self.rows
        self._run(lambda: rough_files.Job(*args, self.cancel), self._loaded)

    def _focus(self, widget: tk.Misc) -> str:
        widget.focus_set()
        return "break"

    def _loaded(self, job: rough_files.Job) -> None:
        self.job = job
        self.track.configure(text=_("Audio track {n} only", n=job.track + 1) if job.info.tracks > 1 else job.source.name)
        self.box.configure(state="normal")
        offset = 0
        after_pause = False
        previous = -1
        lines: list[list[tuple[str, str]]] = []
        for item in job.script.items:
            if not lines or item.row >= 0 and item.row != previous:
                lines.append([])
            space = " "
            if lines[-1] and item.row >= 0 and not after_pause:
                space = item.before
            lines[-1].append((space if lines[-1] else "", item.text))
            after_pause = item.row < 0
            if item.row >= 0:
                previous = item.row
        for line in lines:
            text = "".join(space + word for space, word in line)
            rtl = begins_rtl(text)
            shown = text if rtl_shaping.applies() else reading_order(text, rtl)
            self.box.add_text(shown, text, rtl=rtl)
            self.box.add_text("\n", "\n")
            # Windows inserts direction marks. Linux selections are logical offsets.
            mapping = []
            for i, ch in enumerate(shown):
                if ch in "\u202a\u202b\u202c\u200f" and text[len(mapping):len(mapping)+1] != ch:
                    continue
                mapping.append(offset + i)
            pos = 0
            for space, word in line:
                pos += len(space)
                start = mapping[pos] if word else offset
                pos += len(word)
                self.spans.append((start, mapping[pos-1]+1 if word else start))
            offset += len(shown) + 1
        self.box.configure(state="disabled")
        self._refresh()

    def _ids(self) -> set[int]:
        if self.box.shaped:
            left, right = self.box.shaped.selected()
        elif selection := self.box.selected():
            left, right = (len(self.box.get("1.0", at)) for at in selection)
        else:
            return set()
        return {i for i, (a, b) in enumerate(self.spans) if a < right and left < b and left < right}

    def _refresh(self) -> None:
        if not self.job:
            return
        job = self.job
        ids = job.omitted
        for i in ids ^ self.strikes:
            name = f"omit{i}"
            if i in ids and not self.box.tag_ranges(name):
                a, b = self.spans[i]
                if self.box.shaped:
                    self.box.shaped.highlight(name, a, b)
                else:
                    self.box.tag_add(name, f"1.0+{a}c", f"1.0+{b}c")
            self.box.tag_configure(name, overstrike=i in ids)
        self.strikes = ids
        seconds = sum(b-a for a,b in job.script.cuts(ids))
        self.count.configure(text=f"−{seconds:.2f} s")
        warning = _("Other voices overlap. Play to check.") if job.script.overlap(ids) else ""
        if not warning and any(w.row >= 0 and w.word < 0 for w in job.script.items):
            warning = _("Without word times, whole lines are cut.")
        self.status.configure(text=warning or _("Select text to leave out."))
        self.undo_button.state(["!disabled" if self.undo else "disabled"])
        self.save.state(["!disabled" if ids else "disabled"])

    def _leave(self, event: Any = None) -> str:
        self._change(self._ids(), False)
        return "break"

    def _fillers(self) -> None:
        if not self.words.get().strip():
            self.words.focus_set()
            self.status.configure(text=_("Type the filler words, separated by commas."))
        elif self.job:
            self._change(self.job.script.fillers(self.words.get(), self.language), False)

    def _pauses(self) -> None:
        try:
            length = float(self.length.get().replace(",", "."))
            if self.job and .25 <= length <= 3600:
                self._change(self.job.script.pauses(length), False)
                return
        except ValueError:
            pass
        self.length.focus_set()
        self.status.configure(text="0.25 – 3600 s")

    def _undo(self) -> str:
        if self.undo and not self.busy:
            self._change(self.undo[-1], False, undo=True)
        return "break"

    def _change(self, picked: set[int], restore: bool, undo: bool = False) -> None:
        job = self.job
        if self.busy or not job:
            return
        picked = {i for i in picked if job.script.items[i].row not in job.script.repaired}
        old = job.omitted
        ids = old ^ picked if undo else old - picked if restore else old | picked
        if old == ids:
            self.status.configure(text=_("No matches"))
            return
        self._stop()
        changed = ids ^ old
        self.position = min(job.script.items[i].start for i in changed)

        def done(result: Any) -> None:
            if undo:
                self.undo.pop()
            else:
                self.undo.append(changed)
            self._refresh()
            start = self.spans[min(changed)][0]
            self.box.see(self.box.shaped.index(start) if self.box.shaped else f"1.0+{start}c")
            self.box.focus_set()

        self._run(lambda: job.save(ids), done, str(job.side), saving=True)

    def _run(self, work: Callable, done: Callable, path: str = "", saving: bool = False) -> None:
        self.cancel.clear()
        self.busy = True
        self.copying = bool(path) and not saving
        self.fraction = 0
        self.bar.start()
        for widget in self.controls:
            widget.state(["disabled"])
        if not saving:
            self.stop.state(["!disabled"])
        result: list[Any] = []

        def run() -> None:
            try:
                result.append(work())
            except Exception as exc:
                result.append(exc)

        def report() -> None:
            if self.closed or not self.busy or result:
                return
            if self.fraction:
                self.bar.stop()
                self.bar.configure(value=self.fraction * 100)
            self.after(200, report)

        def finish() -> None:
            self.busy = self.copying = False
            value = result[0]
            if isinstance(value, tuple) and not path and (self.closed or self.cancel.is_set()):
                threading.Thread(target=value[2], daemon=True).start()
                value = InterruptedError()
            if self.closed:
                # Save a copy went on after the window closed.
                if path and not saving and not isinstance(value, InterruptedError):
                    failed = isinstance(value, Exception)
                    notify(self.viewer.master, _("Could not make the cut. Check the recording and transcript.")
                           if failed else _("Saved {name}", name=str(value[0])), "warning" if failed else "info")
                return
            self.bar.stop()
            self.bar.configure(value=0)
            self.stop.state(["disabled"])
            for widget in self.controls:
                widget.state(["!disabled"])
            self._refresh()
            if isinstance(value, Exception):
                if not self.job:
                    self.destroy()
                if not isinstance(value, InterruptedError):
                    message = _("Could not make the cut. Check the recording and transcript.")
                    if isinstance(value, viewer_exports.ChangedWhileBuilding):
                        message = _("The selected file changed. Choose it again.")
                    elif isinstance(value, OSError) and value.errno == errno.ENOSPC:
                        message = _("Not enough free space.")
                    elif saving:
                        message = _("Could not save cuts. Check the transcript folder.")
                    notify(self.viewer, message, "warning")
                return
            done(value)

        report()
        self.viewer._run_file_job(run, "rough-cut", finish, path)

    def _make(self, preview: bool) -> str:
        job = self.job
        if not job or self.busy:
            return "break"
        if self.player:
            self._stop()
            if preview:
                return "break"
        if self.viewer.media_path != self.media or self.viewer.segments is not self.rows:
            self.status.configure(text=_("The selected file changed. Choose it again."))
            return "break"
        folder = "" if preview else filedialog.askdirectory(parent=self.viewer, title=_("Save a copy"),
                                                            initialdir=str(job.source.parent))
        if self.closed or not folder and not preview:
            return "break"

        selected = self._ids()
        position = min((job.script.items[i].start for i in selected), default=self.position)

        def done(result: rough_files.Result) -> None:
            path, clock, self.cleanup = result
            if not preview:
                self.status.configure(text=_("Saved {name}", name=str(path)))
                return
            self.player = viewer_sound.Playback()
            self.player.open(str(path), 0, max(0, int(clock(position)*1000)-2000))
            self.player.play()
            self.play.configure(text=_("Stop"))
            self._poll()

        def run() -> rough_files.Result:
            root = Path(windows_io_path(folder)) if folder else Path(tempfile.gettempdir())
            return job.make(root, preview, lambda f: setattr(self, "fraction", f))

        self._run(run, done, folder)
        return "break"

    def _poll(self) -> None:
        if self.player:
            self.player.poll()
            if self.player.state in ("Error", "Ended"):
                if self.player.state == "Error":
                    self.status.configure(text=_("Playback failed"))
                self._stop()
            else:
                self.after(150, self._poll)

    def _stop(self) -> None:
        if self.player and self.cleanup:
            player, remove = self.player, self.cleanup
            player.close()
            self.player = self.cleanup = None
            if not self.closed:
                self.play.configure(text=_("Play"))

            def cleanup() -> None:
                player.child.closed.wait(8)
                remove()

            threading.Thread(target=cleanup, daemon=True).start()

    def _cancel(self) -> None:
        self.cancel.set()
        self.stop.state(["disabled"])

    def _back(self, event: Any = None) -> str:
        if not self.busy:
            self.destroy()
        elif not self.stop.instate(["disabled"]):
            self._cancel()
        return "break"

    def _destroyed(self, event: Any) -> None:
        self.closed = True
        if not getattr(self, "copying", False):
            self.cancel.set()
        self._stop()
