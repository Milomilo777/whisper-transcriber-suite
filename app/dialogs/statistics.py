"""Statistics dialog (Phase 3a).

A read-only summary of the SQLite history. Opened from File → Statistics....
"""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING

from app.dpi import place_over, px
from app.i18n import _, pgettext
from app.theme import fonts
from app.widgets.error_dialog import show_error
from app.widgets.notice import notify
from core import distribution

if TYPE_CHECKING:
    from app.app import App


def _language_name(code: str) -> str:
    """"Persian" for "fa"; the code itself when the app has no name for it."""
    from app.dialogs.quick_start import language_name_for
    from app.domain.languages import subtitle_language_label

    return subtitle_language_label(language_name_for(code)) or code


def show_statistics(app: "App") -> None:
    if not app.history:
        notify(app, _("Statistics are unavailable: history.db could not be opened."), "warning")
        return
    try:
        s = app.history.stats()
    except Exception as e:  # noqa: BLE001
        # A locked / unreadable history.db (I/O error, another process
        # holding the file) would otherwise raise inside the menu callback,
        # which Tk reports only to stderr — the user sees the menu item do
        # nothing at all. Surface it like every other history failure.
        show_error(
            app, _("Statistics"),
            _("Could not read the transcription history."),
            detail=str(e),
        )
        return

    top = tk.Toplevel(app)
    top.title(_("Statistics"))
    top.transient(app)
    top.resizable(False, False)
    top.bind("<Escape>", lambda _e: top.destroy())  # as the close button
    body = ttk.Frame(top, padding=16)
    body.pack(fill="both", expand=True)

    rows = [
        (
            _("Transcriptions"),
            _("{finished} / {total} finished",
              finished=s["transcriptions_finished"], total=s["transcriptions_total"]),
        ),
        (
            _("Total transcription time"),
            _("{minutes} min", minutes=s["transcription_minutes"]),
        ),
        (
            _("Top languages"),
            ", ".join(f"{_language_name(lang)} ({c})" for lang, c in s["top_languages"])
            or pgettext("no languages", "none"),
        ),
    ]
    if not distribution.is_store_build():
        rows.insert(0, (
            _("Downloads"),
            _("{finished} / {total} finished",
              finished=s["downloads_finished"], total=s["downloads_total"]),
        ))
    for i, (label, value) in enumerate(rows):
        ttk.Label(
            body, text=label, font=fonts.font(body, "strong"),
        ).grid(row=i, column=0, sticky="ne", padx=(0, 14), pady=4)
        ttk.Label(
            body, text=value, wraplength=px(280), justify="left",
        ).grid(row=i, column=1, sticky="w", pady=4)

    ttk.Button(body, text=pgettext("button", "Close"), command=top.destroy).grid(
        row=len(rows), column=0, columnspan=2, sticky="e", pady=(14, 0)
    )

    if sys.platform == "win32":
        place_over(top, app)
    else:
        top.update_idletasks()
        try:
            x = app.winfo_rootx() + (app.winfo_width() - top.winfo_width()) // 2
            y = app.winfo_rooty() + (app.winfo_height() - top.winfo_height()) // 2
            top.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        except tk.TclError:
            pass
    try:
        top.grab_set()
    except tk.TclError:
        pass
