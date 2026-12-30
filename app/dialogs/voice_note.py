"""The Live action for one stopped take or an existing local recording."""
from __future__ import annotations

import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Callable

from app.i18n import _, pgettext
from app.widgets.error_dialog import show_error
from app.widgets.notice import notify


class VoiceMenu(ttk.Menubutton):
    def __init__(self, parent: tk.Misc, app: Any, language: Callable[[], str | None]):
        super().__init__(parent, text=_("Create voice note"), takefocus=True)
        self.app, self.language = app, language
        self.menu = tk.Menu(self, tearoff=False, postcommand=self._choices)
        self.configure(menu=self.menu)
        self.cancel: threading.Event | None = None
        self.player: Any = None
        self.bind("<Destroy>", self._stop, add="+")
        self.bind("<Return>", lambda e: self.event_generate("<space>"))

    def _stop(self, event: object = None) -> None:
        if self.cancel:
            self.cancel.set()
        if self.player:
            self.player.close()

    def _choices(self) -> None:
        self.menu.delete(0, "end")
        if self.cancel or self.player:
            self.menu.add_command(label=_("Cancel"), command=self._stop)
            return
        take = getattr(self.app, "_live_take", None)
        if take is not None and take.mode != "dual":
            self.menu.add_command(label=pgettext("tab", "Live"), command=lambda: self._choose("live", take))
        self.menu.add_command(label=_("Open file"), command=lambda: self._choose("file"))
        self.menu.add_separator()
        self.menu.add_command(label=_("Retry transcript"), command=lambda: self._choose("retry"))
        self.menu.add_command(label=_("Play recording"), command=lambda: self._choose("play"))

    def _choose(self, action: str, take: Any = None) -> None:
        from .viewer_reread import busy

        if action != "play" and busy(self.app):
            notify(self, _("Wait for the queue to finish, then try again."))
            return
        create = action in ("file", "live")
        source = None
        if take is None:
            selected = filedialog.askopenfilename(
                parent=self.app, filetypes=[(_("Audio"), "*.wav *.mp3")] if create else [(_("Open file"), "*.md")])
            if not selected:
                return
            source = Path(selected)
        if source is None:
            self._destination(action, take, source, None)
        else:
            self._inspect(source, False, lambda stamp: self._destination(action, take, source, stamp))

    def _inspect(self, path: Path, directory: bool, done: Callable[[os.stat_result], None]) -> None:
        """Bind each choice before opening the next dialog, off the Tk thread."""
        from core.voice_note import selection

        cancel = self.cancel = threading.Event()
        results: queue.SimpleQueue[os.stat_result | None] = queue.SimpleQueue()

        def inspect() -> None:
            try:
                results.put(selection(path, directory=directory))
            except (OSError, ValueError):
                results.put(None)

        def poll() -> None:
            try:
                result = results.get_nowait()
            except queue.Empty:
                self.after(40, poll)
                return
            self.cancel = None
            if cancel.is_set() or getattr(self.app, "_closing", False):
                return
            if result is None:
                show_error(self.app, _("Open failed"), _("Check the files and choose a local, unwatched folder."))
            else:
                done(result)

        try:
            threading.Thread(target=inspect, daemon=True, name="voice-selection").start()
        except RuntimeError:
            results.put(None)
        poll()

    def _destination(self, action: str, take: Any, source: Path | None, stamp: os.stat_result | None) -> None:
        if action in ("file", "live"):
            folder = filedialog.askdirectory(parent=self.app, mustexist=True, title=_("Create voice note"))
            if not folder:
                return
            destination = Path(folder)
        else:
            assert source is not None
            destination = source.parent
        self._inspect(destination, True, lambda directory: self._confirm(
            action, take, source, stamp, destination, directory))

    def _confirm(self, action: str, take: Any, source: Path | None, stamp: os.stat_result | None,
                 destination: Path, directory: os.stat_result) -> None:
        if action != "play" and not messagebox.askyesno(
            _("Create voice note"),
            _("Synced folders may share audio and text. Save here?\n\n{folder}", folder=str(destination)),
            parent=self.app, default="no",
        ):
            return
        if take is not None:
            if take is not getattr(self.app, "_live_take", None) or not take.is_idle():
                show_error(self.app, _("File changed"), _("The selected file changed. Choose it again."))
                return
            if take.hold_for_transcription:
                take.note_pending = True
        self._run(source, destination, action, directory, stamp=stamp, take=take)

    def _run(self, source: Path | None, folder: Path, action: str, directory: os.stat_result, *,
             stamp: os.stat_result | None = None, take: Any = None, confirmed: Any = None) -> None:
        from core import voice_note as vn

        app = self.app
        config = dict(app.app_config)
        language = self.language()
        watcher = getattr(app, "_folder_watcher", None)
        watched = [config.get("watched_folder"), watcher.folder if watcher and watcher.is_running() else ""]
        cancel = self.cancel = threading.Event()
        events: queue.SimpleQueue[tuple[str, Any]] = queue.SimpleQueue()
        self.configure(text=_("Saving…") if action != "play" else _("Play recording"))

        def work() -> None:
            note = None
            try:
                if confirmed is not None:
                    confirmed.verify(cancel)
                    note = confirmed
                elif take is not None:
                    saved = take.delivered_files(".wav")
                    path = saved[0] if saved else take.recording_path
                    held = take.delivery_stamps()[path] if saved else take._take_stamps[path]
                    note = vn.create(Path(path), folder, cancel, expected=held, directory=directory, watched=watched)
                    take.note_pending = False
                elif source is not None and action == "file":
                    note = vn.create(source, folder, cancel, expected=stamp, directory=directory, watched=watched)
                else:
                    assert source is not None
                    chosen = vn.open_note(source, cancel)
                    if (stamp is None or not vn._same(stamp, vn.selection(source))
                            or not os.path.samestat(directory, chosen.directory)):
                        raise ValueError
                    note = chosen
                if action == "play":
                    events.put(("play", note.audio))
                    return
                events.put(("ready", note.path))
                output = note.fill(lambda: vn.transcribe(note.audio, config, language, cancel),
                                   cancel, revision=action == "revision")
                events.put(("saved", output if action == "revision" else note.path))
            except InterruptedError:
                events.put(("cancel", None))
            except vn.Occupied:
                events.put(("occupied", note))
            except Exception:
                events.put(("error", note))

        def poll() -> None:
            if getattr(app, "_closing", False):
                self._stop()
                return
            try:
                state, value = events.get_nowait()
            except queue.Empty:
                self.after(120, poll)
                return
            if state == "ready":
                app.log(_("Saved {name}", name=str(value)))
                self.configure(text=_("Transcribing on {device}", device="CPU"))
                self.after(120, poll)
                return
            self.cancel = None
            self.configure(text=_("Create voice note"))
            if state == "saved":
                notify(self, _("Saved {name}", name=str(value)))
                app.log(_("Saved {name}", name=str(value)))
            elif state == "cancel" or cancel.is_set():
                return
            elif state == "play":
                self._play(value)
            elif state == "occupied":
                if messagebox.askyesno(
                    _("Retry transcript"), _("Text exists. Save separately and link manually?"),
                    parent=app, default="no",
                ):
                    self._run(value.path, folder, "revision", directory, confirmed=value)
            elif value is not None:
                if messagebox.askyesno(
                    _("Create voice note"),
                    _("Recording saved. Check free space and the Live model. Retry?\n\n{path}", path=str(value.path)),
                    parent=app, default="no",
                ):
                    self._run(value.path, folder, action if action == "revision" else "retry",
                              directory, confirmed=value)
            else:
                show_error(app, _("Open failed") if action == "play" else _("Could not save the file"),
                           _("Check the files and choose a local, unwatched folder."))

        try:
            threading.Thread(target=work, daemon=True, name="voice-note").start()
        except RuntimeError:
            events.put(("error", None))
        poll()

    def _play(self, path: Path) -> None:
        from core.sound_player import SoundPlayer

        player = self.player = SoundPlayer()
        player.open(str(path), 0)
        player.play()
        self.configure(text=_("Play recording"))

        def tick() -> None:
            if player.is_playing():
                self.after(200, tick)
                return
            error = player.error
            player.close()
            self.player = None
            self.configure(text=_("Create voice note"))
            if error:
                show_error(self.app, _("Play recording"), _("Could not play this recording."))

        tick()
