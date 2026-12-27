"""Compare a second local reading with the selected transcript lines."""
from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import hashlib
import logging
import math
import os
import re
from threading import Event, Lock, Thread
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from app import dpi, rtl_shaping
from app.dialogs import viewer_sound
from app.dialogs.media_audio import pause_other_viewers, pause_transcript_audio, playback_requested
from app.domain.languages import WHISPER_LANGUAGES, subtitle_language_label
from app.domain.speed_text import duration_text
from app.i18n import _, ngettext, reading_order
from app.theme import script_fonts, tokens
from app.widgets.tooltip import bind_tooltip
from app.model_text import localize_model_label
from app.widgets.notice import notify
from app.widgets.reading_text import ReadingText, begins_rtl
from app.widgets.wrap_row import wrap_to_width
from core import hardware, language_models, live_model, model_manager, offline, reread
from core.config import update_config
from core.language_prior import normalize_whisper_language

_slot = Lock()
_SIZE = "viewer_reread_size"

# Keep vowel marks and joiners with their word. Compare unspaced CJK by character.
_TERM = (
    r"(?:(?![\u3040-\u30ff\u3400-\u9fff])[\w\u200c\u200d\u0300-\u036f\u0591-\u05bd"
    r"\u064b-\u065f\u0670\u0e31\u0e34-\u0e3a\u0e47-\u0e4e])+"
)
_WORD = re.compile(rf"{_TERM}(?:['’-]{_TERM})*|\S")


def _changes(before: str, after: str) -> list[tuple[int, int]]:
    """Ranges of new words, in the original string before wrapping or shaping."""
    if before == after:
        return []
    old = _WORD.findall(before)
    words = list(_WORD.finditer(after))
    new = [word[0] for word in words]
    # Anchor matching edges first. Otherwise a common word can be treated as
    # noise throughout a long passage, highlighting even its unchanged tail.
    start, end = 0, min(len(old), len(new))
    while start < end and old[start] == new[start]:
        start += 1
    suffix = 0
    while start + suffix < end and old[-1 - suffix] == new[-1 - suffix]:
        suffix += 1
    diff = SequenceMatcher(None, old[start:len(old) - suffix], new[start:len(new) - suffix])
    return [(words[start + a].start(), words[start + b - 1].end())
            for op, _, _, a, b in diff.get_opcodes() if op in ("insert", "replace")]


def _marked(text: str, ranges: list[tuple[int, int]]) -> str:
    """Inline marks for native bidi. Tk draws a row split by a tag in the wrong order."""
    parts = []
    at = 0
    for start, end in ranges:
        parts.extend((text[at:start], "‹", text[start:end], "›"))
        at = end
    return "".join(parts) + text[at:]


def _recording(path: str) -> tuple[int, int, int, int, int, bytes] | None:
    """Check file identity plus both ends without scanning hours of video over a share."""
    try:
        with open(path, "rb") as stream:
            stat = os.fstat(stream.fileno())
            digest = hashlib.sha256(stream.read(65536))
            if stat.st_size > 65536:
                stream.seek(-65536, os.SEEK_END)
                digest.update(stream.read(65536))
            if not os.path.samestat(stat, os.stat(path)):
                return None
            return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, digest.digest()
    except OSError:
        return None


def busy(app: Any) -> bool:
    for name in ("queue", "download_queue"):
        if any(job.status not in ("finished", "cancelled", "error") for job in getattr(app, name, ())):
            return True
    return bool(getattr(app, "live_session", None) or getattr(app, "_live_startup", None)
                or getattr(app, "model_setup_running", False) or getattr(app, "vc_busy", False)
                or getattr(app, "active_server_jobs", lambda: 0)())


def _wait_message() -> str:
    return _("Wait for the queue to finish, then try again.")


@dataclass
class Choice:
    slug: str
    label: str
    config: dict[str, Any]
    installed: bool


@dataclass
class Defaults:
    model: int
    language: str | None
    speeds: dict[str, float]

    def estimate(self, slug: str, seconds: float) -> str:
        speed = self.speeds.get(slug)
        if not speed:
            return ""
        elapsed = seconds / speed
        if not math.isfinite(elapsed) or elapsed <= 60:
            return ""
        return _("About {time}", time=duration_text(round(elapsed / 60) * 60))


def defaults(models: list[Choice], current: str, language: str | None,
             path: str, runs: list[dict[str, Any]]) -> Defaults:
    """Prefer this transcript's recorded model and language over session guesses."""
    names = {name.casefold(): code for name, code in WHISPER_LANGUAGES.items()}

    def code_for(value: Any) -> str | None:
        label = str(value or "").strip()
        return names.get(label.casefold()) or normalize_whisper_language(label)

    code = code_for(language)
    target = os.path.normcase(os.path.normpath(path))
    aliases = {str((c.config.get("model") or {}).get("name") or c.slug): c.slug for c in models}
    speeds: dict[str, float] = {}
    matched = False
    for run in runs:
        if run.get("status") != "finished":
            continue
        name = str(run.get("model") or "")
        slug = aliases.get(name, name)
        outputs = run.get("output_paths")
        if not matched and path and isinstance(outputs, list) and any(
            isinstance(p, str) and os.path.normcase(os.path.normpath(p)) == target for p in outputs
        ):
            matched = True
            current = slug or current
            code = code or code_for(run.get("language"))
        speed = run.get("speed_x")
        if (str(run.get("device")).lower() == "cpu" and isinstance(speed, (float, int)) and not isinstance(speed, bool)
                and 0 < speed < math.inf):
            speeds.setdefault(slug, speed)
    candidates = []
    for i, c in enumerate(models):
        if (not c.installed or model_manager.english_only_mismatch(c.config, c.slug, code)
                or not reread.fits(c.slug)):
            continue
        specific = language_models.by_model(c.slug)
        if specific and specific.language != code:
            continue
        size = hardware.estimate_model_ram_mb(c.slug) or 0
        candidates.append((c.slug != current, size, c.slug == "large-v3", -i))
    index = -max(candidates)[-1] if candidates else 0
    return Defaults(index, code, speeds)


def choices(config: dict[str, Any]) -> list[Choice]:
    """Resolve the same catalog as Live, including installed language-specific models."""
    models = dict(model_manager.catalog_models(config))
    hidden = {row.model for row in language_models.pinned_models()} - models.keys()
    result = []
    current = config.get("whisper_model")
    for slug in [*models, *sorted(hidden)]:
        cfg = live_model.live_model_config(config, slug)
        if not cfg:
            continue
        installed = live_model.is_downloaded(cfg)
        if not installed and (slug in hidden or offline.is_offline(config)):
            continue
        result.append(Choice(slug, models.get(slug, slug), cfg, installed))
    if (config.get("transcribe_backend", "faster_whisper") == "faster_whisper"
            and config.get("model_path") and live_model.is_downloaded(config)
            and not any(c.config["model_path"] == config["model_path"] for c in result)):
        name = os.path.basename(os.path.normpath(config["model_path"]))
        # A legacy folder override can disagree with the selector. Unknown
        # models use the conservative large-model budget at both checks.
        result.append(Choice("external", name, dict(config), True))
    return sorted(result, key=lambda c: (not c.installed, c.slug != current))


def show(viewer: Any, revision: reread.Cues, lines: list[int]) -> None:
    if viewer.segments is not revision or not viewer.media_path:
        notify(viewer, _("Select the lines again."), "warning")
        return
    if busy(viewer.master) or _slot.locked():
        notify(viewer, _wait_message(), "warning")
        return
    try:
        part = reread.Selection(revision, lines)
    except ValueError:
        notify(viewer, _("Choose consecutive lines with valid times, up to five minutes in total."), "warning")
        return
    if getattr(viewer, "_reread", None):
        viewer._reread.lift()
        return
    viewer._reread = Compare(viewer, part)


class Compare(tk.Toplevel):
    def __init__(self, viewer: Any, part: reread.Selection):
        super().__init__(viewer)
        self.viewer = viewer
        self.part = part
        self.source = viewer.media_path
        self.track = viewer._chosen_audio_track() or 0
        self.sound: viewer_sound.Playback | None = None
        self.listen_timer: str | None = None
        self.cancel = Event()
        self.running = False
        self.timer: str | None = None
        self.preview: list[reread.Reading] = []
        self.models: list[Choice] = []
        self.title(_("Transcribe this part again"))
        self.transient(viewer)
        self.resizable(True, True)
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda e: self.destroy())
        self.columnconfigure((0, 1), weight=1, uniform="side")
        self.rowconfigure(2, weight=1)
        self.model = ttk.Combobox(self, state="disabled", width=28)
        bind_tooltip(self.model, self.model_details)
        self.languages = [None, *WHISPER_LANGUAGES.values()]
        self.language = ttk.Combobox(self, state="readonly", width=18,
                                     values=[_("Automatic"), *map(subtitle_language_label, WHISPER_LANGUAGES)])
        self.language.current(0)
        for col, (label, field) in enumerate(((_("Model"), self.model), (_("Language"), self.language))):
            ttk.Label(self, text=label).grid(row=0, column=col, sticky="w", padx=8, pady=4)
            field.grid(row=1, column=col, sticky="ew", padx=8)
            field.bind("<<ComboboxSelected>>", self.clear)
        self.old, self.new = self.side(0, _("Current text")), self.side(1, _("New text"))
        self.fill(self.old, [str(row.get("text", "")) for row in part.rows])
        self.status = wrap_to_width(ttk.Label(self, text=_("Checking models…")))
        self.status.grid(row=3, column=0, columnspan=2, sticky="ew", padx=8)
        bar = ttk.Frame(self)
        bar.grid(row=4, column=0, columnspan=2, sticky="ew", padx=8, pady=8)
        ttk.Button(bar, text=_("▶ Play"), command=self.play).pack(side="left", padx=(0, 8))
        self.start = ttk.Button(bar, text=_("Transcribe again"), command=self.read, state="disabled")
        self.start.pack(side="left")
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=80)
        ttk.Button(bar, text=_("Close"), command=self.destroy).pack(side="right")
        self.use = ttk.Button(bar, text=_("Use the new text"), command=self.apply, state="disabled")
        self.use.pack(side="right", padx=8)
        config = dict(viewer._app_config())
        minimum = dpi.scaled_size(self, 600, 320)
        self.minsize(*minimum)
        size = config.get(_SIZE)
        if (isinstance(size, list) and len(size) == 2
                and all(type(n) is int and n > 0 for n in size)):
            width, height = dpi.fit_size(self, max(minimum[0], size[0]), max(minimum[1], size[1]))
        else:
            width, height = dpi.scaled_size(self, 960, 540)
        self.initial_size = [width, height]
        self.geometry(f"{width}x{height}")
        dpi.place_over(self, viewer, width, height)
        history = getattr(viewer.master, "history", None)
        path = getattr(viewer, "json_path", "")
        language = getattr(viewer, "language", None)
        if not language:
            known = {str(row["language"]) for row in part.rows if row.get("language")}
            if len(known) == 1:
                language = known.pop()

        def load() -> tuple[list[Choice], Defaults]:
            models = choices(config)
            runs = []
            if history is not None:
                try:
                    runs = history.list_transcriptions(limit=1000)
                except Exception:
                    logging.getLogger(__name__).debug("Reading history unavailable", exc_info=True)
            return models, defaults(models, str(config.get("whisper_model")), language, path, runs)

        self.background(load, self.loaded)

    def side(self, column: int, label: str) -> ReadingText:
        frame = ttk.LabelFrame(self, text=label)
        frame.grid(row=2, column=column, sticky="nsew", padx=8, pady=8)
        box = ReadingText(frame, wrap="word", height=9, width=31, state="disabled", padx=8, pady=8)
        script_fonts.use_text_font(box)
        box.tag_configure("changed", background=tokens.themed(tokens.ROW_WARN), underline=True)
        box.tag_raise("sel")
        scroll = ttk.Scrollbar(frame, command=box.yview)
        box.on_scroll = scroll.set
        scroll.pack(side="right", fill="y")
        box.pack(fill="both", expand=True)
        return box

    def fill(self, box: ReadingText, lines: list[str]) -> None:
        box.configure(state="normal")
        box.clear_text()
        highlights = []
        offset = 0
        for i, text in enumerate(lines):
            ranges = []
            if box is self.new:
                muted = not self.preview[i].text
                box.tag_configure(f"line{i}", foreground=tokens.themed(tokens.TEXT_MUTED) if muted else "")
                if not muted:
                    ranges = _changes(str(self.part.rows[i].get("text", "")), text)
            if ranges and not rtl_shaping.applies() and rtl_shaping.has_rtl_letter(text):
                rtl = begins_rtl(text)
                box.add_text(reading_order(_marked(text, ranges), rtl), text, f"line{i}", rtl=rtl)
                box.add_text("\n", "\n", f"line{i}")
            else:
                self.viewer._insert_reading_text(box, text + "\n", f"line{i}", text)
                highlights.extend((i, offset, a, b) for a, b in ranges)
            offset += len(text) + 1
        # A later cue can turn shaping on for the whole box.
        for i, offset, a, b in highlights:
            if box.shaped is not None:
                box.shaped.highlight("changed", offset + a, offset + b)
            else:
                box.tag_add("changed", f"line{i}.first+{a}c", f"line{i}.first+{b}c")
        box.configure(state="disabled")

    def clear(self, event: object = None) -> None:
        self._close_sound()
        self.preview = []
        self.recording = None
        self.fill(self.new, [])
        self.use.configure(state="disabled")
        self.status.configure(text=self.estimate())

    def estimate(self) -> str:
        choice = self.models[self.model.current()]
        return self.settings.estimate(choice.slug, self.part.end - self.part.start)

    def model_details(self) -> str:
        index = self.model.current()
        if index < 0:
            return ""
        choice = self.models[index]
        return localize_model_label(choice.config, choice.slug, choice.label)

    def loaded(self, result: tuple[list[Choice], Defaults]) -> None:
        models, settings = result
        self.models, self.settings = models, settings
        if not models:
            self.status.configure(text=_("No Whisper model is available. Download one and try again."))
            return
        labels = []
        for c in models:
            label = c.label.partition(" — ")[0]
            labels.append(label if c.installed else _("{model}   (not downloaded)", model=label))
        self.model.configure(values=labels)
        self.model.current(settings.model)
        if settings.language in self.languages:
            self.language.current(self.languages.index(settings.language))
        self.status.configure(text=self.estimate())

    def background(self, work: Callable[[], Any], done: Callable[[Any], None], *, job: bool = False) -> None:
        """Only this Tk callback touches widgets. Cancel also during load or download."""
        cancel = self.cancel = Event()
        result: list[Any] = []
        finished = Event()
        self.running = True
        self.progress.pack(side="left", padx=8)
        self.progress.start()
        for control in (self.start, self.model, self.language):
            control.configure(state="disabled")

        def run() -> None:
            try:
                result.append(work())
            except Exception:
                if not cancel.is_set():
                    logging.getLogger(__name__).warning("Could not read selection", exc_info=True)
            finally:
                if job:
                    _slot.release()
                finished.set()

        def poll() -> None:
            if job and busy(self.viewer.master):
                cancel.set()
            if not finished.is_set():
                self.timer = self.after(100, poll)
                return
            self.timer = None
            self.running = False
            self.progress.stop()
            self.progress.pack_forget()
            if cancel.is_set():
                self.status.configure(text=_wait_message())
            elif not result:
                self.status.configure(text=_("Could not transcribe this part. Check the recording and model, then try again."))
            else:
                done(result[0])
            if self.winfo_exists() and self.models and not self.running:
                self.start.configure(state="normal")
                self.model.configure(state="readonly")
                self.language.configure(state="readonly")

        try:
            Thread(target=run, name="viewer-reread", daemon=not job).start()
        except RuntimeError:
            if job:
                _slot.release()
            finished.set()
        self.timer = self.after(80, poll)

    def read(self) -> None:
        player = self.viewer._sound or self.sound
        route = player.route if player and player.loaded else None
        self.clear()
        choice = self.models[self.model.current()]
        lang = self.languages[self.language.current()]
        app = self.viewer.master
        if model_manager.english_only_mismatch(choice.config, choice.slug, lang):
            self.status.configure(text=_("Choose a multilingual model for this language."))
            return
        if busy(app) or _slot.locked():
            self.status.configure(text=_wait_message())
            return
        if not reread.fits(choice.slug):
            self.status.configure(text=_("Not enough free memory. Choose a smaller model or try again later."))
            return
        download = not choice.installed
        if download:
            if offline.is_offline():
                self.status.configure(text=_("Offline mode is on"))
                return
            if not app._ask_model_download(choice.slug) or not self.winfo_exists():
                return
        if busy(app) or not _slot.acquire(blocking=False):
            self.status.configure(text=_wait_message())
            return
        self.status.configure(text=_("Downloading…") if download else
                              " ".join(filter(None, (_("Transcribing this part…"), self.estimate()))))
        part = self.part
        # A temporary soundtrack may have been decoded before the source was replaced.
        request = dict(path=os.path.abspath(self.source), track=self.track,
                       indexed=bool(route and route[:2] == (self.source, self.track)),
                       offset=part.offset, stop=part.stop, language=lang, model=choice.config["model_path"])

        def work() -> list[reread.Word] | None:
            if download:
                model_manager.ensure_model(choice.config, cancel_event=self.cancel)
                choice.installed = True
            if not live_model.is_downloaded(choice.config) or not reread.fits(choice.slug):
                raise ValueError
            self.recording = _recording(self.source)
            if self.recording is None:
                return None
            # A replacement at the same path may have gaps in its timestamps.
            if request["indexed"]:
                request["indexed"] = bool(viewer_sound.direct_duration(self.source, self.track, self.cancel))
            words = reread.run(request, self.cancel)
            return words if _recording(self.source) == self.recording else None

        self.background(work, self.compared, job=True)

    def _close_sound(self) -> None:
        if self.sound:
            if self.listen_timer:
                self.after_cancel(self.listen_timer)
                self.listen_timer = None
            self.sound.close()
            self.sound = None

    def stale(self) -> None:
        self.clear()
        if self.viewer._sound and self.viewer.media_path == self.source:
            self.viewer._load_media()
        self.status.configure(text=_("The recording changed. Close this window and select the lines again."))

    def compared(self, words: list[reread.Word] | None) -> None:
        if words is None:
            self.stale()
            return
        # Play stays available while reading. Its copy predates the preview.
        self._close_sound()
        try:
            self.preview = self.part.preview(words)
        except ValueError:
            self.status.configure(text=_("Could not transcribe this part. Check the recording and model, then try again."))
            return
        self.fill(self.new, [line.text or (_("Unclear boundary") if line.uncertain else
                                           _("Repeated text") if line.loop else _("No speech detected"))
                             for line in self.preview])
        kept = sum(not line.text for line in self.preview)
        notice = ngettext("The app will keep and mark {n} original line.",
                          "The app will keep and mark {n} original lines.", kept) if kept else ""
        if self.part.gap_words:
            notice = (notice + " " + _("Speech between lines was left out.")).strip()
        self.status.configure(text=notice)
        self.use.configure(state="normal")

    def apply(self) -> None:
        self.use.configure(state="disabled")
        self.background(lambda: _recording(self.source), self.apply_checked)

    def apply_checked(self, recording: tuple[int, int, int, int, int, bytes] | None) -> None:
        if recording is None or recording != self.recording:
            self.stale()
            return
        self.use.configure(state="normal")
        v = self.viewer
        try:
            if v.media_path != self.source or (v._ear and v._ear.has_changes()):
                raise ValueError
            revision = self.part.replace(v.segments, self.preview)
        except ValueError:
            self.status.configure(text=_("The transcript changed. Close this window and select the lines again."))
            return
        kept = sum(not line.text for line in self.preview)
        v._apply_edit(revision, _("Transcribe this part again"))
        if v.segments is not revision and revision != v.segments:
            return
        self.destroy()
        if kept:
            notify(v, ngettext("Kept and marked {n} original line.",
                               "Kept and marked {n} original lines.", kept))

    def pause(self) -> bool:
        if self.listen_timer:
            self.after_cancel(self.listen_timer)
            self.listen_timer = None
        if self.sound and self.sound.is_playing():
            self.sound.pause()
            return True
        return False

    def play(self) -> None:
        v = self.viewer
        if self.pause():
            return
        pause_other_viewers(v)
        if v.vlc_player and playback_requested(v):
            pause_transcript_audio(v)
        if self.sound is None:
            self.sound = viewer_sound.Playback()
            source = self.source
            expected = self.recording if self.preview else None
            self.sound.open(source, self.track, round(self.part.start * 1000),
                            verify=(lambda: _recording(source) == expected) if expected else None)
        else:
            self.sound.seek(round(self.part.start * 1000))
        self.sound.play()
        self.listen()

    def listen(self) -> None:
        self.listen_timer = None
        sound = self.sound
        if sound is None:
            return
        sound.poll()
        if sound.state == "Error":
            if sound.obsolete:
                self.stale()
                return
            self.status.configure(text=_("Could not play this recording."))
        elif sound.get_time() >= round(self.part.end * 1000):
            sound.pause()
        elif sound.is_playing():
            self.listen_timer = self.after(30, self.listen)

    def destroy(self) -> None:
        self.cancel.set()
        if self.timer:
            self.after_cancel(self.timer)
        if self.listen_timer:
            self.after_cancel(self.listen_timer)
        self.progress.stop()
        if self.sound:
            self.sound.close()
        self.viewer._reread = None
        size = [self.winfo_width(), self.winfo_height()]
        if self.winfo_ismapped() and self.state() == "normal" and size != self.initial_size:
            config = self.viewer._app_config()
            if config is getattr(self.viewer.master, "app_config", None):
                config[_SIZE] = size
                try:
                    update_config(lambda data: data.update({_SIZE: size}))
                except OSError:
                    logging.getLogger(__name__).warning("Could not save the comparison size", exc_info=True)
        super().destroy()
