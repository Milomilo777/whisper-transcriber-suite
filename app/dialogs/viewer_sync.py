"""Preview local speech timing without changing the saved transcript."""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from app.i18n import _
from app.widgets.notice import notify
from core import recording_speech as speech, segment_ops, subtitle_sync

_busy = threading.Lock()


def listen(viewer: Any, t: float, current: Callable[[], bool]) -> None:
    if not current() or (viewer._ear and not viewer._ear.leave(t)) or not current():
        return
    viewer._seek_to(t)
    if viewer.vlc_player and not viewer.vlc_player.is_playing():
        viewer._toggle_play()


def preview(viewer: Any, title: str, points: list[float], apply: Callable[[], None],
            current: Callable[[], bool]) -> None:
    dialog = tk.Toplevel(viewer)
    dialog.transient(viewer)
    dialog.title(_("Sync to recorded speech…"))
    ttk.Label(dialog, text=title).pack(padx=12, pady=8)

    for t in points:
        label = _("Listen at {time}", time=f"{int(t)//60}:{int(t)%60:02d}")
        ttk.Button(dialog, text=label, command=lambda at=t: listen(viewer, at, current)).pack(fill="x", padx=12)

    def accept() -> None:
        dialog.destroy()
        apply()

    ttk.Button(dialog, text=_("Apply"), command=accept).pack(side="right", padx=8, pady=8)
    ttk.Button(dialog, text=_("Cancel"), command=dialog.destroy).pack(side="right", pady=8)
    dialog.bind("<Escape>", lambda event: dialog.destroy())
    viewer.wait_window(dialog)


def run(viewer: Any, budget: int) -> None:
    if viewer._closing:
        return
    if viewer._speech_cancel is not None:
        viewer._speech_cancel.set()
        return
    original, path, track = viewer.segments, viewer.media_path, viewer._chosen_audio_track()
    title = _("Sync to recorded speech…")
    if not path or not _busy.acquire(blocking=False):
        notify(viewer, _("Speech timing is inconclusive."), "warning")
        return
    cancel = viewer._speech_cancel = threading.Event()
    menu = viewer._qc_bulk
    menu.entryconfigure(viewer._speech_index, label=_("Cancel"))
    stamp = None
    delay = None
    oversized = False

    def current() -> bool:
        if (viewer._closing or viewer._speech_cancel is not cancel or cancel.is_set()
                or viewer.segments is not original or viewer.media_path != path
                or viewer._chosen_audio_track() != track):
            return False
        try:
            return stamp == speech.stamp(path)
        except (ValueError, OSError):
            return False

    def work() -> None:
        nonlocal stamp, delay, oversized
        try:
            stamp = speech.stamp(path)
            subtitle_sync.snapshot(original)
            oversized = segment_ops.History._undo_bytes(original, [{"text": row.get("text")} for row in original]) > budget
            if not oversized and not cancel.is_set():
                spans, duration = speech.scan(path, track, cancel)
                if not cancel.is_set():
                    delay = speech.match(original, spans, duration)
        except Exception:
            # A failed probe, unavailable detector or incomplete decode has no usable result.
            return

    def done() -> None:
        try:
            if viewer._closing or viewer._speech_cancel is not cancel:
                return
            if cancel.is_set() or viewer.segments is not original:
                return
            if oversized:
                notify(viewer, _("This edit is too large to undo."), "warning")
            elif delay is None:
                notify(viewer, _("Speech timing is inconclusive."), "warning")
            elif current():
                if not delay:
                    notify(viewer, _("Timing already matches."), "info")
                    return
                starts = sorted(row["start"] + delay for row in original)

                def apply() -> None:
                    if current() and delay is not None:
                        viewer._apply_edit(segment_ops.shift(original, delay), title)

                preview(viewer, _("Preview shift of {seconds} s", seconds=f"{delay:+.3f}"),
                        [starts[0], starts[len(starts)//2], starts[-1]], apply, current)
        finally:
            _busy.release()
            if viewer._speech_cancel is cancel:
                viewer._speech_cancel = None
                if not viewer._closing:
                    menu.entryconfigure(viewer._speech_index, label=title)

    viewer._run_file_job(work, "recording-timing", done)
