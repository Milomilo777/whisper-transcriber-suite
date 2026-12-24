"""The Text widget with the full log, behind "Show details" (app.widgets.status_bar)."""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk

from app.domain.log_line import LogLine, reads_like_error
from app.i18n import _, pgettext, plain
from app.theme import tokens
from app.widgets.reading_text import copy_the_text

# Two colour schemes so the log feed matches the app's own Light/Dark
# toggle instead of always being a fixed black/lime terminal regardless
# of theme — sv_ttk restyles every ttk widget automatically, but a plain
# tk.Text is outside its reach and needs its own colours applied here.
_DARK = {"bg": tokens.DARK["console_bg"], "fg": tokens.DARK["console_fg"],
         "error_fg": tokens.DARK["console_error_fg"]}
_LIGHT = {"bg": tokens.LIGHT["console_bg"], "fg": tokens.LIGHT["console_fg"],
          "error_fg": tokens.LIGHT["console_error_fg"]}


def build_console(parent: tk.Misc, height: int = 8, theme: str = "dark") -> tk.Text:
    """Create the console Text widget (the user-facing log feed).

    Gets its own right-click menu — Copy (selection), Copy all (the whole
    log in one click), and Clear — so the green output is copyable even
    when the widget is read-only and regardless of keyboard layout. This
    instance binding takes precedence over the app-wide Text menu.
    """
    txt = tk.Text(parent, height=height, state="disabled")  # to read, not to type in
    # A disabled Text takes no focus on a click on macOS, and Copy needs the focus.
    txt.bind("<Button-1>", lambda _e: txt.focus_set(), add="+")
    scroll = ttk.Scrollbar(parent, orient="vertical", command=txt.yview)
    txt.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    txt.pack(fill="x")
    apply_console_theme(txt, theme)
    _attach_context_menu(txt)
    copy_the_text(txt)
    return txt


def apply_console_theme(txt: tk.Text, theme_name: str) -> None:
    """Recolour the console to match the app's Light/Dark setting.

    Called once at startup (with the resolved theme) and again from
    App.apply_theme() whenever the user switches Light/Dark/System.
    """
    colours = _LIGHT if theme_name == "light" else _DARK
    try:
        txt.configure(
            bg=colours["bg"], fg=colours["fg"], insertbackground=colours["fg"],
        )
        txt.tag_configure("error", foreground=colours["error_fg"])
    except tk.TclError:
        pass


def insert_log_line(txt: tk.Text, msg: str) -> None:
    """Append msg + a newline, highlighting failures in red.

    A message its call site marked as a problem, or one that reads like a
    failure (``reads_like_error``): most call sites pass plain strings.
    """
    problem = isinstance(msg, LogLine) and msg.kind == "problem"
    shown = msg.shown if isinstance(msg, LogLine) else msg
    state = str(txt.cget("state"))
    txt.configure(state="normal")
    txt.insert("end", shown + "\n", ("error",) if problem or reads_like_error(shown) else ())
    txt.configure({"state": state})
    txt.see("end")


def _copy_selection(txt: tk.Text) -> None:
    # <<Copy>> is unreliable on a disabled Text widget on some platforms;
    # flip to normal for the copy, then restore whatever state it had.
    try:
        state = str(txt.cget("state"))
        txt.configure(state="normal")
        txt.event_generate("<<Copy>>")
        txt.configure(state=state)  # type: ignore[arg-type]
    except tk.TclError:
        pass


def _copy_all(txt: tk.Text) -> None:
    try:
        data = txt.get("1.0", "end-1c")
        if data:
            txt.clipboard_clear()
            txt.clipboard_append(plain(data))
    except tk.TclError:
        pass


def _clear(txt: tk.Text) -> None:
    # Flip to normal to clear, then restore the PREVIOUS state. Skipping
    # the restore (or restoring the wrong value) leaves the log
    # permanently editable -- the documented past bug this guards.
    try:
        state = str(txt.cget("state"))
        txt.configure(state="normal")
        txt.delete("1.0", "end")
        txt.configure(state=state)  # type: ignore[arg-type]
    except tk.TclError:
        pass


def _popup_console_menu(menu: tk.Menu, event: tk.Event) -> str:
    """Post *menu* at the event's pointer position. Returns "break" so the
    app-wide Text menu does not also open."""
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        try:
            menu.grab_release()
        except tk.TclError:
            pass
    return "break"


def _attach_context_menu(txt: tk.Text) -> None:
    # ONE Menu per console for the widget's lifetime. Building a fresh
    # Menu inside the click handler leaked a Tk widget per right-click:
    # Tk only destroys it with its parent, so a long session slowly
    # accumulated orphaned menu widgets under the log.
    menu = tk.Menu(txt, tearoff=0)
    menu.add_command(label=_("Copy"), command=lambda: _copy_selection(txt))
    menu.add_command(label=_("Copy all"), command=lambda: _copy_all(txt))
    menu.add_separator()
    menu.add_command(label=pgettext("log menu", "Clear"), command=lambda: _clear(txt))

    def _popup(event: tk.Event) -> str:
        return _popup_console_menu(menu, event)

    txt.bind("<Button-3>", _popup)
    if sys.platform == "darwin":
        # macOS Tk reports right-click as Button-2 (Button-3 is the
        # middle/third button there, which mac mice/trackpads rarely
        # generate). Bind both so the context menu opens either way.
        txt.bind("<Button-2>", _popup)
