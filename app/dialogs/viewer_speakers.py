"""Preview local labels on a saved transcript. Only the viewer commits edits."""
from __future__ import annotations

import logging
import math
import os
import threading
from tkinter import messagebox
from typing import Any

from app.dialogs import viewer_exports, viewer_reread
from app.i18n import _, ngettext
from app.widgets.notice import notify
from core import diarization, distribution, media_audio, segment_ops

_active: tuple[threading.Event, threading.Event] | None = None


def stop_for_exit(timeout: float) -> None:
    if _active:
        cancel, finished = _active
        cancel.set()
        finished.wait(min(timeout, 3.0))


def _stat(path: str) -> tuple[int, ...]:
    st = os.stat(path)
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def add_commands(viewer: Any, menu: Any) -> None:
    if viewer.media_path and not viewer._dirty and not any(c.get("speaker") for c in viewer.segments):
        # The Store edition cannot install the speaker models.
        if not distribution.is_store_build():
            menu.add_command(label=_("Identify speakers…"),
                             command=lambda revision=viewer.segments: start(viewer, revision))
        if viewer.media_path.lower().endswith(".wav"):
            menu.add_command(label=_("Label by microphone channel…"),
                             command=lambda revision=viewer.segments: start(viewer, revision, stereo=True))


def eligible(viewer: Any, revision: list[dict]) -> bool:
    ear = viewer.__dict__.get("_ear")
    if (viewer._closing or viewer._dirty or viewer.segments is not revision
            or viewer._saved_segments is not revision or not revision
            or viewer.__dict__.get("_export_running") or viewer.__dict__.get("_cue_drafts")
            or (ear and ear.has_changes())):
        return False
    last = 0
    for cue in revision:
        a, b = cue.get("start"), cue.get("end")
        words = cue.get("words") or []
        if (not isinstance(a, (int, float)) or not isinstance(b, (int, float))
                or isinstance(a, bool) or isinstance(b, bool)
                or not last <= a < b < math.inf or cue.get("speaker") not in (None, "")
                or cue.get("translation") or not isinstance(words, list)
                or any(not isinstance(w, dict) or w.get("speaker") not in (None, "") for w in words)):
            return False
        last = b
    cleaned = revision.copy()
    segment_ops.discard_stale_split_edges(cleaned)
    return cleaned == revision


def identify(source: str, revision: list[dict], cancel: threading.Event, progress: list[float]) -> list[dict]:
    if len(media_audio.probe_audio_tracks(source)) != 1 or cancel.is_set():
        return []
    status, duration = media_audio.probe_replacement_audio(source, 0)
    if status != "ok" or not duration or not revision[-1]["end"] <= duration < math.inf or cancel.is_set():
        return []
    turns = diarization.diarize(source, cancelled=cancel.is_set,
                                progress_cb=lambda f: progress.__setitem__(0, 100 * f))
    return diarization.assign_speakers_to_segments([c.copy() for c in revision], turns)


def start(viewer: Any, revision: list[dict], *, stereo: bool = False) -> None:
    global _active
    from app.dialogs import transcript_viewer as tv

    title = _("Label by microphone channel…") if stereo else _("Identify speakers…")
    changed = _("The recording or transcript changed.")
    if not eligible(viewer, revision) or not viewer.media_path or not viewer._disk_stamp:
        notify(viewer, _("Use a saved transcript with no speaker labels or translations."), "warning")
        return
    if not stereo and not diarization.is_available():
        notify(viewer, _("Install the speaker models first."), "warning")
        return
    if (viewer._clip_cancel or viewer_reread.busy(viewer.master)
            or not viewer_reread._slot.acquire(blocking=False)):
        notify(viewer, viewer_reread._wait_message(), "warning")
        return

    source, path, stamp = viewer.media_path, viewer.json_path, viewer._disk_stamp
    history = getattr(viewer.master, "history", None)
    cancel = viewer._speaker_cancel = viewer._clip_cancel = threading.Event()
    finished = threading.Event()
    _active = cancel, finished
    progress = [0.0]
    result: list[dict] = []
    identity: tuple | None = None
    verified = False
    error = _("No speaker labels found.")
    names = (_("Left channel"), _("Right channel"))

    def check() -> tuple | None:
        recording = viewer_reread._recording(source)
        run = history.original_recording(source, path) if history else None
        if run and recording and viewer_exports.file_stamp(path) == stamp:
            return run, recording, _stat(source), _stat(path)
        return None

    def current() -> bool:
        return (not cancel.is_set() and viewer._clip_cancel is cancel and viewer._speaker_cancel is cancel
                and viewer.media_path == source and viewer.json_path == path and viewer._disk_stamp == stamp
                and eligible(viewer, revision) and not viewer_reread.busy(viewer.master))

    def work() -> None:
        nonlocal identity, result, error
        try:
            identity = check()
            if not identity:
                error = _("Use the original full recording and its saved transcript.")
                return
            if cancel.is_set():
                return
            if stereo:
                tracks = media_audio.probe_audio_tracks(source, timeout=2)
                if (cancel.is_set() or len(tracks) != 1 or tracks[0].channels != 2
                        or media_audio.audio_delay(source, timeout=2) != 0):
                    error = _("Choose a 16-bit stereo WAV file.")
                    return
                sides = media_audio.channel_sides(source, revision, cancel.is_set)
                if not sides:
                    error = _("Choose a 16-bit stereo WAV file.")
                    return
                result = [dict(c, speaker=names[side]) if side is not None else c
                          for c, side in zip(revision, sides, strict=True)]
            else:
                result = identify(source, revision, cancel, progress)
            if check() != identity:
                result = []
                error = changed
        except Exception:
            logging.getLogger(__name__).warning("Speaker pass failed", exc_info=True)
            result = []
            error = _("Could not identify speakers.")
        finally:
            finished.set()

    def release() -> None:
        global _active
        if not _active or _active[0] is not cancel:
            return
        _active = None
        viewer._speaker_cancel = None
        viewer_reread._slot.release()
        if viewer._clip_cancel is cancel:
            viewer._clip_cancel = None
            if not viewer._closing:
                viewer._clip_row.grid_remove()

    def verify() -> None:
        nonlocal verified
        try:
            verified = identity is not None and check() == identity
        except Exception:
            logging.getLogger(__name__).warning("Recording check failed", exc_info=True)

    def within_budget() -> bool:
        return segment_ops.History._undo_bytes(revision, result) <= tv._UNDO_BUDGET

    def apply() -> None:
        try:
            if (verified and current() and within_budget() and identity
                    and identity[2:] == (_stat(source), _stat(path))):
                viewer._apply_edit(result, title)
            elif not cancel.is_set() and not viewer._closing:
                notify(viewer, changed, "warning")
        except OSError:
            notify(viewer, changed, "warning")
        finally:
            release()

    def preview() -> None:
        scheduled = False
        try:
            if not current():
                return
            updates = [(i, c) for i, c in enumerate(result, 1) if c.get("speaker")]
            if not updates:
                notify(viewer, error, "warning")
                return
            if not within_budget():
                notify(viewer, _("This edit is too large to undo."), "warning")
                return
            question = ngettext("Add speaker labels to {count} line?", "Add speaker labels to {count} lines?",
                                len(updates), count=len(updates))
            if stereo:
                counts = "    ".join(f"{name}  {sum(c['speaker'] == name for _, c in updates)}" for name in names)
                question += "\n" + _("Use only if each speaker has a separate channel.") + "\n" + counts
            sample = "\n".join(f"{i}   {c['speaker']}   {str(c.get('text', ''))[:64]}" for i, c in updates[:3])
            if messagebox.askyesno(title, question + "\n\n" + sample, parent=viewer) and current():
                viewer._run_file_job(verify, "verify-speakers", apply)
                scheduled = True
        finally:
            if not scheduled:
                release()

    try:
        viewer._show_clip_progress(cancel, progress)
        viewer._run_file_job(work, "identify-speakers", preview)
    except (RuntimeError, OSError):
        release()
        notify(viewer, _("Could not identify speakers."), "warning")
