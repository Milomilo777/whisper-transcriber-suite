"""The type roles of the interface: ``caption``, ``body``, ``strong`` and ``title``.

A widget asks for a role (``fonts.font(widget, "title")``) instead of writing a
``("TkDefaultFont", 14, "bold")`` tuple: Tk reads that name as a family it does not have and draws
Arial, in a size next to, but not equal to, the one the theme uses. Each role is one of sv_ttk's
own named fonts, so it follows the display scale (``script_fonts.scale_theme_fonts``) and the
macOS system font (``system_fonts.apply``) with every other widget. At 100 %: caption 12 px,
body 14 px, strong 14 px semibold, title 20 px semibold.
"""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk
from typing import Literal

Role = Literal["caption", "body", "strong", "title"]

_THEME_FONT: dict[str, str] = {
    "caption": "SunValleyCaptionFont",
    "body": "SunValleyBodyFont",
    "strong": "SunValleyBodyStrongFont",
    "title": "SunValleySubtitleFont",
}
#: Without sv_ttk (a bare Tk window) the roles are point-sized relatives of the default font.
_PLAIN: dict[str, tuple[str, int, str]] = {
    "caption": ("WtsCaptionFont", 9, "normal"),
    "body": ("WtsBodyFont", 10, "normal"),
    "strong": ("WtsStrongFont", 10, "bold"),
    "title": ("WtsTitleFont", 15, "bold"),
}


def _names(widget: tk.Misc) -> set[str]:
    return set(widget.tk.splitlist(widget.tk.call("font", "names")))


def font(widget: tk.Misc, role: Role) -> str:
    """The named Tk font of ``role`` in ``widget``'s interpreter."""
    names = _names(widget)
    if _THEME_FONT[role] in names:
        return _THEME_FONT[role]
    name, size, weight = _PLAIN[role]
    if name not in names:
        family = widget.tk.call("font", "actual", "TkDefaultFont", "-family")
        widget.tk.call("font", "create", name, "-family", family, "-size", size, "-weight", weight)
    return name


def link_font(label: ttk.Label, role: Role) -> None:
    """Give clickable text its role and an underline while it has the keyboard focus (a
    ``ttk.Label`` draws no focus ring). The underlined copy is made afresh each time, so it
    follows a theme font that was changed in the meantime."""
    plain = font(label, role)
    marked = tkfont.Font(root=label)

    def _focus(_event: object) -> None:
        for option in ("family", "size", "weight", "slant"):
            label.tk.call("font", "configure", str(marked), f"-{option}",
                          label.tk.call("font", "configure", plain, f"-{option}"))
        marked.configure(underline=True)
        label.configure(font=marked)

    label.configure(font=plain)
    label.bind("<FocusIn>", _focus, add="+")
    label.bind("<FocusOut>", lambda _e: label.configure(font=plain), add="+")


def embolden_substitutes(root: tk.Misc) -> bool:
    """Make ``strong`` and ``title`` bold where their "Semibold" family is not installed
    (Windows 10, Linux): Tk draws a substitute family in normal weight, so a heading would look
    like body text. True when a font changed; safe to call after every theme switch."""
    names = _names(root)
    changed = False
    for role in ("strong", "title"):
        name = _THEME_FONT[role]
        if name not in names:
            continue
        asked = tkfont.nametofont(name, root=root)
        if asked.actual("family") != asked.cget("family") and asked.cget("weight") != "bold":
            asked.configure(weight="bold")
            changed = True
    return changed
