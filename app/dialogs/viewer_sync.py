"""Preview local speech timing without changing the saved transcript."""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from app.dialogs.media_audio import playback_requested
from app.i18n import _
from app.widgets.notice import notify
from core import recording_speech as speech, segment_ops, subtitle_sync

_busy = threading.Lock()


def description(result: subtitle_sync.Fit, rows: list[dict]) -> str:
    if result.ratio == 1:
        return _("Preview shift of {seconds} s", seconds=f"{result.delay:+.3f}")
    ratio, start, end = result.description(max(row["end"] for row in rows))
    return _("Speed factor {ratio}. Shift at start {start} s, at end {end} s.",
             ratio=ratio, start=start, end=end)


def listen(viewer: Any, t: float, current: Callable[[], bool]) -> None:
    if not current() or (viewer._ear and not viewer._ear.leave(t)) or not current():
        return
    viewer._seek_to(t)
    if viewer.vlc_player and not playback_requested(viewer):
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
    cancel = ttk.Button(dialog, text=_("Cancel"), command=dialog.destroy)
    cancel.pack(side="right", pady=8)
    dialog.bind("<Escape>", lambda event: dialog.destroy())
    # The background scan can finish after the user has moved to another window.
    from app.dialogs.transcript_viewer import _focus_on_open
    # Tk's own popups need not have Python widgets for focus_get().
    prior = viewer.tk.call("focus")
    if prior and str(viewer.tk.call("winfo", "toplevel", prior)) == str(viewer):
        _focus_on_open(dialog, cancel)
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
        notify(viewer, _("Could not match the timing to the speech. Nothing changed."), "warning")
        return
    cancel = viewer._speech_cancel = threading.Event()
    menu = viewer._qc_bulk
    menu.entryconfigure(viewer._speech_index, label=_("Cancel"))
    stamp = None
    result: subtitle_sync.Fit | None = None
    updated = None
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
        nonlocal stamp, result, oversized, updated
        try:
            stamp = speech.stamp(path)
            subtitle_sync.snapshot(original)
            oversized = segment_ops.History._undo_bytes(original, [{"text": row.get("text")} for row in original]) > budget
            if not oversized and not cancel.is_set():
                spans, duration = speech.scan(path, track, cancel)
                if not cancel.is_set():
                    result = speech.match(original, spans, duration, cancel.is_set)
                    if result and result.ratio != 1:
                        updated = result.apply(original)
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
            elif result is None or (result.ratio != 1 and updated is None):
                notify(viewer, _("Could not match the timing to the speech. Nothing changed."), "warning")
            elif current():
                if result == (1, 0):
                    notify(viewer, _("Timing already matches."), "info")
                    return
                starts = sorted(row["start"] * result.ratio + result.delay for row in original)

                def apply() -> None:
                    if current() and result is not None:
                        viewer._apply_edit(updated or result.apply(original), title)

                preview(viewer, description(result, original),
                        [starts[0], starts[len(starts)//2], starts[-1]], apply, current)
        finally:
            _busy.release()
            if viewer._speech_cancel is cancel:
                viewer._speech_cancel = None
                if not viewer._closing:
                    menu.entryconfigure(viewer._speech_index, label=title)

    viewer._run_file_job(work, "recording-timing", done)
