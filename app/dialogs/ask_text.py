"""Ask for one short text in a themed window (tkinter's ``simpledialog`` ignores the theme)."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from app.dpi import place_over, px
from app.i18n import _
from app.widgets.grab import take_grab_over
from app.widgets.platform import pack_dialog_buttons


def ask_text(parent: tk.Tk | tk.Toplevel, title: str, prompt: str, *, initial: str = "",
             private: bool = False) -> str | None:
    """The typed text, or ``None`` when the window was cancelled."""
    answer: list[str] = []
    dialog = tk.Toplevel(parent)
    dialog.title(title)
    dialog.transient(parent)
    dialog.resizable(False, False)
    body = ttk.Frame(dialog, padding=16)
    body.pack(fill="both", expand=True)
    ttk.Label(body, text=prompt, wraplength=px(360), justify="left").pack(anchor="w")
    text = tk.StringVar(dialog, value=initial)
    entry = ttk.Entry(body, textvariable=text, width=40)
    if private:
        entry.configure(show="*", exportselection=False)
    entry.pack(fill="x", pady=(8, 14))

    def accept(_event: object = None) -> None:
        answer.append(text.get())
        dialog.destroy()

    buttons = ttk.Frame(body)
    buttons.pack(fill="x")
    pack_dialog_buttons(
        ttk.Button(buttons, text=_("OK"), command=accept, style="Accent.TButton"),
        ttk.Button(buttons, text=_("Cancel"), command=dialog.destroy),
    )
    entry.bind("<Return>", accept)
    entry.bind("<KP_Enter>", accept)
    dialog.bind("<Escape>", lambda _event: dialog.destroy())
    place_over(dialog, parent)
    take_grab_over(parent, dialog)
    entry.select_range(0, "end")
    entry.focus_set()
    parent.wait_window(dialog)
    return answer[0] if answer else None
