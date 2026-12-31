"""Review returning speakers beside the viewer's manual rename."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from queue import Empty, SimpleQueue
from threading import Event, Thread
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

from app import rtl_layout, rtl_shaping
from app.dialogs import viewer_exports, viewer_reread
from app.dialogs.ask_text import ask_text
from app.dialogs.media_audio import pause_other_viewers, pause_transcript_audio, playback_requested
from app.dpi import place_over, px
from app.i18n import _
from app.widgets.grab import take_grab_over
from app.widgets.tabs import fit_or_scroll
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


def verify(source: Source, identity: tuple, saved: list[dict], cues: list[dict]) -> None:
    if source.check() != identity:
        raise ValueError
    with open(source.path, encoding="utf-8-sig") as f:
        rows = json.load(f)
    if [row for row in rows if isinstance(row, dict)] != saved or len(saved) != len(cues):
        raise ValueError
    # Allow unsaved speaker corrections, never transfer samples to edited times.
    if any((a.get("start"), a.get("end")) != (b.get("start"), b.get("end"))
           for a, b in zip(saved, cues)):
        raise ValueError


def prepare(source: Source, saved: list[dict], cues: list[dict], cancel: Event) -> tuple:
    if not diarization.is_available():
        raise FileNotFoundError
    labels, spans = voices.plan(cues)
    if not labels:
        raise IndexError
    identity = source.check()
    verify(source, identity, saved, cues)

    def check() -> None:
        if cancel.is_set():
            raise InterruptedError

    check()
    if (len(media_audio.probe_audio_tracks(source.audio)) != 1 or media_audio.audio_delay(source.audio) != 0
            or any(speech_collect._read_packet_clock(source.audio, check, strict=True))):
        raise ValueError
    pairs = voices.analyse(source.audio, spans, cancel) if spans else []
    if source.check() != identity:
        raise ValueError
    return labels, spans, identity, pairs


def row_status(remembered: bool, mixed: bool) -> str:
    if mixed:
        return _("Possible mix. Rename manually.")
    return _("Remembered") if remembered else _("Unknown")


def generic(name: str) -> bool:
    return name.lower().startswith("speaker ") and name[8:].isdigit()


class Review(tk.Toplevel):
    def __init__(self, viewer: Any):
        super().__init__(viewer)
        self.viewer = viewer
        self.cues = viewer.segments
        self.original = viewer._saved_segments
        self.source = Source(viewer.media_path, viewer.json_path, viewer._disk_stamp,
                             getattr(viewer.master, "history", None))
        self.stop = Event()
        self.timer: str | None = None
        self.listen_timer: str | None = None
        self.player: SoundPlayer | None = None
        self.writing = False
        self.busy = False
        self.identity: tuple = ()
        self.labels: dict[str, voices.Label] = {}
        self.spans: list[dict] = []
        self.pairs: list[voices.Pair | None] = []
        self.catalog: voices.Catalog = {}
        self.results: dict[str, voices.Decision] = {}
        self.ticks: dict[str, tk.BooleanVar] = {}
        self.actions: list[ttk.Button | ttk.Checkbutton] = []
        self.positions: dict[str, int] = {}
        self.project = "Default"
        self.title(_("Suggest names"))
        self.transient(viewer)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda e: self.cancel())
        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        top = ttk.Frame(body)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)
        top.columnconfigure(2, weight=1)
        ttk.Label(top, text=_("Group")).grid(row=0,column=0,padx=5)
        self.projects = ttk.Combobox(top, width=12, state="readonly", exportselection=False)
        self.projects.grid(row=0, column=1, sticky="ew", padx=5)
        self.projects.bind("<<ComboboxSelected>>", self.switch)
        self.saved = ttk.Combobox(top, width=12, state="readonly", exportselection=False)
        self.saved.grid(row=0, column=2, sticky="ew", padx=5)
        self.saved.bind("<<ComboboxSelected>>", lambda e: self.refresh())
        self.forget = ttk.Button(top, text=_("Forget voice"), command=self.remove)
        self.forget.grid(row=0, column=3)
        self.bar = ttk.Progressbar(body, mode="indeterminate")
        self.bar.grid(row=1, column=0, sticky="ew", pady=8)
        self.hint = ttk.Label(body, wraplength=px(540))
        self.hint.grid(row=1, column=0, sticky="w", pady=8)
        area = ttk.Frame(body)
        area.grid(row=2, column=0, sticky="nsew")
        self.rows = fit_or_scroll(area)
        self.rows.columnconfigure(0, weight=1)
        self.status = ttk.Label(body, wraplength=px(520))
        self.status.grid(row=3, column=0, sticky="w")
        self.consent = ttk.Label(body, wraplength=px(520))
        self.consent.grid(row=4, column=0, sticky="w", pady=6)
        buttons = ttk.Frame(body)
        buttons.grid(row=5, column=0, sticky="ew")
        self.close = ttk.Button(buttons, text=_("Cancel"), command=self.cancel)
        self.close.pack(side="left")
        self.save = ttk.Button(buttons, text=_("Apply names"), command=self.apply, style="Accent.TButton")
        self.save.pack(side="right")
        rtl_layout.mirror_window(self)
        width = min(px(680), self.winfo_screenwidth()-40)
        height = min(px(440), self.winfo_screenheight()-80)
        self.geometry(f"{width}x{height}")
        place_over(self, viewer, width, height)
        take_grab_over(viewer, self)
        self.run(voices.catalog, self.load)

    def load(self, book: voices.Catalog) -> None:
        self.update_book(book)
        if not self.current():
            self.status.configure(text=_("Use the original full recording and its saved transcript."))
            return
        source, saved, cues, stop = self.source, self.original, self.cues, self.stop
        self.run(lambda: prepare(source, saved, cues, stop), self.ready)

    def current(self) -> bool:
        v = self.viewer
        return (not v._closing and v.segments is self.cues and v._saved_segments is self.original
                and v.media_path and v.media_path == self.source.audio and v.json_path == self.source.path
                and v._disk_stamp == self.source.stamp and not v.__dict__.get("_cue_drafts"))

    def ready(self, result: tuple) -> None:
        if self.current():
            self.labels, self.spans, self.identity, self.pairs = result
            self.score()

    def run(self, job: Callable[[], Any], done: Callable[[Any], None], *, write: bool = False) -> None:
        replies: SimpleQueue[Any] = SimpleQueue()
        self.writing, self.busy = write, True
        self.stop_audio()
        self.status.configure(text="")
        self.hint.grid_remove()
        self.bar.grid()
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
            self.bar.grid_remove()
            self.hint.grid()
            self.refresh()
            if isinstance(answer, type):
                if write:
                    msg = _("Could not save the file")
                elif answer is FileNotFoundError:
                    msg = _("Install the speaker models first.")
                elif answer is OverflowError:
                    msg = _("Too much speech. Rename speakers manually.")
                elif answer is IndexError:
                    msg = _("No speakers found.")
                else:
                    msg = _("Use the original full recording and its saved transcript.")
                self.status.configure(text=msg)
            else:
                done(answer)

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
        self.groups = ["Default", *sorted((set(book) | {self.project}) - {"Default"})]
        self.projects.configure(values=[_("Default"), *map(rtl_shaping.screen, self.groups[1:]), _("New group…")])
        self.projects.current(self.groups.index(self.project))
        names = [rtl_shaping.screen(r.name) for r in book.get(self.project, [])]
        self.saved.configure(values=[_("Saved voices") if names else _("No saved voices"), *names])
        self.saved.current(0)
        self.score()

    def switch(self, event: tk.Event) -> None:
        index = self.projects.current()
        if index == len(self.groups):
            name = (ask_text(self, _("New group…"), _("Group")) or "").strip()
            if voices.valid(name):
                self.project = name
        elif index >= 0:
            self.project = self.groups[index]
        self.update_book(self.catalog)

    def score(self) -> None:
        if not self.labels:
            self.refresh()
            return
        self.draw({})
        bank = {r.id: r.vector for r in self.catalog.get(self.project, [])}
        labels, pairs = self.labels, self.pairs
        self.run(lambda: {k: voices.suggest(v, pairs, bank) for k, v in labels.items()}, self.draw)

    def draw(self, results: dict[str, voices.Decision]) -> None:
        from app.dialogs.transcript_viewer import _fmt_hms
        hint = _("Play samples, then tick the names to apply.") if self.catalog.get(self.project) else _(
            "Play samples before remembering a voice.")
        self.hint.configure(text=hint if results else "")
        self.results = results
        self.consent.configure(text=_("One speaker only. Voices stay on this computer.")
                               if any(r.vector is not None for r in results.values()) else "")
        self.ticks.clear()
        self.actions.clear()
        self.positions.clear()
        for widget in self.rows.winfo_children():
            widget.destroy()
        names = {r.id: r.name for r in self.catalog.get(self.project, [])}
        self.suggestions: dict[str, str] = {}
        for i, (name, result) in enumerate(results.items()):
            label = self.labels[name]
            row = ttk.Frame(self.rows, padding=4)
            row.grid(row=i, column=0, sticky="ew")
            row.columnconfigure(0, weight=1, uniform="label")
            row.columnconfigure(2, weight=1, uniform="label")
            ttk.Label(row, text=rtl_shaping.screen(name), wraplength=px(160)).grid(row=0,column=0,sticky="w")
            duration = ttk.Label(row, text=_fmt_hms(label.seconds))
            rtl_layout.keep_ltr(duration)
            duration.grid(row=0, column=1, padx=8)
            play = ttk.Button(row, text=_("Play"), width=7, command=lambda k=name: self.listen(k))
            play.grid(row=0, column=3, padx=4)
            if result.previews:
                self.actions.append(play)
            else:
                play.state(["disabled"])
            suggestion = names.get(result.key) if result.key is not None else None
            if suggestion and suggestion != name:
                self.suggestions[name] = suggestion
                tick = self.ticks[name] = tk.BooleanVar(self)
                check = ttk.Checkbutton(row, variable=tick, command=self.refresh)
                check.grid(row=0, column=2, sticky="w")
                self.actions.append(check)
                text = ttk.Label(row, text=rtl_shaping.screen(suggestion), wraplength=px(130))
                text.grid(row=0,column=2,sticky="w",padx=(36,0))
                text.bind("<Button-1>", lambda e, c=check: c.invoke())
                if result.mixed:
                    ttk.Label(row, text=_("Possible mix. Renames {matched} of {total} lines.",
                                         matched=len(result.lines), total=len(label.lines)),
                              wraplength=px(400)).grid(row=1,column=0,columnspan=4,sticky="w")
            elif result.vector is not None and voices.valid(name) and name not in names.values():
                title = _("Name and remember…") if generic(name) else _("Remember voice")
                button = ttk.Button(row, text=title, command=lambda k=name: self.enrol(k))
                button.grid(row=0, column=2, sticky="w")
                self.actions.append(button)
            else:
                status = row_status(suggestion == name, result.mixed)
                ttk.Label(row, text=status, wraplength=px(150)).grid(row=0, column=2, sticky="w")
            rtl_layout.mirror_tree(row)
        self.refresh()

    def refresh(self) -> None:
        checked = any(t.get() for t in self.ticks.values())
        locked = self.busy or checked
        self.projects.configure(state="disabled" if locked else "readonly")
        self.saved.configure(state="disabled" if locked or not self.catalog.get(self.project) else "readonly")
        self.close.configure(state="disabled" if self.writing else "normal")
        self.forget.configure(state="normal" if not locked and self.saved.current() > 0 else "disabled")
        self.save.configure(state="normal" if checked and not self.busy else "disabled")
        for widget in self.actions:
            disabled = self.busy or (checked and widget.cget("text") in (_("Remember voice"), _("Name and remember…")))
            widget.configure(state="disabled" if disabled else "normal")

    def enrol(self, name: str) -> None:
        vector, project = self.results[name].vector, self.project
        if vector is None or not self.current():
            return
        if generic(name):
            name = (ask_text(self, _("Remember voice"), _("New speaker name")) or "").strip()
            if not voices.valid(name) or generic(name) or not self.current():
                return
        source, identity, book = self.source, self.identity, self.catalog.copy()
        saved, cues = self.original, self.cues

        def write() -> voices.Catalog:
            verify(source, identity, saved, cues)
            row = voices.remember(project, name, vector)
            book[project] = sorted([*book.get(project, []), row], key=lambda v: v.name)
            return book

        def remembered(updated: voices.Catalog) -> None:
            self.update_book(updated)
            self.status.configure(text=_("Remembered {name}", name=rtl_shaping.screen(name)))

        self.run(write, remembered, write=True)

    def remove(self) -> None:
        project = self.project
        book = self.catalog.copy()
        if self.saved.current() <= 0:
            return
        row = book[project][self.saved.current()-1]
        book[project] = [r for r in book[project] if r.id != row.id]
        if not book[project]:
            del book[project]

        def write() -> voices.Catalog:
            voices.forget(project, row.id)
            return book

        self.run(write, self.update_book, write=True)

    def apply(self) -> None:
        if not self.current():
            return
        names = {i: self.suggestions[k] for k, tick in self.ticks.items() if tick.get()
                 for i in self.results[k].lines}
        selected = [self.suggestions[k] for k, tick in self.ticks.items() if tick.get()]
        occupied = set(self.labels)
        for row in self.cues:
            words = row.get("words")
            if isinstance(words, list):
                occupied.update(w["speaker"].strip() for w in words
                                if isinstance(w, dict) and isinstance(w.get("speaker"), str))
        for target in {n for n in selected if n in occupied or selected.count(n) > 1}:
            if not messagebox.askyesno(_("Rename speaker"), _("Merge with {name}?", name=target),
                                       parent=self, default="no"):
                return
        source, identity, saved, cues = self.source, self.identity, self.original, self.cues
        project, book = self.project, self.catalog

        def check() -> None:
            verify(source, identity, saved, cues)
            if voices.catalog().get(project) != book.get(project):
                raise ValueError

        def checked(_result: Any) -> None:
            if self.current() and self.viewer._apply_speaker_names(names, preserve_foreign=True):
                self.destroy()

        self.run(check, checked)

    def listen(self, name: str) -> None:
        self.stop_audio()
        if not self.current():
            return
        choices = self.results[name].previews
        pos = self.positions.get(name, 0)
        row = self.spans[choices[pos]]
        self.positions[name] = (pos+1) % len(choices)
        self.end = row["end"]
        source, identity = self.source, self.identity

        def start(valid: bool) -> None:
            if not valid or not self.current():
                return
            pause_other_viewers(self.viewer)
            if self.viewer.vlc_player and playback_requested(self.viewer):
                pause_transcript_audio(self.viewer)
            from app.dialogs.transcript_viewer import _fmt_hms
            self.status.configure(text=_fmt_hms(row["start"]) + " – " + _fmt_hms(row["end"]))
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
            elif self.player.is_playing() and self.player.get_time() < self.end*1000:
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
