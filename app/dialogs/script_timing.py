"""Modeless script review. Keep the viewer's playback controls available."""
from __future__ import annotations

import os
from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Callable

from app import rtl_layout
from app.dialogs import script_project as project, viewer_exports
from app.dpi import place_over, px
from app.i18n import _, ngettext
from app.theme import script_fonts, tokens
from app.widgets.notice import notify
from app.widgets.reading_text import ReadingText, begins_rtl
from core import script_timing as timing
from core.config import user_config_dir


def run(viewer: Any) -> None:
    if viewer._closing:
        return
    current = getattr(viewer, "_script_dialog", None)
    if current and current.winfo_exists():
        current.lift()
        return
    if viewer._dirty:
        notify(viewer, _("Unsaved transcript edits"), "warning")
        return
    if not viewer.media_path:
        notify(viewer, _("The original media file could not be found."), "warning")
        return
    script = filedialog.askopenfilename(parent=viewer, title=_("Time a script"),
                                       filetypes=[(_("Text files"), "*.txt")])
    if script and not viewer._closing:
        viewer._script_dialog = Review(viewer, script)


class Review(tk.Toplevel):
    def __init__(self, viewer: Any, script: str):
        super().__init__(viewer)
        self.viewer = viewer
        self.title(_("Time a script"))
        self.transient(viewer)
        self.stop = Event()
        self.locked = self.busy = False
        self.index = 0
        self.playing: int | None = None
        self.pending: list[int] = []
        self.batch: project.Project | None = None
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda e: self.close())
        self.bind("<Destroy>", lambda e: self.stop.set() if e.widget is self else None)
        body = ttk.Frame(self, padding=tokens.SPACE_MD)
        body.pack(fill="both", expand=True)
        header = self.header = ttk.Frame(body)
        header.pack(fill="x")
        self.count = ttk.Label(header, font="TkHeadingFont")
        self.count.pack(fill="x")
        self.source = ttk.Label(header, width=44)
        self.source.pack(fill="x")
        rtl_layout.keep_ltr(self.source)
        self.status = ttk.Label(header, wraplength=px(370))
        self.status.pack(fill="x")
        self.progress = ttk.Progressbar(body, mode="indeterminate")
        self.controls: list[ttk.Button] = []

        def action(row, label, call, style="TButton"):
            b = ttk.Button(row, text=label, command=call, style=style)
            b.pack(side="left", expand=True, fill="x")
            self.controls.append(b)
            return b

        foot = ttk.Frame(body)
        foot.pack(side="bottom", fill="x", pady=4)
        self.cancel = ttk.Button(foot, text=_("Cancel"), command=self.close)
        self.cancel.pack(side="right")
        self.save = action(foot, _("Save SRT"), self.export, "Accent.TButton")
        self.skip = action(foot, _("Leave out"), self.omit)
        ttk.Label(body, text=_("Edits autosave. Time each line or leave it out of the SRT."),
                  wraplength=px(365)).pack(side="bottom", fill="x", pady=4)
        timing_row = ttk.Frame(body)
        timing_row.pack(side="bottom", fill="x")
        action(timing_row, _("Set start"), lambda: self.mark(0))
        action(timing_row, _("Set end"), lambda: self.mark(1))
        self.play = action(timing_row, _("▶ Play"), self.listen)
        self.accept = action(timing_row, _("Use timing"), self.confirm)
        nav = ttk.Frame(body)
        nav.pack(fill="x", pady=4)
        self.prev = action(nav, _("Previous"), lambda: self.show(self.index-1))
        self.next = action(nav, _("Next"), lambda: self.show(self.index+1))
        self.flag = action(nav, _("Next flagged line"), self.flagged)
        self.clock = ttk.Label(body, anchor="center")
        rtl_layout.keep_ltr(self.clock)
        self.clock.pack(fill="x")
        scroll = ttk.Scrollbar(body)
        scroll.pack(side="right", fill="y")
        self.box = ReadingText(body, width=46, height=6, wrap="word", takefocus=False,
                               exportselection=False, copy=lambda value: None)
        self.box.configure(padx=8, pady=8)
        if tokens.current_theme() == "dark":
            self.box.configure(background=tokens.DARK_PANELS[1], foreground=tokens.LIGHT_PANEL)
        script_fonts.use_text_font(self.box)
        self.box.on_scroll = scroll.set
        scroll.configure(command=self.box.yview)
        self.box.pack(fill="both", expand=True)
        self.box.configure(state="disabled")
        rtl_layout.mirror_window(self)
        place_over(self, viewer)
        self.cancel.focus_set()
        self.media, self.rows = viewer.media_path, viewer.segments
        self.track = viewer._chosen_audio_track()
        self.source.configure(text=f"{os.path.basename(script)[:30]} · {os.path.basename(self.media)[:30]}"
                              + (f"  #{self.track+1}" if self.track is not None else ""))
        self.stamp = viewer._disk_stamp
        self.path = viewer.json_path
        source = viewer._export_source
        self.history = getattr(viewer.master, "history", None)
        config = viewer._app_config()
        model = config.get("model_path") or config.get("hub_folder") or ""
        self.work(lambda: project.prepare(user_config_dir(), script, self.media, self.path,
                                          self.track, self.rows, self.stamp, source, self.history,
                                          model, self.stop), self.ready)

    def close(self) -> None:
        if not self.locked:
            self.stop.set()
            self.destroy()

    def current(self) -> bool:
        v = self.viewer
        return (not v._closing and not v._dirty and self.media == v.media_path and self.path == v.json_path
                and self.rows is v.segments and self.stamp == v._disk_stamp
                and self.track == v._chosen_audio_track())

    def work(self, job: Callable, done: Callable, *, writing: bool = False) -> None:
        if self.busy or not self.current():
            self.status.configure(text=_("The selected file changed. Choose it again."))
            return
        self.busy, self.locked = True, writing
        for button in self.controls:
            button.state(["disabled"])
        self.cancel.state(["disabled" if writing else "!disabled"])
        self.progress.pack(fill="x", pady=4, after=self.header)
        self.progress.start()
        results: SimpleQueue = SimpleQueue()

        def worker() -> None:
            try:
                results.put(job())
            except Exception as exc:
                results.put(type(exc))

        def poll() -> None:
            try:
                result = results.get_nowait()
            except Empty:
                self.after(60, poll)
                return
            self.progress.stop()
            self.progress.pack_forget()
            self.locked = self.busy = False
            self.cancel.state(["!disabled"])
            if not self.current() or result in (project.Changed, viewer_exports.ChangedWhileBuilding):
                self.status.configure(text=_("The selected file changed. Choose it again."))
            elif isinstance(result, type):
                if self.batch:
                    self.show(self.index)
                if result is FileExistsError:
                    message = _("That file already exists. Choose another name.")
                elif result is project.NoMatch:
                    message = _("No clear match")
                elif self.batch:
                    message = _("Could not save the file")
                else:
                    message = _("Could not read the recording or the text file.")
                self.status.configure(text=message)
            else:
                done(result)

        Thread(target=worker, daemon=not writing, name="script-timing").start()
        self.after(60, poll)

    def ready(self, batch: project.Project) -> None:
        self.batch = batch
        self.cancel.configure(text=_("Close"))
        self.refresh()
        self.show(self.pending[0] if self.pending else 0)
        if batch.changed:
            notify(self, _("File changed"), "warning")
        if batch.receipt:
            if batch.saved:
                notify(self, _("Saved {name}", name=os.path.basename(batch.receipt)), "info")
            else:
                notify(self, _("Check {path} before saving again.", path=batch.receipt), "warning")

    def refresh(self) -> None:
        assert self.batch
        self.pending = timing.unresolved(self.batch.marks, self.batch.duration)

    def flagged(self) -> None:
        self.show(next((n for n in self.pending if n > self.index), self.pending[0]))

    def suggestion(self) -> tuple[int, int] | None:
        assert self.batch
        return self.batch.suggested(self.index)

    def blocked(self) -> bool:
        """True while a line has no usable time at all, not even a suggested one."""
        assert self.batch
        return any(self.batch.suggested(i) is None for i in self.pending)

    def show(self, i: int) -> None:
        batch = self.batch
        if not batch or not 0 <= i < len(batch.lines):
            return
        from app.dialogs.transcript_viewer import _fmt_hms_ms
        self.index = i
        mark = batch.marks[i]
        proposal = self.suggestion()
        if self.playing != i:
            self.playing = None
            self.play.configure(text=_("▶ Play"))
        for button in self.controls:
            button.state(["!disabled"])
        for button, disable in ((self.accept, not proposal), (self.prev, i == 0), (self.next, i+1 == len(batch.lines)),
                                (self.flag, not self.pending or self.pending == [i]),
                                (self.play, not self.viewer.vlc_player),
                                (self.save, self.blocked() or not any(batch.marks) or batch.saved)):
            if disable:
                button.state(["disabled"])
        total = len(batch.lines)
        self.count.configure(text=_("{placed} of {total} lines placed",
                                    placed=total-len(self.pending)-batch.marks.count(None), total=total))
        hint = ""
        if proposal:
            hint = (_("Suggested timing. Play to check, then choose Use timing.") if self.viewer.vlc_player
                    else _("Suggested timing"))
        elif i in self.pending:
            hint = _("No clear match") if mark == (None, None) else _("Check start and end.")
        if i in self.pending:
            hint += " " + (_("Set start and end at the playhead.") if self.viewer.vlc_player
                           else _("Enter start and end times."))
        self.status.configure(text=hint)
        self.skip.configure(text=_("Undo") if mark is None else _("Leave out"))
        times = _("Left out") if mark is None else " – ".join(
            _fmt_hms_ms(t/1000) if t is not None else "…" for t in (proposal or mark))
        self.clock.configure(text=f"{i+1} / {len(batch.lines)}       {times}")
        text = batch.lines[i]
        self.box.configure(state="normal")
        self.box.clear_text()
        self.box.add_text(text, text, rtl=begins_rtl(text))
        self.box.configure(state="disabled")
        self.box.yview_moveto(0)

    def listen(self) -> None:
        if not self.current() or not self.batch:
            return
        from app.dialogs import viewer_sync
        from app.dialogs.media_audio import playback_requested
        if self.playing == self.index and playback_requested(self.viewer):
            self.viewer._toggle_play()
            self.playing = None
            self.play.configure(text=_("▶ Play"))
            return
        mark = self.suggestion() or self.batch.marks[self.index]
        start = mark[0] if mark else None
        if start is None:
            start = next((m[1] for m in reversed(self.batch.marks[:self.index]) if m and m[1]), 0)
        viewer_sync.listen(self.viewer, (start or 0)/1000, self.current)
        if playback_requested(self.viewer):
            self.playing = self.index
            self.play.configure(text=_("⏸ Pause"))

    def change(self, mark: timing.Mark, *, advance: bool = False) -> None:
        batch, i = self.batch, self.index
        assert batch

        def updated(_: Any) -> None:
            self.refresh()
            if advance and self.pending and i not in self.pending:
                self.flagged()
            else:
                self.show(i)

        self.work(lambda: batch.edit(i, mark), updated, writing=True)

    def confirm(self) -> None:
        assert self.batch
        proposal = self.suggestion()
        if proposal and proposal[0] < proposal[1]:
            self.change(proposal, advance=True)
        else:
            self.status.configure(text=_("Invalid time range"))

    def omit(self) -> None:
        assert self.batch
        self.change(None if self.batch.marks[self.index] is not None else self.batch.restore(self.index))

    def mark(self, edge: int) -> None:
        assert self.batch
        pair = list(self.batch.marks[self.index] or (None, None))
        if self.viewer.vlc_player:
            value = self.viewer._playhead_ms()
        else:
            from app.dialogs.transcript_viewer import _parse_hms_ms
            text = simpledialog.askstring(_("Time a script"), _("Time"), parent=self)
            if text is None:
                return
            seconds = _parse_hms_ms(text)
            value = -1 if seconds is None else round(seconds*1000)
        if not 0 <= value <= self.batch.duration:
            self.status.configure(text=_("Invalid time range"))
            return
        pair[edge] = value
        self.change((pair[0], pair[1]))

    def export(self) -> None:
        batch = self.batch

        def adopted(_: Any) -> None:
            self.refresh()
            self.show(self.pending[0] if self.pending else self.index)
            if not self.pending:
                self.export()

        if not batch or not self.current() or self.blocked():
            return
        if self.pending:
            n = len(self.pending)
            if messagebox.askyesno(_("Time a script"), ngettext(
                    "{n} suggested time is not checked. Use it as it is?",
                    "{n} suggested times are not checked. Use them as they are?", n), parent=self, default="no"):
                self.work(batch.adopt, adopted, writing=True)
            return
        path = filedialog.asksaveasfilename(
            parent=self, title=_("Time a script"), initialdir=os.path.dirname(self.path),
            initialfile=os.path.splitext(os.path.basename(self.path))[0]+".script.srt",
            defaultextension=".srt", filetypes=[(_("SubRip — .srt"), "*.srt")], confirmoverwrite=False)
        if not path or not self.winfo_exists():
            return
        if not path.lower().endswith(".srt"):
            path += ".srt"

        def saved(result: Any) -> None:
            self.destroy()
            notify(self.viewer, _("Saved {name}", name=os.path.basename(path)), "info")

        self.work(lambda: batch.publish(path), saved, writing=True)
