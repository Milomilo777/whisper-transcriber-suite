"""Review individual returning speakers beside the viewer's manual rename."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from queue import Empty, SimpleQueue
from threading import Event, Thread
import time
import tkinter as tk
from tkinter import filedialog, ttk
from typing import Any

from app import rtl_layout
from app.dialogs import viewer_exports, viewer_reread
from app.dialogs.ask_text import ask_text
from app.dialogs.media_audio import pause_other_viewers, pause_transcript_audio, playback_requested
from app.dpi import place_over, px
from app.i18n import _
from app.widgets.grab import take_grab_over
from app.widgets.notice import notify
from core import diarization, media_audio, returning_speakers as voices, speech_collect
from core.sound_player import SoundPlayer


_analyses: dict[Event, Event] = {}


def stop_for_exit(timeout: float) -> None:
    pending = _analyses.copy()
    deadline = time.monotonic() + min(3, timeout)
    for stop in pending:
        stop.set()
    for finished in pending.values():
        finished.wait(max(0, deadline-time.monotonic()))


@dataclass(frozen=True)
class Source:
    audio: str
    path: str
    stamp: viewer_exports.FileStamp
    history: Any

    def check(self) -> tuple:
        recording = viewer_reread._recording(self.audio)
        run = self.history and self.history.original_recording(self.audio, self.path)
        if not run or not recording or not self.stamp or viewer_exports.file_stamp(self.path) != self.stamp:
            raise ValueError
        return recording, run


def publish(source: Source, identity: tuple, cues: list[dict], accepted: dict[int, str], target: str) -> None:
    from app.dialogs.transcript_viewer import _with_speaker

    if not target.lower().endswith(".json") or not accepted or source.check() != identity:
        raise ValueError
    with open(source.path, encoding="utf-8-sig") as f:
        rows = json.load(f)
    slots = [i for i, c in enumerate(rows) if isinstance(c, dict)]
    if ([rows[i] for i in slots] != cues or voices.select(cues, accepted) != list(accepted)):
        raise ValueError
    for i, name in accepted.items():
        changed = _with_speaker(cues[i], cues[i]["speaker"].strip(), name)
        if not changed:
            raise ValueError
        rows[slots[i]] = changed
    data = json.dumps(rows, ensure_ascii=False, allow_nan=False, indent=2).encode()
    if source.check() != identity:
        raise ValueError
    stamp = viewer_exports.write_atomically(target, data, create_only=True, source=(source.path, source.stamp))
    if viewer_exports.file_stamp(target) != stamp:
        raise OSError


def prepare(source: Source, cues: list[dict], lines: list[int], cancel: Event) -> tuple:
    if not diarization.is_available():
        raise FileNotFoundError
    indices = voices.select(cues, lines)
    if not indices:
        raise IndexError
    identity = source.check()

    def check() -> None:
        if cancel.is_set():
            raise InterruptedError

    check()
    if (len(media_audio.probe_audio_tracks(source.audio)) != 1 or media_audio.audio_delay(source.audio) != 0
            or any(speech_collect._read_packet_clock(source.audio, check, strict=True))):
        raise ValueError
    pairs = voices.analyse(source.audio, [cues[i] for i in indices], cancel)
    if source.check() != identity:
        raise ValueError
    return indices, identity, pairs


class Review(tk.Toplevel):
    def __init__(self, viewer: Any, lines: list[int]):
        super().__init__(viewer)
        self.viewer = viewer
        self.cues = viewer.segments
        self.source = Source(viewer.media_path, viewer.json_path, viewer._disk_stamp,
                             getattr(viewer.master, "history", None))
        self.stop = Event()
        self.timer: str | None = None
        self.listen_timer: str | None = None
        self.player: SoundPlayer | None = None
        self.writing = False
        self.busy = False
        self.identity: tuple = ()
        self.indices: list[int] = []
        self.pairs: list[voices.Pair | None] = []
        self.catalog: voices.Catalog = {}
        self.accepted: dict[int, str] = {}
        self.pos = 0
        self.title(_("Suggest names"))
        self.transient(viewer)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda e: self.cancel())
        body = ttk.Frame(self, padding=10)
        body.pack(fill="both", expand=True)
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text=_("Project")).grid(row=0, column=0, sticky="w")
        self.project = tk.StringVar(self)
        self.projects = ttk.Combobox(body, textvariable=self.project, exportselection=False)
        self.projects.grid(row=0, column=1, columnspan=2, sticky="ew", pady=4)
        self.saved = ttk.Combobox(body, state="readonly", exportselection=False)
        self.saved.grid(row=1, column=0, columnspan=2, sticky="ew")
        self.saved.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        self.forget = ttk.Button(body, text=_("Forget voice"), command=self.remove)
        self.forget.grid(row=1, column=2)
        self.status = ttk.Label(body, wraplength=px(410))
        self.status.grid(row=2, column=0, columnspan=3, sticky="w", pady=5)
        self.bar = ttk.Progressbar(body, mode="indeterminate")
        self.bar.grid(row=3, column=0, columnspan=3, sticky="ew")
        self.prev = ttk.Button(body, text=_("Previous"), command=lambda: self.move(-1))
        self.prev.grid(row=4, column=0)
        self.time = ttk.Label(body)
        rtl_layout.keep_ltr(self.time)
        self.time.grid(row=4, column=1, padx=6)
        self.next = ttk.Button(body, text=_("Next"), command=lambda: self.move(1))
        self.next.grid(row=4, column=2)
        self.line = ttk.Label(body, wraplength=px(410))
        self.line.grid(row=5, column=0, columnspan=3, pady=6)
        self.play = ttk.Button(body, text=_("Play again"), command=self.listen)
        self.play.grid(row=6, column=0)
        self.confirmed = tk.BooleanVar(self)
        self.use = ttk.Checkbutton(body, variable=self.confirmed, command=self.toggle)
        self.use.grid(row=6, column=1, sticky="w", padx=8)
        self.name_label = ttk.Label(body, wraplength=px(200))
        self.name_label.grid(row=6, column=1, columnspan=2, padx=32)
        self.name_label.bind("<Button-1>", lambda e: self.use.invoke())
        ttk.Label(body, text=_("One speaker only. Voices stay on this computer."),
                  wraplength=px(410)).grid(row=7, column=0, columnspan=3, pady=6)
        self.remember = ttk.Button(body, text=_("Remember voice"), command=self.enrol)
        self.remember.grid(row=8, column=0, columnspan=3)
        self.close = ttk.Button(body, text=_("Cancel"), command=self.cancel)
        self.close.grid(row=9, column=0, pady=6)
        self.save = ttk.Button(body, text=_("Save copy"), command=self.export, style="Accent.TButton")
        self.save.grid(row=9, column=2)
        self.project.trace_add("write", self.switch)
        rtl_layout.mirror_window(self)
        place_over(self, viewer)
        take_grab_over(viewer, self)
        self.projects.focus_set()
        self.run(voices.catalog, lambda book: self.load(book, lines))

    def load(self, book: voices.Catalog, lines: list[int]) -> None:
        self.update_book(book)
        if not self.current():
            self.status.configure(text=_("Use the original full recording and its saved transcript."))
            return
        source, cues, stop = self.source, self.cues, self.stop
        self.run(lambda: prepare(source, cues, lines, stop), self.ready)

    def current(self) -> bool:
        v = self.viewer
        return (not v._closing and not v._dirty and v.segments is self.cues is v._saved_segments
                and v.media_path and v.media_path == self.source.audio and v.json_path == self.source.path
                and v._disk_stamp == self.source.stamp and not v.__dict__.get("_cue_drafts"))

    def ready(self, result: tuple) -> None:
        if self.current():
            self.indices, self.identity, self.pairs = result
            self.refresh()

    def run(self, job: Callable[[], Any], done: Callable[[Any], None], *, write: bool = False, target: str = "") -> None:
        replies: SimpleQueue[Any] = SimpleQueue()
        self.writing, self.busy = write, True
        self.stop_audio()
        self.status.configure(text="")
        self.bar.start()
        self.refresh()

        stop = self.stop
        finished = Event()

        def worker() -> None:
            try:
                replies.put(job())
            except Exception as error:
                replies.put(type(error))
            finally:
                finished.set()
                _analyses.pop(stop, None)

        def poll() -> None:
            self.timer = None
            try:
                answer = replies.get_nowait()
            except Empty:
                self.timer = self.after(50, poll)
                return
            self.busy = self.writing = False
            self.bar.stop()
            self.refresh()
            if isinstance(answer, type):
                if write:
                    msg = _("Could not save the file")
                elif answer is FileNotFoundError:
                    msg = _("Install the speaker models first.")
                elif answer is IndexError:
                    msg = _("Select 4–8-second lines.")
                else:
                    msg = _("Use the original full recording and its saved transcript.")
                self.status.configure(text=msg)
            else:
                done(answer)

        if target:
            self.viewer._run_file_job(worker, "speaker-copy", lambda: None, target)
        else:
            if not write:
                _analyses[stop] = finished
            try:
                Thread(target=worker, daemon=True, name="speaker-review").start()
            except (RuntimeError, OSError):
                _analyses.pop(stop, None)
                replies.put(RuntimeError)
        poll()

    def update_book(self, book: voices.Catalog) -> None:
        self.catalog = book
        self.projects.configure(values=sorted(book))
        self.switch()

    def switch(self, *args: Any) -> None:
        self.saved.set("")
        self.saved.configure(values=[row.name for row in self.catalog.get(self.project.get(), [])])
        self.accepted.clear()
        self.refresh()

    def refresh(self) -> None:
        def enable(button: ttk.Button | ttk.Checkbutton, value: bool) -> None:
            button.configure(state="normal" if value and not self.busy else "disabled")

        project = self.project.get()
        book = self.catalog.get(project, [])
        self.projects.configure(state="disabled" if self.writing or self.accepted else "normal")
        self.close.configure(state="disabled" if self.writing else "normal")
        enable(self.forget, not self.accepted and self.saved.current() >= 0)
        enable(self.prev, self.pos > 0)
        enable(self.next, self.pos+1 < len(self.indices))
        enable(self.save, bool(self.accepted))
        enable(self.play, bool(self.indices))
        self.suggestion = ""
        self.vector: voices.Vector | None = None
        if self.indices:
            i = self.indices[self.pos]
            row = self.cues[i]
            self.time.configure(text=f'{self.pos+1}/{len(self.indices)}   {row["start"]:.2f} – {row["end"]:.2f}')
            self.line.configure(text=" ".join(str(row.get("text", ""))[:300].split())[:100])
            pair = self.pairs[self.pos]
            self.vector = voices.reference(pair) if pair else None
            key = voices.match(pair, {r.id: r.vector for r in book}) if pair else None
            self.suggestion = next((r.name for r in book if r.id == key), "")
            self.confirmed.set(i in self.accepted)
        self.name_label.configure(text=self.suggestion or _("Unknown"))
        enable(self.use, bool(self.suggestion))
        enable(self.remember, not self.accepted and self.vector is not None and voices.valid(project))

    def toggle(self) -> None:
        i = self.indices[self.pos]
        if self.confirmed.get() and self.suggestion:
            self.accepted[i] = self.suggestion
        else:
            self.accepted.pop(i, None)
        self.refresh()

    def move(self, delta: int) -> None:
        self.stop_audio()
        self.pos += delta
        self.refresh()

    def enrol(self) -> None:
        vector, project = self.vector, self.project.get()
        name = ask_text(self, _("Remember voice"), _("New speaker name"))
        if not name or vector is None or not self.current():
            return
        source, identity, book = self.source, self.identity, self.catalog.copy()

        def write() -> voices.Catalog:
            if source.check() != identity:
                raise ValueError
            row = voices.remember(project, name.strip(), vector)
            book[project] = sorted([*book.get(project, []), row], key=lambda v: v.name)
            return book

        self.run(write, self.update_book, write=True)

    def remove(self) -> None:
        project = self.project.get()
        book = self.catalog.copy()
        row = book[project][self.saved.current()]
        book[project] = [r for r in book[project] if r.id != row.id]
        if not book[project]:
            del book[project]

        def write() -> voices.Catalog:
            voices.forget(project, row.id)
            return book

        self.run(write, self.update_book, write=True)

    def export(self) -> None:
        target = filedialog.asksaveasfilename(parent=self, title=_("Save copy"), defaultextension=".json",
                                               filetypes=[("JSON", "*.json")], confirmoverwrite=False)
        if not target or not self.current():
            return
        source, identity, cues, accepted = self.source, self.identity, self.cues, self.accepted.copy()
        project, book = self.project.get(), self.catalog

        def write() -> None:
            if voices.catalog().get(project) != book.get(project):
                raise ValueError
            publish(source, identity, cues, accepted, target)

        def saved(_result: Any) -> None:
            self.destroy()
            notify(self.viewer, _("Saved {name}", name="JSON"), "success")

        self.run(write, saved, write=True, target=target)

    def listen(self) -> None:
        self.stop_audio()
        if not self.current():
            return
        row = self.cues[self.indices[self.pos]]
        source, identity = self.source, self.identity

        def start(valid: bool) -> None:
            if not valid or not self.current():
                return
            pause_other_viewers(self.viewer)
            if self.viewer.vlc_player and playback_requested(self.viewer):
                pause_transcript_audio(self.viewer)
            self.player = SoundPlayer()
            self.player.open(source.audio, 0, round(row["start"]*1000))
            self.player.play()
            self.poll_audio()

        self.run(lambda: source.check() == identity, start)

    def poll_audio(self) -> None:
        self.listen_timer = None
        if self.player:
            if self.player.state == "Error":
                self.status.configure(text=_("Could not play this recording."))
            elif self.player.is_playing() and self.player.get_time() < self.cues[self.indices[self.pos]]["end"]*1000:
                self.listen_timer = self.after(30, self.poll_audio)
                return
            self.stop_audio()

    def stop_audio(self) -> None:
        if self.listen_timer:
            self.after_cancel(self.listen_timer)
            self.listen_timer = None
        if self.player:
            self.player.close()
            self.player = None

    def cancel(self) -> None:
        if not self.writing:
            self.destroy()

    def destroy(self) -> None:
        self.stop.set()
        if self.timer:
            self.after_cancel(self.timer)
        self.stop_audio()
        super().destroy()
