"""Review only the verified, retained microphone take. No work during capture."""
from __future__ import annotations

import threading
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import ttk
from typing import Any

from app.i18n import _, plain
from core import diarization, recording_recovery


def controls(app: Any, more: Any, ctl: Any) -> None:
    from .live_tab import _save_config

    app.live_speakers_var = tk.BooleanVar(value=app.app_config.get("live_speakers") is True)

    def changed() -> None:
        app.app_config["live_speakers"] = app.live_speakers_var.get()
        _save_config(app)
        sync(app)

    row = ttk.Frame(more)
    row.grid(row=3, column=1, columnspan=2, sticky="w")
    check = app.live_speakers_check = ttk.Checkbutton(
        row, text=_("Label speakers after Stop"), variable=app.live_speakers_var, command=changed)
    check.grid(row=0, column=0, sticky="w")
    project = app.live_project = ttk.Combobox(row, state="readonly", width=18)
    project.grid(row=0, column=1, padx=6)
    project.grid_remove()
    app.live_projects = []
    app.live_speaker_cancel = ttk.Button(ctl, text=_("Cancel"), command=lambda: request_stop(app))

    def load() -> None:
        from core import returning_speakers as voices

        try:
            names = sorted(voices.catalog())
        except Exception:
            return

        def ready() -> None:
            if not check.winfo_exists():
                return
            previous = project.get() if project.current() > 0 else ""
            app.live_projects = names
            project.configure(values=[_("Names from…"), *names])
            project.current(names.index(previous)+1 if previous in names else 0)
            sync(app)

        app.post_to_main(ready)

    def discover() -> None:
        if app.live_speakers_var.get() and app.live_keep_var.get():
            threading.Thread(target=load, daemon=True).start()

    check.bind("<Map>", lambda e: discover())
    app.live_speakers_var.trace_add("write", lambda *_: discover())
    app.live_keep_var.trace_add("write", lambda *_: discover())
    sync(app)


def sync(app: Any) -> None:
    from .live_tab import _SOURCE_MIC

    if not hasattr(app, "live_speakers_check"):
        return
    enabled = app.live_keep_var.get() and app.live_source_var.get() == _SOURCE_MIC
    label = (_("Label speakers after Stop") if enabled else _("Label speakers (keep microphone audio)"))
    app.live_speakers_check.configure(state="normal" if enabled else "disabled", text=label)
    if enabled and app.live_speakers_var.get() and app.live_projects:
        app.live_project.grid()
    else:
        app.live_project.grid_remove()


@dataclass
class Review:
    first: int
    rows: list[dict]
    project: str
    stop: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    original: Path | None = None
    revision: tuple | None = None
    prior_text: Path | None = None
    saved: Path | None = None
    message: str = ""
    progress: float = 0.
    speaker_count: int = 0

    def run(self, session: Any, audio: str) -> None:
        from core.live import _same_version
        from . import live_tab

        path = Path(audio)
        stamp = session.delivery_stamps()[audio]

        def check() -> None:
            if self.stop.is_set():
                raise InterruptedError
            if not _same_version(stamp, path.lstat()) or recording_recovery.has_marker(path.parent):
                raise OSError("Recording changed")

        def update(value: float) -> None:
            self.progress = value

        check()
        body = "".join(r["text"] + "\n" for r in self.rows)
        revision = live_tab._save_revision(audio)
        if revision is None or (self.revision is not None and self.revision != revision):
            raise OSError("Recording changed")
        self.revision = revision
        if self.prior_text is not None:
            try:
                if self.prior_text.read_text(encoding="utf8") == body:
                    self.original = self.prior_text
            except (OSError, UnicodeError):
                pass
        if self.original is None:
            self.original = Path(live_tab._save_text_atomically(str(path.with_suffix(".txt")), body, autosave=True))
        check()
        turns = diarization.diarize(audio, cancelled=self.stop.is_set, progress_cb=update)
        check()
        diarization.assign_speakers_to_segments(self.rows, turns, unambiguous=True)
        labels: dict[str, int] = {}
        for row in self.rows:
            if label := row.get("speaker"):
                number = labels.setdefault(label, self.speaker_count + len(labels) + 1)
                row["speaker"] = plain(_("Speaker {number}?", number=number))
        self.speaker_count += len(labels)
        if not labels:
            self.message = _("No speaker labels found.")
            return
        if self.project:
            try:
                self._names(audio)
            except Exception:
                self.message = _("Could not suggest names.")
        body = "".join(line(r) + "\n" for r in self.rows)
        check()
        if live_tab._save_revision(audio) != revision:
            raise OSError("Recording changed")
        check()
        self.saved = Path(live_tab._save_text_atomically(str(path.with_suffix(".speakers.txt")), body, autosave=True))

    def _names(self, audio: str) -> None:
        from core import returning_speakers as voices

        people = voices.catalog().get(self.project, [])
        labels, spans = voices.plan(self.rows)
        if not people or not spans:
            return
        pairs = voices.analyse(audio, spans, self.stop)
        bank = {p.id: p.vector for p in people}
        names = {p.id: p.name for p in people}
        updates = {}
        for label in labels.values():
            result = voices.suggest(label, pairs, bank)
            if result.key is not None:
                for i in result.lines:
                    updates[i] = names[result.key] + "?"
        if voices.catalog().get(self.project) != people:
            raise ValueError("Remembered voices changed")
        for i, name in updates.items():
            self.rows[i]["speaker"] = name


def line(row: dict) -> str:
    return f"{row['speaker']}: {row['text']}" if row.get("speaker") else row["text"]


def snapshot(app: Any, session: Any) -> Review | None:
    if (not hasattr(app, "live_speakers_var") or not app.live_speakers_var.get()
            or getattr(session, "mode", "") != "mic" or not session.keep_recording
            or getattr(session, "unreported_text_events", 0) or getattr(session, "cleared_unsaved_text", False)):
        return None
    first = app._live_session_start_line
    rows = [dict(r, start=r["start"]-app._live_offset, end=r["end"]-app._live_offset)
            for r in app._live_segments[first:]]
    if not rows or any(r.get("speaker") for r in rows) or [r["text"] for r in rows] != app.live_lines[first:]:
        return None
    project = app.live_project.get() if app.live_project.current() > 0 else ""
    return Review(first, rows, project, speaker_count=getattr(app, "_live_speaker_count", 0))


def request_stop(app: Any) -> None:
    # Publication might already have started. Let poll report its actual result.
    if job := getattr(app, "_live_review", None):
        job.stop.set()


def cancel(app: Any) -> None:
    """Detach the old take on Clear, exit or the next Start."""
    if getattr(app, "_live_retry", None):
        app._live_retry = None
        app.live_speaker_cancel.pack_forget()
    if job := getattr(app, "_live_review", None):
        job.stop.set()
        app._live_review = None
        app.live_speaker_cancel.pack_forget()
        app.live_status_var.set(_("Stopped."))


def retry(app: Any) -> None:
    session, previous = app._live_retry
    if session is getattr(app, "_live_take", None):
        begin(app, session, previous=previous)


def begin(app: Any, session: Any, *, previous: Review | None = None) -> None:
    from .live_tab import _deliver_recording, _redraw_review

    job = snapshot(app, session)
    if job is None:
        if previous is not None:
            cancel(app)
        return
    app._live_retry = None
    app._live_review = job
    session.speaker_review = job
    if previous is not None:
        job.prior_text = previous.original or previous.prior_text
        job.revision = previous.revision
        _deliver_recording(app, session, session.recording_path)
    app.live_speaker_cancel.configure(text=_("Cancel"), command=lambda: request_stop(app))
    app.live_speaker_cancel.pack(side="left", before=app.live_status_text)

    def poll() -> None:
        if getattr(app, "_live_review", None) is not job:
            return
        if not job.done.is_set():
            app.live_status_var.set(_("Identifying speakers… {percent}%", percent=min(99, int(job.progress*100))))
            app.after(300, poll)
            return
        app._live_review = None
        app.live_speaker_cancel.pack_forget()
        if job.original:
            app.log(_("Saved {name}", name=str(job.original)))
        if job.saved:
            message = _("Saved {name}", name=str(job.saved))
            app.log(message)
            app.live_status_var.set(job.message or message)
            if [r["text"] for r in job.rows] == app.live_lines[job.first:]:
                for i, row in enumerate(job.rows, job.first):
                    app._live_segments[i]["speaker"] = row.get("speaker")
                    app.live_lines[i] = line(row)
                app._live_speaker_count = job.speaker_count
                _redraw_review(app)
        else:
            app.live_status_var.set(job.message or _("Could not identify speakers."))
            if getattr(app, "_live_take", None) is session:
                app._live_retry = session, job
                app.live_speaker_cancel.configure(text=_("Retry speaker labels"), command=lambda: retry(app))
                app.live_speaker_cancel.pack(side="left", before=app.live_status_text)

    app.after(100, poll)


def finish(job: Review, session: Any, paths: list[str]) -> None:
    try:
        paths = paths or session.delivered_files(".wav")
        if len(paths) == 1:
            job.run(session, paths[0])
    except diarization.DiarizationUnavailable:
        job.message = (_("Could not identify speakers.") if diarization.is_available()
                       else _("Install the speaker models first."))
    except InterruptedError:
        job.message = _("Stopped.")
    except OSError:
        job.message = _("Could not save the file")
    except Exception:
        job.message = _("Could not identify speakers.")
    finally:
        job.done.set()
