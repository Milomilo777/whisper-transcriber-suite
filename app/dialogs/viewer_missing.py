"""One pass over the open transcript. Decisions use the viewer's edit history."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
import os
from pathlib import Path
import re
from threading import Event, Thread
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from app import dpi, rtl_layout
from app.dialogs import viewer_reread as rr, viewer_sound
from app.dialogs.media_audio import pause_other_viewers, pause_transcript_audio, playback_requested
from app.i18n import _, ngettext
from app.theme import script_fonts
from app.widgets.notice import notify
from app.widgets.reading_text import ReadingText
from app.widgets.wrap_row import wrap_to_width
from core.media_audio import audio_ordinal
from core import collapse_rescue, missing_words, model_manager, reread


def show(viewer: Any) -> None:
    if getattr(viewer, "_reread", None):
        viewer._reread.lift()
    elif not viewer.media_path:
        notify(viewer, _("Could not play this recording."), "warning")
    elif rr.busy(viewer.master) or rr._slot.locked():
        notify(viewer, rr._wait_message(), "warning")
    else:
        viewer._reread = Review(viewer)


def _pair(options: dict, rows: reread.Cues) -> list[str]:
    langs = options.get("languages")
    if isinstance(langs, list) and len(langs) == 2 and all(isinstance(c, str) for c in langs):
        return langs
    common = Counter(str(r["language"]) for r in rows if r.get("language"))
    return [c for c, _ in common.most_common(2)] if len(common) >= 2 else []


def _model(config: dict) -> str:
    for choice in rr.choices(config):
        if (choice.installed and not model_manager.is_english_only(choice.config, choice.slug)
                and reread.fits(choice.slug)):
            folder = Path(choice.config["model_path"])
            if all((folder / f).is_file() for f in ("config.json", "tokenizer.json", "model.bin")):
                return str(folder.absolute())
    return ""


def _usable(item: Any, rows: reread.Cues, starts: list[float], ends: list[float]) -> bool:
    # A gap insertion reindexes every later suggestion, even those not yet displayed.
    if not isinstance(item, dict) or "index" not in item:
        return False
    index = item["index"]
    try:
        start, end = reread._at(item, "start"), reread._at(item, "end")
        for value in (item.get("text"), item.get("language", "")):
            if not isinstance(value, str):
                return False
            value.encode("utf-8")
    except ValueError:
        return False
    if start >= end or item["text"] and not item["text"].strip():
        return False
    if index is None:
        # Every cue starting before this gap ends must finish before it starts.
        return bisect_left(starts, end) == bisect_right(ends, start)
    return (type(index) is int and 0 <= index < len(rows)
            and (start, end) == (rows[index]["start"], rows[index]["end"]))


def _check(path: str, track: int | None, revision: reread.Cues, config: dict, history: Any,
           transcript: str, source: Any, cancel: Event) -> tuple[Any, bool, list[dict], int]:
    from app.dialogs import share_page
    from app.dialogs.transcript_viewer import _cue_flags

    stamp = rr._recording(path)
    share_page.verify_source(source, path)
    lookup = getattr(history, "matched_run_options", None)
    options = (lookup(path, transcript) or {}) if lookup else {}
    tracks = {audio_ordinal(r.get("audio_track")) for r in revision}
    tracks.discard(None)
    if track is None:
        track = next(iter(tracks), audio_ordinal(options.get("audio_track")))
    if not stamp or any(r.get("audio_track", track) != track or r.get("audio_repaired") for r in revision):
        raise ValueError
    duration = max((reread._at(r, "end") for r in revision), default=0.)
    collapsed = {s.first for s in collapse_rescue.find_suspect_spans(revision, duration)
                 if s.kind == "collapsed"}
    pair = _pair(options, revision)
    rows = []
    for i, row in enumerate(revision):
        if cancel.is_set():
            raise InterruptedError
        flags = _cue_flags(revision, i)
        doubt = i in collapsed or any(t != "conf_high" for t in flags.tags())
        text = str(row.get("text") or "")
        language = row.get("language")
        if not language and "en" in pair and ("fa" in pair or "ja" in pair):
            if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", text):
                language = "ja" if "ja" in pair else None
            elif re.search(r"[\u0600-\u06ff]", text):
                language = "fa" if "fa" in pair else None
            elif re.search(r"[a-zA-Z]", text):
                language = "en"
        rows.append(dict(start=row["start"], end=row["end"], language=language, doubt=doubt))
    model = _model(config)
    request = dict(path=os.path.abspath(path), model=model, track=track, missing_words=True,
                   languages=pair, rows=rows, begin=options.get("clip_start") or 0.,
                   limit=options.get("clip_end") or 43200.)
    result: Any = reread.run(request, cancel)
    if rr._recording(path) != stamp or not isinstance(result, list):
        raise ValueError
    starts = sorted(r["start"] for r in rows)
    ends = sorted(r["end"] for r in rows)
    items = [item for item in result if _usable(item, revision, starts, ends)]
    if result and not items:
        raise ValueError
    return stamp, bool(model), items, track or 0


def warning(old: str, new: str) -> str:
    if not new or old == new:
        return ""
    numbers = re.findall(r"\d+", old) != re.findall(r"\d+", new)
    # Uncased scripts have no reliable capital-letter cue for names.
    names = any(c.isupper() or (c.isalpha() and c.lower() == c.upper())
                for a, b in ((old, new), (new, old)) for i, j in rr._changes(a, b) for c in b[i:j])
    return " · ".join(filter(None, (_("Check names") if names else "", _("Check numbers") if numbers else "")))


class Review(tk.Toplevel):
    def __init__(self, viewer: Any):
        super().__init__(viewer)
        self.viewer = viewer
        self.revision = viewer.segments
        self.source = viewer.media_path
        self.transcript = viewer.json_path
        self.selected_track = viewer._chosen_audio_track()
        self.track = self.selected_track or 0
        self.pending = False
        self.cancel = Event()
        self.timer: str | None = None
        self.listen_timer: str | None = None
        self.sound: viewer_sound.Playback | None = None
        self.items: list[dict] = []
        self.at = 0
        self.title(_("Check for missing words"))
        self.transient(viewer)
        self.bind("<Escape>", lambda e: self.request_close())
        self.protocol("WM_DELETE_WINDOW", self.request_close)
        self.columnconfigure((0, 1), weight=1, uniform="side")
        self.rowconfigure(1, weight=1)
        self.count = ttk.Label(self)
        self.count.grid(row=0, column=0, sticky="w", padx=10, pady=6)
        self.clock = ttk.Label(self)
        rtl_layout.keep_ltr(self.clock)
        self.clock.grid(row=0, column=1, sticky="e", padx=10)
        self.old = self.side(0, _("Current text"))
        self.new = self.side(1, _("New text"))
        self.status = wrap_to_width(ttk.Label(self, text=_("Checking…")))
        self.status.grid(row=2, columnspan=2, sticky="ew", padx=10, pady=4)
        bar = ttk.Frame(self)
        bar.grid(row=3, columnspan=2, sticky="ew", padx=8, pady=8)
        self.play_btn = ttk.Button(bar, text=_("▶ Play"), command=self.play)
        self.edit_btn = ttk.Button(bar, text=_("Edit text"), command=self.edit)
        self.take = ttk.Button(bar, text=_("Use this text"), command=self.accept, style="Accent.TButton")
        self.keep = ttk.Button(bar, text=_("Keep"), command=self.advance)
        for button in (self.play_btn, self.edit_btn, self.take, self.keep):
            button.pack(side="left", padx=3)
        self.close_btn = ttk.Button(bar, text=_("Cancel"), command=self.request_close)
        self.close_btn.pack(side="right")
        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.grid(row=4, columnspan=2, sticky="ew")
        width, height = dpi.scaled_size(self, 800, 420)
        self.geometry(f"{width}x{height}")
        dpi.place_over(self, viewer, width, height)
        rtl_layout.mirror_window(self)
        config, history = dict(viewer._app_config()), getattr(viewer.master, "history", None)
        source = getattr(viewer, "_export_source", None)
        self.start(lambda: _check(self.source, self.selected_track, self.revision, config, history,
                                  self.transcript, source, self.cancel), self.loaded, scan=True)

    def side(self, column: int, title: str) -> ReadingText:
        frame = ttk.LabelFrame(self, text=title)
        frame.grid(row=1, column=column, sticky="nsew", padx=8)
        box = ReadingText(frame, wrap="word", width=22, height=6, state="disabled", padx=8, pady=8)
        script_fonts.use_text_font(box)
        scroll = ttk.Scrollbar(frame, command=box.yview)
        box.on_scroll = scroll.set
        scroll.pack(side="right", fill="y")
        box.pack(fill="both", expand=True)
        return box

    def disable(self) -> None:
        for button in (self.play_btn, self.edit_btn, self.take, self.keep):
            button.configure(state="disabled")

    def start(self, work: Callable, done: Callable, *, scan: bool = False) -> None:
        self.disable()
        if scan and not rr._slot.acquire(blocking=False):
            self.status.configure(text=rr._wait_message())
            return
        self.progress.start()
        results = []
        finished = Event()

        def run() -> None:
            try:
                results.append(work())
            except Exception:
                pass
            finally:
                if scan:
                    rr._slot.release()
                finished.set()

        def poll() -> None:
            if scan and rr.busy(self.viewer.master):
                self.cancel.set()
            if not finished.is_set():
                self.timer = self.after(100, poll)
                return
            self.timer = None
            self.progress.stop()
            self.progress.grid_remove()
            self.close_btn.configure(text=_("Close"))
            if self.pending:
                self.unlock()
            if self.cancel.is_set():
                self.status.configure(text=rr._wait_message())
            elif not results:
                self.status.configure(text=_("Could not transcribe this part. Check the recording and model, then try again."))
            elif not self.current():
                self.status.configure(text=_("The transcript changed. Close this window and select the lines again."))
            else:
                done(results[0])

        try:
            Thread(target=run, daemon=not scan).start()
        except RuntimeError:
            if scan:
                rr._slot.release()
            finished.set()
        self.timer = self.after(50, poll)

    def current(self) -> bool:
        v = self.viewer
        return (v.segments is self.revision and v.media_path == self.source and v.json_path == self.transcript
                and v._chosen_audio_track() == self.selected_track and not v._closing)

    def loaded(self, result: tuple[Any, bool, list[dict], int]) -> None:
        self.stamp, self.model, self.items, self.track = result
        self.render()

    def render(self) -> None:
        from app.dialogs.transcript_viewer import _fmt_hms
        self.disable()
        n = len(self.items)
        self.count.configure(text=ngettext("{n} place", "{n} places", n=n))
        if self.at >= n:
            self.clock.configure(text="")
            self.status.configure(text=_("Done") if self.model else _("No multilingual model installed."))
            for box in (self.old, self.new):
                box.configure(state="normal")
                box.clear_text()
                box.configure(state="disabled")
            self.close_btn.focus_set()
            return
        item = self.items[self.at]
        self.clock.configure(text=f"{self.at+1}/{n}   {_fmt_hms(item['start'])} – {_fmt_hms(item['end'])}")
        index = item["index"]
        old = str(self.revision[index].get("text") or "") if index is not None else ""
        new = item["text"]
        for box, text, other in ((self.old, old, new), (self.new, new, old)):
            box.configure(state="normal")
            box.clear_text()
            shown = rr._marked(text, rr._changes(other, text)) if new else text
            self.viewer._insert_reading_text(box, shown or "—", "line", text)
            box.configure(state="disabled")
        self.status.configure(text=warning(old, new) if self.model else _("No multilingual model installed."))
        for button in (self.play_btn, self.edit_btn, self.keep):
            button.configure(state="normal")
        if new and new != old:
            self.take.configure(state="normal")
        self.play_btn.focus_set()

    def edit(self) -> None:
        from app.dialogs.transcript_viewer import EditCueDialog
        self.stop()
        item = self.items[self.at]
        value = item["text"]
        if not value and item["index"] is not None:
            value = str(self.revision[item["index"]].get("text") or "")
        dialog = EditCueDialog(self.viewer, value)
        if self.winfo_exists() and dialog.result and dialog.result.strip():
            if dialog.result != item["text"]:
                item["language"] = ""
                item["text"] = dialog.result
            self.render()
            self.accept()

    def accept(self) -> None:
        self.stop()
        self.pending = True
        self.viewer._cue_drafts.add(self)
        self.close_btn.configure(state="disabled")
        self.start(lambda: rr._recording(self.source), self.apply_checked)

    def apply_checked(self, stamp: Any) -> None:
        if not stamp or stamp != self.stamp:
            self.stale()
            return
        item = self.items[self.at]
        try:
            rows = missing_words.revise(self.revision, item["index"], item["start"], item["end"],
                                         item["text"], self.track, item.get("language", ""))
        except ValueError:
            self.render()
            self.status.configure(text=_("The transcript changed. Close this window and select the lines again."))
            return
        if not self.current() or not self.viewer._apply_edit(rows, _("Check for missing words")):
            self.render()
            return
        self.revision = self.viewer.segments
        self.selected_track = self.viewer._chosen_audio_track()
        if item["index"] is None:
            inserted = next(i for i, r in enumerate(rows) if r["start"] == item["start"] and r["end"] == item["end"])
            for later in self.items[self.at+1:]:
                idx = later["index"]
                if idx is not None and idx >= inserted:
                    later["index"] += 1
        if recovery := getattr(self.viewer, "_recovery", None):
            recovery._snapshot()
            self.pending = True
            self.close_btn.configure(state="disabled")
            self.wait_saved(recovery.store)
        else:
            self.advance()

    def wait_saved(self, store: Any) -> None:
        if not store.idle.is_set():
            self.timer = self.after(50, self.wait_saved, store)
            return
        self.timer = None
        self.unlock()
        self.advance()
        if store.failed:
            self.status.configure(text=_("Could not update the recovery copy. Save your changes."))

    def has_changes(self) -> bool:
        return self.pending

    def unlock(self) -> None:
        self.pending = False
        self.viewer._cue_drafts.discard(self)
        self.close_btn.configure(state="normal")

    def request_close(self) -> None:
        if not self.pending:
            self.destroy()

    def advance(self) -> None:
        self.stop()
        self.at += 1
        self.render()

    def stale(self) -> None:
        self.stop()
        self.disable()
        self.status.configure(text=_("The recording changed. Close this window and select the lines again."))

    def play(self) -> None:
        if self.sound:
            self.stop()
            return
        pause_other_viewers(self.viewer)
        if self.viewer.vlc_player and playback_requested(self.viewer):
            pause_transcript_audio(self.viewer)
        self.sound = viewer_sound.Playback()
        self.sound.open(self.source, self.track, round(self.items[self.at]["start"] * 1000),
                        verify=lambda: rr._recording(self.source) == self.stamp)
        self.sound.play()
        self.listen()

    def listen(self) -> None:
        self.listen_timer = None
        if not self.sound:
            return
        self.sound.poll()
        if self.sound.state == "Error":
            if self.sound.obsolete:
                self.stale()
                return
            self.status.configure(text=_("Could not play this recording."))
        elif self.sound.get_time() < round(self.items[self.at]["end"] * 1000) and self.sound.is_playing():
            self.listen_timer = self.after(30, self.listen)
            return
        self.stop()

    def stop(self) -> None:
        if self.listen_timer:
            self.after_cancel(self.listen_timer)
            self.listen_timer = None
        if self.sound:
            self.sound.close()
            self.sound = None

    def pause(self) -> bool:
        playing = bool(self.sound)
        self.stop()
        return playing

    def destroy(self) -> None:
        self.viewer._cue_drafts.discard(self)
        self.cancel.set()
        if self.timer:
            self.after_cancel(self.timer)
        self.stop()
        self.progress.stop()
        self.viewer._reread = None
        super().destroy()
