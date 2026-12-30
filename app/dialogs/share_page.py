"""Save a transcript as a shareable interactive web page (one ``.html`` file).

Used by the transcript viewer (its in-memory segments, unsaved edits
included) and by the Last result card (the transcript JSON on disk). The
question window says what the page contains before anything is written, and
offers the footer link as a tick box. The page itself is built by
:mod:`core.writers.html_transcript`.
"""
from __future__ import annotations

import json
import os
import threading
import tkinter as tk
from collections.abc import Callable
from tkinter import filedialog, messagebox, ttk
from typing import Any

from app.dpi import place_over, px
from app.i18n import N_, _, translate
from app.theme import fonts, tokens
from app.widgets.notice import notify
from app.widgets.platform import open_async, pack_dialog_buttons
from core import page_audio
from core.paths import save_suggestion
from core.paths import same_file
from core.task import TranscriptionTask, source_unchanged
from core.writers import html_transcript

#: Button label and window title; shown with translate(BUTTON_TEXT).
BUTTON_TEXT = N_("Save shareable page")

ACTION_SAVE = "save"
ACTION_SAVE_OPEN = "open"


def export_source(path: str | None, *, sample: bool = True) -> TranscriptionTask | None:
    """Bind a viewer to the recording it opened. Sample slow files away from Tk."""
    if not path:
        return None
    from pathlib import Path
    from core.media_audio import repair_identity, start_recording_samples

    task = TranscriptionTask(path)
    try:
        task.source_identity = repair_identity(Path(path))
    except OSError:
        # An unreadable selection must not silently become a different file later.
        task.source_identity = (-1, 0, 0)
    else:
        task.export_digest = ""
        if sample:
            start_recording_samples([task])
    return task


def verify_source(task: TranscriptionTask | None, path: str) -> None:
    if task is None or getattr(task, "source_identity", None) is None:
        return
    from pathlib import Path
    from core.media_audio import _FULL_DIGEST_LIMIT, content_sample, export_digest, repair_identity, selected_digest

    source = Path(path)
    now = repair_identity(source)
    if task.source_identity != now and now[0] > _FULL_DIGEST_LIMIT:
        full = getattr(task, "export_digest", None)
        if not full or selected_digest(source, now, export_digest) != full:
            raise OSError(_("The selected file changed. Choose it again."))
    if (getattr(task, "source_sample", "")
            and getattr(task, "source_digest", "")):
        if getattr(task, "live_marks", None) and task.source_identity != now:
            raise OSError(_("The selected file changed. Choose it again."))
        if (selected_digest(source, now) == task.source_digest
                and selected_digest(source, now, content_sample) == task.source_sample):
            return
    elif source_unchanged(task, path):
        return
    raise OSError(_("The selected file changed. Choose it again."))


def load_transcript(json_path: str) -> list[dict[str, Any]]:
    """The segment dicts of a transcript JSON; ValueError when it is not one."""
    with open(json_path, "r", encoding="utf-8-sig") as f:
        payload = json.load(f)
    if not isinstance(payload, list):
        raise ValueError(_("This file is not a transcript JSON (its root is not a list)."))
    segments = [item for item in payload if isinstance(item, dict)]
    if payload and not segments:
        raise ValueError(_("This JSON list holds no transcript segments."))
    return segments


def load_chapters(json_path: str) -> list[dict[str, Any]]:
    """The ``<name>.chapters.json`` sidecar next to *json_path*; [] when absent or unreadable."""
    path = os.path.splitext(json_path)[0] + ".chapters.json"
    return read_chapter_file(path)


def read_chapter_file(path: str) -> list[dict[str, Any]]:
    """A recording named talk.chapters.wav can own this same JSON name."""
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    rows = [c for c in data if isinstance(c, dict)] if isinstance(data, list) else []
    if any("text" in row and "title" not in row and "segment_start" not in row for row in rows):
        return []
    return rows


def privacy_note(media_path: str | None, embedded: bool = False) -> str:
    """What the page holds and how its audio works, in plain words."""
    note = _(
        "Saves one .html file that opens in any web browser, with no install and no "
        "internet connection. The page contains the full transcript text, the speaker "
        "names and the chapter titles, so share it only with people who may read them."
    )
    if media_path and embedded:
        audio = _(
            "The page includes the whole recording. "
            "Anyone with the page can hear even the parts missing from the transcript."
        )
    elif media_path:
        audio = _(
            "The audio is not copied into the page: it plays "
            "“{file_name}” from where that file is now, and "
            "it records the way there (the folder names between the page and the media). "
            "Keep the page and the media file together (for example in one folder) when "
            "you move or send them.",
            file_name=os.path.basename(media_path),
        )
    else:
        audio = _("No media file was found for this transcript, so the page has no player.")
    return note + "\n\n" + audio  # two whole paragraphs


def ask_options(
    master: tk.Misc, *, media_path: str | None, segments: list[dict],
) -> tuple[str, bool, bool] | None:
    """Modal question: (action, footer, embed sound) or None when cancelled."""
    dialog = tk.Toplevel(master)
    dialog.title(translate(BUTTON_TEXT))
    dialog.transient(master)  # type: ignore[arg-type]
    dialog.resizable(False, False)
    result: dict[str, Any] = {"action": None}
    footer = tk.BooleanVar(master=dialog, value=True)
    embedded = tk.BooleanVar(master=dialog, value=False)

    def pick(action: str | None) -> None:
        result["action"] = action
        dialog.destroy()

    body = ttk.Frame(dialog, padding=16)
    body.pack(fill="both", expand=True)
    ttk.Label(
        body, text=_("Save the transcript as a web page you can share"),
        font=fonts.font(body, "strong"),
    ).pack(anchor="w")
    note = ttk.Label(
        body, foreground=tokens.themed(tokens.TEXT_MUTED),
        wraplength=px(460), justify="left",
    )

    def describe() -> None:
        note.configure(text=privacy_note(media_path, embedded.get()))

    if media_path:
        # A partial transcript can end hours before the recording. Wait for
        # an independent duration before opting anyone into sending sound.
        tick = ttk.Checkbutton(body, text=_("Include sound in the page"), state="disabled",
                               variable=embedded, command=describe)
        tick.pack(anchor="w", pady=(8, 0))
        size = 0
        known = False

        def estimate(source: str) -> None:
            nonlocal size, known
            seconds = page_audio.recording_seconds(source)
            known = page_audio.covers_recording(segments, seconds)
            markup = 12000 + sum(
                170 + len(str(s.get("text", "")).encode("utf8", "replace"))
                + (60 * len(s["words"]) if isinstance(s.get("words"), list) else 0)
                for s in segments if isinstance(s, dict)
            )
            size = page_audio.estimate_bytes(max(seconds, page_audio.duration(segments)), markup)

        def show_size(*, initial: bool = False) -> None:
            if probe.is_alive():
                dialog.after(30, show_size)
                return
            if size:
                tick.configure(text=_("Include sound in the page (about {size} MB)",
                                      size=f"{max(0.1, size / 1_000_000):.1f}"))
            if size > page_audio.MAX_BYTES:
                limit = ttk.Label(body, text=_("Pages with sound can be up to 200 MB."),
                                  foreground=tokens.themed(tokens.TEXT_MUTED))
                limit.pack(anchor="w", after=tick)
            else:
                tick.state(["!disabled"])
                # Once the dialog is shown, only the user may opt into sending
                # the recording, even if the estimate arrives during a click.
                if initial:
                    embedded.set(known and 0 < size <= page_audio.DEFAULT_BYTES)
                    describe()

        probe = threading.Thread(target=estimate, args=(media_path,), daemon=True)
        probe.start()
    describe()
    note.pack(anchor="w", pady=(6, 10))
    ttk.Checkbutton(
        # FOOTER_TEXT is what the page itself shows; it stays as core/ writes it.
        body, text=_("Add a “{footer}” link at the bottom", footer=html_transcript.FOOTER_TEXT),
        variable=footer,
    ).pack(anchor="w")
    actions = ttk.Frame(body)
    actions.pack(fill="x", pady=(12, 0))
    pack_dialog_buttons(
        ttk.Button(
            actions, text=_("Save and open in browser"), style="Accent.TButton",
            command=lambda: pick(ACTION_SAVE_OPEN),
        ),
        ttk.Button(actions, text=_("Save…"), command=lambda: pick(ACTION_SAVE)),
        ttk.Button(actions, text=_("Cancel"), command=lambda: pick(None)),
    )
    dialog.protocol("WM_DELETE_WINDOW", lambda: pick(None))
    dialog.bind("<Escape>", lambda _e: pick(None))
    if media_path:
        show_size(initial=True)
    place_over(dialog, master)
    dialog.update_idletasks()
    try:
        dialog.grab_set()
    except tk.TclError:
        pass  # headless test runs cannot always grab
    master.wait_window(dialog)
    if result["action"] is None:
        return None
    return result["action"], bool(footer.get()), bool(embedded.get())


def _save_with_sound(master: tk.Misc, save: Callable[..., str]) -> bool:
    """Keep Tk responsive while the worker prepares, encodes and installs the page."""
    from core.burn_subs import BurnCancelled

    window = tk.Toplevel(master)
    window.title(translate(BUTTON_TEXT))
    window.transient(master)  # type: ignore[arg-type]
    frame = ttk.Frame(window, padding=16)
    frame.pack(fill="both", expand=True)
    label = ttk.Label(frame, text=_("Preparing audio…"), wraplength=px(360))
    label.pack(anchor="w")
    bar = ttk.Progressbar(frame, length=px(360), mode="indeterminate")
    bar.pack(fill="x", pady=10)
    bar.start()
    cancelled = threading.Event()
    progress = 0.0
    saved = False
    error: Exception | None = None

    def report(value: float) -> None:
        nonlocal progress
        progress = value

    def work(audio: str) -> None:
        nonlocal saved, error
        try:
            save(audio=audio, cancel_check=cancelled.is_set, progress_cb=report)
            saved = True
        except Exception as exc:
            error = exc

    def cancel() -> None:
        cancelled.set()
        if worker.is_alive():
            stop.state(["disabled"])
        else:
            window.destroy()

    def poll() -> None:
        if worker.is_alive():
            if progress > 0:
                bar.stop()
                bar.configure(mode="determinate", value=progress)
            window.after(60, poll)
        elif saved or cancelled.is_set() or isinstance(error, BurnCancelled):
            window.destroy()
        elif isinstance(error, FileExistsError) or fallback.winfo_manager():
            window.destroy()
            messagebox.showerror(translate(BUTTON_TEXT), _("Could not save the page:\n{error}", error=error),
                                 parent=master)  # type: ignore[arg-type]
        else:
            bar.stop()
            bar.pack_forget()
            label.configure(text=_("Could not include the recording. You can save the page without sound."))
            fallback.pack(side="left", pady=(12, 0))

    def without_sound() -> None:
        nonlocal worker, error
        fallback.state(["disabled"])
        error = None
        worker = threading.Thread(target=work, args=("none",), daemon=True)
        worker.start()
        window.after(60, poll)

    fallback = ttk.Button(frame, text=_("Save without sound"), command=without_sound)
    stop = ttk.Button(frame, text=_("Cancel"), command=cancel)
    stop.pack(side="right", pady=(12, 0))
    window.protocol("WM_DELETE_WINDOW", cancel)
    window.bind("<Escape>", lambda _e: cancel())
    window.bind("<Destroy>", lambda _e: cancelled.set())
    place_over(window, master)
    window.update_idletasks()
    try:
        window.grab_set()
    except tk.TclError:
        pass
    worker = threading.Thread(target=work, args=("embedded",), daemon=True)
    worker.start()
    window.after(60, poll)
    master.wait_window(window)
    return saved


def open_in_browser(path: str, master: "tk.Misc") -> None:
    """Open the saved page with the system's default handler for .html files.

    Does not make the window wait for the opener; a failure is shown when it comes.
    """
    def done(error: BaseException | None) -> None:
        if error is not None:
            messagebox.showerror(translate(BUTTON_TEXT),
                                 _("The page was saved to\n{path}\n"
                                   "but could not be opened:\n{error}", path=path, error=error),
                                 parent=master)  # type: ignore[arg-type]

    open_async(path, master, done)


def save_shareable_page(
    master: "tk.Misc",
    *,
    segments: list[dict[str, Any]],
    media_path: str | None,
    json_path: str,
    chapters: list[dict[str, Any]] | None = None,
    language: str | None = None,
    original_media: str | None = None,
    recording: TranscriptionTask | None = None,
) -> str | None:
    """Ask, pick the file name, write the page; the saved path or None."""
    media = media_path if media_path and os.path.isfile(media_path) else None
    if not any(isinstance(s, dict) and str(s.get("text") or "").strip() for s in segments):
        messagebox.showinfo(translate(BUTTON_TEXT), _("This transcript has no text to put on a page."),
                            parent=master)  # type: ignore[arg-type]
        return None
    if recording is None:
        recording = export_source(media)
    answer = ask_options(master, media_path=media, segments=segments)
    if answer is None:
        return None
    action, footer, *sound = answer
    embed = bool(sound and sound[0])
    folder = os.path.dirname(os.path.abspath(json_path))
    stem = os.path.splitext(os.path.basename(json_path))[0]
    path = filedialog.asksaveasfilename(
        parent=master,  # type: ignore[arg-type]
        title=translate(BUTTON_TEXT),
        initialdir=folder,
        initialfile=save_suggestion(stem, ".html"),
        defaultextension=".html",
        filetypes=[(_("Web page"), "*.html"), (_("All files"), "*.*")],
    )
    if not path:
        return None
    # The chooser confirmed this version only, including for a later fallback.
    try:
        confirmed = os.lstat(path)
    except OSError:
        confirmed = None  # Unconfirmed paths must still be created exclusively.
    # "All files" lets any name through: never replace the transcript or the media.
    # Ask the filesystem (os.path.normcase folds no case on macOS, whose volumes do).
    if any(same_file(path, p, protect_existing=True) for p in (json_path, media, original_media) if p):
        messagebox.showerror(translate(BUTTON_TEXT), _("Choose another file name: this one is the "
                                                     "transcript or media file itself."),
                             parent=master)  # type: ignore[arg-type]
        return None
    if embed and not os.path.isdir(os.path.dirname(os.path.abspath(path))):
        messagebox.showerror(translate(BUTTON_TEXT), _("Choose a new file name in an existing folder."),
                             parent=master)  # type: ignore[arg-type]
        return None

    def save(**options: Any) -> str:
        if options.get("audio") == "embedded":
            options["verify_source"] = lambda: verify_source(recording, media or "")
        return html_transcript.write_page(
            segments, media or "", out_path=path, chapters=chapters, language=language,
            footer=footer, title=os.path.splitext(os.path.basename(path))[0],
            create_only=confirmed is None, confirmed=confirmed, **options,
        )

    try:
        if embed:
            if not _save_with_sound(master, save):
                return None
            notify(master, _("Saved {name}", name=os.path.basename(path)), "success")
        else:
            save()
    except OSError as e:
        messagebox.showerror(translate(BUTTON_TEXT), _("Could not save the page:\n{error}", error=e),
                             parent=master)  # type: ignore[arg-type]
        return None
    # Only a web page is handed to the system opener: "All files" lets the user type
    # any name, and opening a .bat or .hta would run it.
    if action == ACTION_SAVE_OPEN and path.lower().endswith((".html", ".htm")):
        open_in_browser(path, master)
    return path
