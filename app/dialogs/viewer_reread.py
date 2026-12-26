"""Compare a second local reading with the selected transcript lines."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import math
import os
from threading import Event, Lock, Thread
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from app.dialogs import viewer_sound
from app.domain.languages import WHISPER_LANGUAGES, subtitle_language_label
from app.domain.speed_text import duration_text
from app.i18n import _, ngettext
from app.model_text import localize_model_label
from app.theme import script_fonts, tokens
from app.widgets.notice import notify
from app.widgets.reading_text import ReadingText
from core import hardware, language_models, live_model, model_manager, offline, reread
from core.language_prior import normalize_whisper_language

_slot = Lock()


def busy(app: Any) -> bool:
    for name in ("queue", "download_queue"):
        if any(job.status not in ("finished", "cancelled", "error") for job in getattr(app, name, ())):
            return True
    return bool(getattr(app, "live_session", None) or getattr(app, "_live_startup", None)
                or getattr(app, "model_setup_running", False) or getattr(app, "vc_busy", False)
                or getattr(app, "active_server_jobs", lambda: 0)())


def _wait_message() -> str:
    return _("Please wait for the queue to finish, then try again.")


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
        result.append(Choice(str(current or name), name, dict(config), True))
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
        notify(viewer, _("Select neighbouring lines with valid times, up to five minutes."), "warning")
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
        self.title(_("Read this part again"))
        self.transient(viewer)
        self.bind("<Escape>", lambda e: self.destroy())
        self.columnconfigure((0, 1), weight=1, uniform="side")
        self.rowconfigure(2, weight=1)
        self.model = ttk.Combobox(self, state="disabled", width=28)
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
        self.status = ttk.Label(self, text=_("Checking models…"), wraplength=440)
        self.status.grid(row=3, column=0, columnspan=2, sticky="ew", padx=8)
        bar = ttk.Frame(self)
        bar.grid(row=4, column=0, columnspan=2, sticky="ew", padx=8, pady=8)
        self.start = ttk.Button(bar, text=_("Read again"), command=self.read, state="disabled")
        self.start.pack(side="left")
        self.progress = ttk.Progressbar(bar, mode="indeterminate", length=80)
        self.progress.pack(side="left", padx=8)
        ttk.Button(bar, text=_("Close"), command=self.destroy).pack(side="right")
        self.use = ttk.Button(bar, text=_("Use the new text"), command=self.apply, state="disabled")
        self.use.pack(side="right", padx=8)
        config = dict(viewer._app_config())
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
        ttk.Button(frame, text=_("Play"), command=self.play).pack(side="bottom", pady=4)
        box = ReadingText(frame, wrap="word", height=9, width=31, state="disabled")
        script_fonts.use_text_font(box)
        scroll = ttk.Scrollbar(frame, command=box.yview)
        box.on_scroll = scroll.set
        scroll.pack(side="right", fill="y")
        box.pack(fill="both", expand=True)
        return box

    def fill(self, box: ReadingText, lines: list[str]) -> None:
        box.configure(state="normal")
        box.clear_text()
        for i, text in enumerate(lines):
            if box is self.new:
                muted = not self.preview[i].text
                box.tag_configure(f"line{i}", foreground=tokens.themed(tokens.TEXT_MUTED) if muted else "")
            self.viewer._insert_reading_text(box, text + "\n", f"line{i}", text)
        box.configure(state="disabled")

    def clear(self, event: object = None) -> None:
        self.preview = []
        self.fill(self.new, [])
        self.use.configure(state="disabled")
        self.status.configure(text=self.estimate())

    def estimate(self) -> str:
        choice = self.models[self.model.current()]
        return self.settings.estimate(choice.slug, self.part.end - self.part.start)

    def loaded(self, result: tuple[list[Choice], Defaults]) -> None:
        models, settings = result
        self.models, self.settings = models, settings
        if not models:
            self.status.configure(text=_("No downloaded Whisper model is available."))
            return
        labels = []
        for c in models:
            label = localize_model_label(c.config, c.slug, c.label)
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
            if cancel.is_set():
                self.status.configure(text=_wait_message())
            elif not result:
                self.status.configure(text=_("Could not read this part. Check the recording and model, then try again."))
            else:
                done(result[0])
            if self.models and not self.running:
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
                              " ".join(filter(None, (_("Reading this part…"), self.estimate()))))
        part = self.part
        player = self.viewer._sound or self.sound
        route = player.route if player and player.loaded else None
        request = dict(path=os.path.abspath(route[0] if route else self.source),
                       track=route[1] if route else self.track, indexed=bool(route),
                       offset=part.offset, stop=part.stop, language=lang, model=choice.config["model_path"])

        def work() -> list[reread.Word]:
            if download:
                model_manager.ensure_model(choice.config, cancel_event=self.cancel)
                choice.installed = True
            if not live_model.is_downloaded(choice.config) or not reread.fits(choice.slug):
                raise ValueError
            return reread.run(request, self.cancel)

        self.background(work, self.compared, job=True)

    def compared(self, words: list[reread.Word]) -> None:
        try:
            self.preview = self.part.preview(words)
        except ValueError:
            self.status.configure(text=_("Could not read this part. Check the recording and model, then try again."))
            return
        self.fill(self.new, [line.text or (_("Repeated text") if line.loop else _("Nothing heard"))
                             for line in self.preview])
        kept = sum(not line.text for line in self.preview)
        self.status.configure(text=ngettext("Will keep and mark {n} original line.",
                                            "Will keep and mark {n} original lines.", kept) if kept else "")
        self.use.configure(state="normal")

    def apply(self) -> None:
        v = self.viewer
        try:
            if v.media_path != self.source or (v._ear and v._ear.has_changes()):
                raise ValueError
            revision = self.part.replace(v.segments, self.preview)
        except ValueError:
            self.status.configure(text=_("The transcript changed. Close this window and select the lines again."))
            return
        kept = sum(not line.text for line in self.preview)
        v._apply_edit(revision, _("Read this part again"))
        if v.segments is not revision and revision != v.segments:
            return
        self.destroy()
        if kept:
            notify(v, ngettext("Kept and marked {n} original line.",
                               "Kept and marked {n} original lines.", kept))

    def play(self) -> None:
        v = self.viewer
        if self.listen_timer:
            self.after_cancel(self.listen_timer)
            self.listen_timer = None
        if self.sound and self.sound.is_playing():
            self.sound.pause()
            return
        if v.vlc_player and v.vlc_player.is_playing():
            v._toggle_play()
        if self.sound is None:
            self.sound = viewer_sound.Playback()
            self.sound.open(self.source, self.track, round(self.part.start * 1000))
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
        super().destroy()
