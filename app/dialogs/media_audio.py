"""Dialogs for local media audio."""
from __future__ import annotations

import logging
import time
import tkinter as tk
from os.path import basename
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Lock, Thread
from tkinter import ttk
from typing import Any

from app import rtl_shaping
from app.dpi import place_over, px
from app.i18n import _, display, ngettext, rtl_shaped
from app.theme.bidi_display import ltr_base
from app.widgets.notice import notify
from app.widgets.platform import pack_dialog_buttons
from core.media_audio import (
    AudioPreparationCancelled, AudioTrack, RepairedAudio, RepairSpaceError,
    default_audio_track, probe_audio_tracks, repair_audio,
)
from core.task import TranscriptionTask

logger = logging.getLogger(__name__)


def playback_requested(viewer: Any) -> bool:
    if viewer.vlc_player.is_playing():
        return True
    if getattr(viewer, "_audio_track_pending", False):
        return not getattr(viewer, "_audio_track_paused", False)
    return getattr(viewer, "_player_state", lambda: "")() in ("Opening", "Buffering")


def pause_transcript_audio(viewer: Any) -> None:
    selecting = getattr(viewer, "_audio_track_pending", False)
    if selecting:
        viewer._audio_track_paused = True
    if not selecting or viewer.vlc_player.is_playing():
        if hasattr(viewer.vlc_player, "set_pause"):
            viewer.vlc_player.set_pause(1)
        else:
            viewer.vlc_player.pause()
    viewer.play_btn.configure(text=_("▶ Play"))


def pause_other_viewers(viewer: Any) -> None:
    from app.dialogs.transcript_viewer import _OPEN_VIEWERS

    for other in list(_OPEN_VIEWERS.values()):
        if other is viewer or other._closing:
            continue
        if reader := other.__dict__.get("_reread"):
            reader.pause()
        if other.vlc_player and playback_requested(other):
            pause_transcript_audio(other)


def play_transcript_audio(viewer: Any) -> None:
    """Select a requested VLC stream while playback is paused at the start."""
    pause_other_viewers(viewer)
    if reader := viewer.__dict__.get("_reread"):
        reader.pause()
    player = viewer.vlc_player
    viewer._load_at_start_time()
    ordinal = getattr(viewer, "_playback_audio_track", None)
    if ordinal is None:
        player.play()
        return
    viewer._audio_track_paused = False
    if getattr(viewer, "_audio_track_pending", False):
        return
    if player.get_state() == viewer.vlc_mod.State.Paused:
        player.set_pause(0)
        return
    if player.is_playing():
        return
    viewer._audio_track_pending = True
    deadline = time.monotonic() + 2
    requested = None
    player.play()

    def select() -> None:
        nonlocal requested
        if viewer._closing or viewer.vlc_player is not player:
            return
        if player.get_state() == viewer.vlc_mod.State.Paused:
            ids = [track_id for track_id, _name in player.audio_get_track_description() or () if track_id >= 0]
            if ordinal < len(ids):
                target = ids[ordinal]
                if player.audio_get_track() == target:
                    viewer._audio_track_pending = False
                    if not viewer._audio_track_paused:
                        player.set_pause(0)
                    return
                if requested != target and player.audio_set_track(target) == 0:
                    requested = target
        if time.monotonic() < deadline:
            viewer.after(25, select)
        else:
            viewer._audio_track_pending = False
            viewer._disable_embedded_playback()
            notify(viewer, _("Embedded playback not available."), "warning")

    select()


def _discard_copy(copy: RepairedAudio) -> None:
    try:
        if copy.unchanged():
            copy.path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not discard repaired audio", exc_info=True)


def choose_queued_audio(master: tk.Tk, task: TranscriptionTask, *, explicit: bool = False) -> bool:
    if task.audio_check is not None:
        tracks = task.audio_check[1]
    elif isinstance(master, tk.Tk):
        tracks = _probe_without_blocking_tk(master, task.file_path)
    else:
        tracks = probe_audio_tracks(task.file_path)
    if tracks is None:
        return False
    if not explicit and len(tracks) < 2:
        return True
    name = basename(task.file_path)
    if not tracks:
        notify(master, _("Cannot open the selected audio track in {name}.", name=name), "warning")
        return False
    if explicit or any(getattr(track, "channels", 0) == 2 for track in tracks):
        task.audio_track = choose_audio_track(master, name, tracks, task=task)
    else:
        task.audio_track = choose_audio_track(master, name, tracks)
    return task.audio_track is not None


def _probe_without_blocking_tk(master: tk.Tk, source: str) -> list[AudioTrack] | None:
    # Every call owns its hidden window, queue and thread, so an Add that arrives inside
    # another probe's nested Tk loop is probed too. ``None`` still means only "the app is
    # closing": answering it for a busy probe silently dropped the second file.
    lifetime = tk.Toplevel(master)
    lifetime.withdraw()
    result: SimpleQueue[list[AudioTrack]] = SimpleQueue()
    tracks: list[AudioTrack] | None = None

    def work() -> None:
        try:
            result.put(probe_audio_tracks(source))
        except Exception:
            result.put([])

    def poll() -> None:
        nonlocal tracks
        try:
            tracks = result.get_nowait()
        except Empty:
            lifetime.after(30, poll)
        else:
            lifetime.destroy()

    try:
        Thread(target=work, daemon=True, name="audio-track-probe").start()
        lifetime.after(0, poll)
        master.wait_window(lifetime)
        return tracks
    except tk.TclError:
        return None


def choose_audio_track(
    master: tk.Tk, name: str, tracks: list[AudioTrack], *, task: TranscriptionTask | None = None,
) -> int | None:
    dialog = tk.Toplevel(master)
    dialog.title(_("Choose audio track"))
    dialog.transient(master)
    dialog.resizable(False, False)
    body = ttk.Frame(dialog, padding=px(16))
    body.pack(fill="both", expand=True)
    ttk.Label(body, text=ltr_base(name), wraplength=px(440)).pack(anchor="w")
    labels = []
    for track in tracks:
        parts = [_("Track {number}", number=track.ordinal + 1)]
        if track.language:
            parts.append(track.language)
        if track.title:
            parts.append(" ".join(track.title.split())[:72])
        if track.channels:
            parts.append(ngettext("{n} channel", "{n} channels", track.channels))
        if track.default:
            parts.append(_("Default"))
        # Translated parts may already be shaped, while metadata is always logical.
        line = rtl_shaping.join(" · ", parts)
        labels.append(display(line) if rtl_shaped() else ltr_base(line))
    choice = ttk.Combobox(body, state="readonly", values=labels, width=52)
    choice.current(default_audio_track(tracks))
    choice.pack(fill="x", pady=(px(8), px(12)))
    selected = None
    split = tk.BooleanVar(dialog, False)
    if task is not None:  # A shared folder decision must never opt in other recordings.
        backend = vars(master).get("app_config", {}).get("transcribe_backend") or "faster_whisper"
        check = ttk.Checkbutton(body, text=_("Transcribe left and right separately"), variable=split)
        check.pack(anchor="w")
        hint = ttk.Label(body, wraplength=px(440))
        hint.pack(anchor="w", pady=(px(4), px(12)))

        def update_choice(_event: Any = None) -> None:
            reason = (_("Separate channels require Faster-Whisper.") if backend != "faster_whisper"
                      else _("Requires stereo.") if tracks[choice.current()].channels != 2 else "")
            check.state(["disabled"] if reason else ["!disabled"])
            if reason:
                split.set(False)
            hint.configure(text=reason or _("For separate microphones."))

        def toggle(_event: Any) -> str:
            check.invoke()
            return "break"

        check.bind("<Return>", toggle)
        choice.bind("<<ComboboxSelected>>", update_choice)
        update_choice()

    def accept() -> None:
        nonlocal selected
        if task is not None:
            update_choice()
            task.separate_channels = split.get()
        selected = tracks[choice.current()].ordinal
        dialog.destroy()

    pack_dialog_buttons(
        ttk.Button(body, text=_("Add to queue"), command=accept, style="Accent.TButton"),
        ttk.Button(body, text=_("Cancel"), command=dialog.destroy),
    )
    dialog.bind("<Escape>", lambda _event: dialog.destroy())
    dialog.bind("<Return>", lambda _event: accept())
    place_over(dialog, master)
    dialog.wait_visibility()
    dialog.grab_set()
    choice.focus_set()
    master.wait_window(dialog)
    return selected


def _duration(seconds: float) -> str:
    minutes, seconds = divmod(round(seconds), 60)
    return f"{minutes}:{seconds:02d}"


def offer_repaired_audio(
    master: tk.Tk, task: TranscriptionTask, folder: Path,
) -> RepairedAudio | None:
    dialog = tk.Toplevel(master)
    dialog.title(_("Repair audio"))
    dialog.transient(master)
    dialog.resizable(False, False)
    body = ttk.Frame(dialog, padding=px(16))
    body.pack(fill="both", expand=True)
    status = tk.StringVar(master=dialog, value=_("Making an audio copy…"))
    ttk.Label(body, textvariable=status, wraplength=px(420)).pack(fill="x", pady=(0, px(12)))
    actions = ttk.Frame(body)
    actions.pack(fill="x")
    cancelled = Event()
    handoff = Lock()
    result: SimpleQueue[RepairedAudio | Exception | None] = SimpleQueue()
    copy: RepairedAudio | None = None
    accepted = False
    busy = True

    def cancel() -> None:
        if busy:
            cancelled.set()
            status.set(_("Cancelling…"))
            dismiss.state(["disabled"])
        else:
            dialog.destroy()

    def retry() -> None:
        nonlocal accepted
        accepted = True
        dialog.destroy()

    dismiss = ttk.Button(actions, text=_("Cancel"), command=cancel)
    dismiss.pack(side="left")
    dialog.protocol("WM_DELETE_WINDOW", cancel)
    dialog.bind("<Escape>", lambda _event: cancel())

    def work() -> None:
        try:
            finished = repair_audio(task.file_path, task.audio_track, folder, cancelled.is_set)
        except Exception as error:
            result.put(error)
            return
        with handoff:
            if cancelled.is_set() and finished is not None:
                _discard_copy(finished)
                finished = None
            result.put(finished)

    def poll() -> None:
        nonlocal busy, copy
        try:
            finished = result.get_nowait()
        except Empty:
            dialog.after(80, poll)
            return
        busy = False
        if isinstance(finished, RepairedAudio):
            copy = finished
        if cancelled.is_set() or isinstance(finished, AudioPreparationCancelled):
            dialog.destroy()
            return
        dismiss.configure(text=_("Close"))
        if isinstance(finished, RepairSpaceError):
            status.set(_("There is not enough disk space for a repaired audio copy."))
        elif isinstance(finished, OSError):
            status.set(_("Could not make an audio copy."))
        elif copy is None:
            status.set(_("No audio could be recovered."))
        else:
            length = _duration(copy.recovered)
            if copy.expected:
                status.set(_("About {recovered} of {expected} is playable. Damaged sections may be silent.",
                             recovered=length, expected=_duration(copy.expected)))
            else:
                status.set(_("About {recovered} is playable. Original duration unknown.", recovered=length))
            ttk.Button(actions, text=_("Try again"), command=retry).pack(side="right")

    place_over(dialog, master)
    dialog.wait_visibility()
    dialog.grab_set()
    thread = Thread(target=work, name="repair-audio", daemon=True)
    try:
        thread.start()
    except (RuntimeError, OSError):
        dialog.destroy()
        notify(master, _("Could not make an audio copy."), "warning")
        return None
    dialog.after(80, poll)
    master.wait_window(dialog)
    with handoff:
        cancelled.set()
        if busy:
            try:
                remaining = result.get_nowait()
            except Empty:
                pass
            else:
                if isinstance(remaining, RepairedAudio):
                    copy = remaining
    if busy:
        thread.join(timeout=4)
    if copy is not None and not accepted:
        _discard_copy(copy)
    return copy if accepted else None


def offer_subtitles(app: Any, task: TranscriptionTask, submit: Any, current: Any) -> None:
    from tkinter import messagebox
    from core import offline
    from core import embedded_subtitles as sub
    from core import picture_subtitles as pic
    from core._threads import safe_thread
    from core.media_audio import repair_identity

    path = Path(task.file_path)
    old = vars(app).get("_subtitle_probe")
    if old is not None:
        old.set()
    identity = task.source_identity
    if ("tk" not in vars(app) or path.suffix.lower() not in sub.FORMATS or task.clip_start is not None
            or task.clip_end is not None or task.resume or not identity or str(path).startswith(("//", "\\\\"))):
        submit()
        return
    stop = Event()
    app._subtitle_probe = stop

    def valid() -> bool:
        try:
            return not app._closing and current() and repair_identity(path) == identity
        except OSError:
            return False

    options: list[sub.Track] = []
    pictures: list[pic.Track] = []

    def finish(files: list[sub.Subtitle]) -> None:
        if stop.is_set():
            return
        stop.set()
        if not valid():
            return
        if not options and not files and not pictures:
            submit()
            return
        dlg = tk.Toplevel(app)
        dlg.transient(app)
        dlg.title(_("This video has subtitles."))
        frame = ttk.Frame(dlg, padding=16)
        frame.pack()

        def name(code: str) -> str:
            from app.domain.languages import SUBTITLE_LANGUAGES, subtitle_language_label
            tag = pic.OCR_LANGUAGES.get(code, code)
            return next((subtitle_language_label(label) for label, tags in SUBTITLE_LANGUAGES
                         if tag in tags.split(",")), code)

        labels = [_("Track {number} · {language} · {codec}", number=t.index,
                    language=t.language or _("Unknown language"), codec=t.codec) for t in options]
        labels.extend(_("Track {number} · {language} · {codec}", number=t.index,
                        language=name(pic.language(t.language)) if t.language not in ("", "und") else _("Unknown language"),
                        codec=_("Picture subtitles") + (" · " + _("Forced subtitles only") if t.forced else ""))
                      for t in pictures)
        first_file = len(labels)
        labels.extend(file.path.name for file in files)
        selector = ttk.Combobox(frame, values=labels, width=42, state="readonly")
        if len(files) <= 1:
            selector.current(0)
        selector.pack(fill="x")
        note = ttk.Label(frame, text=_("SRT keeps text and timing only."), wraplength=px(360))
        note.pack(pady=10)
        settings = ttk.Frame(frame)
        forced = tk.BooleanVar(dlg)
        only = ttk.Checkbutton(settings, text=_("Forced subtitles only"), variable=forced)
        ttk.Label(settings, text=_("Language:")).pack(side="left")
        codes: list[str] = []
        language = ttk.Combobox(settings, width=21, state="readonly")
        language.pack(side="left", padx=8)
        only.pack(side="left")
        cancel = Event()
        dlg.bind("<Destroy>", lambda e: cancel.set() if e.widget is dlg else None)

        def close() -> None:
            cancel.set()
            dlg.destroy()

        def proceed() -> None:
            if str(transcribe["state"]) == "disabled":
                return
            close()
            if valid():
                submit()

        pending: tuple[int, str, int, str] | None = None

        def done(result: str | pic.Result, error: str = "", size: int = 0, folder: str = "") -> None:
            nonlocal pending
            if cancel.is_set():
                return
            if isinstance(result, pic.Result):
                close()
                from app.dialogs.picture_review import open_review
                try:
                    open_review(app, result)
                except Exception:
                    messagebox.showinfo(_("Save subtitles"), "\n".join(map(str, result.paths)), parent=app)
                return
            if result:
                close()
                messagebox.showinfo(_("Save subtitles"), result, parent=app)
                return
            previous = language.current(), forced.get()
            selected()
            if previous[0] >= 0:
                language.current(previous[0])
                forced.set(previous[1])
            note.configure(text=error or _("Could not read this subtitle track."))
            save.configure(state="normal")
            transcribe.configure(state="normal")
            selector.configure(state="readonly")
            if size:
                if offline.is_offline():
                    note.configure(text=_("Not downloaded yet, and Work offline is on: turn it off to download this model."))
                    return
                details = _("PaddleOCR (Apache 2.0)\n{folder}", folder=ltr_base(folder))
                note.configure(text="\n".join(filter(None, (error, details))))
                pending = selector.current(), codes[language.current()], size, folder
                save.configure(text=_("Download reader ({size} MB)", size=size))

        def extract() -> None:
            nonlocal pending
            if cancel.is_set():
                return
            offer, pending = pending, None
            index = selector.current()
            if index < 0:
                return
            if not valid():
                close()
                return
            if index >= first_file:
                from app.dialogs.translate_subtitles import open_translation

                file = files[index - first_file]
                if not file.current():
                    note.configure(text=_("Could not read this subtitle track."))
                    return
                close()
                open_translation(app, str(file.path), current=file.current)
                return
            for widget in (transcribe, save, selector, language, only):
                widget.configure(state="disabled")
            code = codes[language.current()] if language.current() >= 0 else ""
            forced_only = forced.get()
            started = time.monotonic()
            note.configure(text=_("Downloading…") if offer else _("Saving…"))
            last_percent = -1

            def downloaded(count: int, total: int) -> None:
                nonlocal last_percent
                if not total or cancel.is_set():
                    return
                percent = min(100, count * 100 // total)
                if percent > last_percent:
                    last_percent = percent
                    app.post_to_main(lambda: None if cancel.is_set() else
                                     note.configure(text=_("{percent}% done", percent=percent)))

            def progress(count: int, fraction: float) -> None:
                eta = int((time.monotonic() - started) * (1-fraction) / fraction) if 0 < fraction < 1 else 0
                info = f"{count}   {fraction:.0%}   ~{eta//60:02}:{eta%60:02}" if eta else str(count)
                app.post_to_main(lambda: None if cancel.is_set() else note.configure(text=info))

            def worker() -> None:
                result: str | pic.Result = ""
                error = ""
                size, folder = 0, ""
                if offer:
                    if offer[:2] != (index, code):
                        app.post_to_main(lambda: done(""))
                        return
                    try:
                        from core import picture_reader
                        if not offline.is_offline() and not cancel.is_set():
                            picture_reader.install(code, cancel, downloaded)
                            app.post_to_main(extract)
                            return
                    except Exception:
                        pass
                    size, folder = offer[2:]
                    app.post_to_main(lambda: done("", _("Download failed."), size, folder))
                    return
                try:
                    if index < len(options):
                        result = sub.save(path, identity, options[index], cancel)
                    else:
                        result = pic.extract(path, identity, pictures[index-len(options)], cancel,
                                             progress, forced_only, code)
                except pic.MissingOCR:
                    error = _("Install Tesseract with this language to read subtitles offline.")
                    try:
                        from core import picture_reader
                        if mb := picture_reader.download_mb(code):
                            folder = str(picture_reader.model_dir())
                            size, error = mb, ""
                    except Exception:
                        pass
                except pic.NoObjects:
                    error = _("No forced subtitles.") if forced_only else ""
                except Exception:
                    pass
                app.post_to_main(lambda: done(result, error, size, folder))

            try:
                safe_thread(worker, name="save-subtitles", daemon=False)
            except (RuntimeError, OSError):
                if offer:
                    done("", _("Download failed."), offer[2], offer[3])
                else:
                    done("")

        transcribe = ttk.Button(frame, text=_("Transcribe"), command=proceed, default="active")
        transcribe.pack(side="left")
        save = ttk.Button(frame, text=_("Save subtitles"), command=extract)
        save.pack(side="left", padx=8)

        def invoke_save(event: Any) -> str:
            save.invoke()
            return "break"

        save.bind("<Return>", invoke_save)

        def selected(event: Any = None) -> None:
            nonlocal pending
            pending = None
            index = selector.current()
            external = index >= first_file
            picture = len(options) <= index < first_file
            if picture:
                track = pictures[index-len(options)]
                code = pic.language(track.language)
                codes[:] = sorted({code, *pic.OCR_LANGUAGES}, key=name)
                language.configure(values=[name(item) for item in codes], state="readonly")
                language.current(codes.index(code))
                forced.set(track.forced)
                only.configure(state="normal" if not track.forced and track.codec != "dvb_subtitle"
                               else "disabled")
                settings.pack(before=note, pady=(8, 0))
            else:
                settings.pack_forget()
            save.configure(text=_("Translate subtitles…") if external else _("Save subtitles"),
                           state="disabled" if index < 0 else "normal")
            note.configure(text=_("Select a subtitle file.") if index < 0 else
                           "" if external or picture else _("SRT keeps text and timing only."))

        def change_language(event: Any) -> None:
            nonlocal pending
            pending = None
            save.configure(text=_("Save subtitles"))
            note.configure(text="")

        language.bind("<<ComboboxSelected>>", change_language)
        selector.bind("<<ComboboxSelected>>", selected)
        selected()
        ttk.Button(frame, text=_("Cancel"), command=close).pack(side="left")
        dlg.protocol("WM_DELETE_WINDOW", close)
        dlg.bind("<Escape>", lambda e: close())
        transcribe.bind("<Return>", lambda e: proceed())
        if pictures:
            from app import rtl_layout
            rtl_layout.mirror_window(dlg)
        place_over(dlg, app)
        dlg.grab_set()
        transcribe.focus_set()

    def inspect() -> None:
        nonlocal options, pictures
        files = []
        try:
            if stop.is_set() or not sub.local_video_or_subtitle(path):
                app.post_to_main(lambda: finish([]))
                return
            streams = sub.probe(path, stop)["streams"]
            if any(s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
                   for s in streams):
                options = sub.tracks(streams)
                from core.distribution import is_store_build
                pictures = [] if is_store_build() else pic.tracks(streams)
                target = "en" if task.whisper_task == "translate" else task.language
                app.post_to_main(lambda: app.after(1000, lambda: finish([])))
                files = sub.siblings(path, target, stop)
        except Exception:
            pass
        app.post_to_main(lambda: finish(files))

    app.after(1500, lambda: finish([]))
    safe_thread(inspect, name="check-subtitles")
