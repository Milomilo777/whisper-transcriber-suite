"""Short subtitle export and one-revision editing in the transcript viewer."""
from __future__ import annotations

import os
from tkinter import filedialog
from typing import Any

from app.dialogs import viewer_exports
from app.i18n import _, ngettext
from app.widgets.error_dialog import show_error
from app.widgets.notice import notify
from core.paths import save_suggestion
from core import subtitle_split


def run(viewer: Any, language: str | None, *, export: bool = False) -> None:
    if viewer._closing:
        return
    path = ""
    if export:
        stem = os.path.splitext(viewer.json_path)[0]
        path = filedialog.asksaveasfilename(
            parent=viewer, title=_("Short subtitles for video (.srt)"),
            initialdir=os.path.dirname(stem), initialfile=save_suggestion(os.path.basename(stem), ".short.srt"),
            defaultextension=".srt", confirmoverwrite=False,
        )
        if not path:
            return
        if not path.lower().endswith(".srt"):
            path += ".srt"
        if os.path.basename(path).casefold() == (os.path.basename(stem) + ".srt").casefold():
            show_error(viewer, _("Save failed"), _("Choose a new file name to keep the original subtitles."))
            return
    original = viewer.segments
    if not any(str(row.get("text") or "").strip() for row in original):
        notify(viewer, _("The transcript is empty."), "info")
        return
    result: subtitle_split.SplitResult | None = None
    rows: list[dict] = []
    error: Exception | None = None

    def work() -> None:
        nonlocal result, rows, error
        try:
            with viewer_exports.responsive_threads():
                result = subtitle_split.split_long_cues(original, language)
                rows = result.wrapped()
                if export:
                    body = viewer_exports.render_bytes("srt", rows, "")
                    viewer_exports.write_atomically(path, body, create_only=True)
        except Exception as exc:
            error = exc

    def done() -> None:
        parent = viewer.master if viewer._closing else viewer
        if isinstance(error, FileExistsError):
            show_error(parent, _("Save failed"), _("That file already exists. Choose another name."),
                       detail=os.path.basename(path))
            return
        if error or result is None:
            show_error(parent, _("Split long subtitles"), _("Could not split the subtitles. Check the text and times."), detail=str(error))
            return
        if export:
            message = _("Saved {name}", name=os.path.basename(path))
        elif viewer._closing or viewer.segments is not original:
            return
        elif rows == original:
            message = _("No subtitles were changed.")
        else:
            viewer._apply_edit(rows, _("Split long subtitles"))
            message = _("Subtitles updated. Use Undo to restore the previous lines.")
        if result.estimated:
            message += "\n" + _("Some subtitle split times are estimates.")
        if result.skipped:
            message += "\n" + ngettext("Left {n} subtitle unchanged.", "Left {n} subtitles unchanged.",
                                       result.skipped)
        notify(parent, message, "info")

    viewer._run_file_job(work, "short-subtitles", done, path)
