"""Platform-aware keyboard shortcuts: one place for the label AND the Tk binding.

Windows and Linux use Ctrl; macOS uses the Command key (shown as the command
symbol in buttons, and as a native right-aligned accelerator in menus). Every
user-visible shortcut hint and its key binding come from here so a label can
never promise a key that is not bound, and the Windows output stays unchanged.

``key`` is a Tk keysym stem: a single letter ("o") or a name ("Return").
"""
from __future__ import annotations

import sys
import tkinter as tk
from typing import Any, Callable

from app.i18n import _

# Built from a code point so no invisible character lives in the source.
_COMMAND_SYMBOL = chr(0x2318)


def is_mac() -> bool:
    """True on macOS (``sys.platform == "darwin"``, Tk windowing system aqua)."""
    return sys.platform == "darwin"


def _key_name(key: str) -> str:
    if len(key) == 1:
        return key.upper()
    if key == "Return" and not is_mac():
        return "Enter"  # the label Windows/Linux users know; Tk's keysym is Return
    return key


def accel_text(key: str, *, plain: bool = False) -> str:
    """The shortcut as shown in text: ``Ctrl+O``, or the command symbol plus O on macOS.

    ``plain`` forces the spelled-out ``Cmd+O`` form on macOS for places where a
    symbol would be unclear.
    """
    name = _key_name(key)
    if is_mac():
        return f"Cmd+{name}" if plain else f"{_COMMAND_SYMBOL}{name}"
    return f"Ctrl+{name}"


def bind_sequences(key: str) -> list[str]:
    """Tk event sequences for the shortcut: ``<Control-o>`` / ``<Command-o>``.

    A single letter gets both cases so Caps Lock does not break it.
    """
    mod = "Command" if is_mac() else "Control"
    if len(key) == 1:
        return [f"<{mod}-{key.lower()}>", f"<{mod}-{key.upper()}>"]
    return [f"<{mod}-{key}>"]


def select_all_with_ctrl_a(root: tk.Misc) -> None:
    """On Linux, Ctrl+A selects everything in a field or a list, and a paste takes the place of what is
    selected, as on Windows.

    Tk follows Emacs on X11: Ctrl+A goes to the start of the line, and its plain Text and Entry
    boxes paste beside the selection, so "select all, paste" left the old text there. Home, Ctrl+/
    and every other key keep their meaning.
    """
    if sys.platform in ("win32", "darwin"):
        return
    keys = ("<Control-Key-a>", "<Control-Lock-Key-A>")
    root.event_delete("<<LineStart>>", *keys)
    root.event_add("<<SelectAll>>", *keys)
    for name in ("Text", "Entry"):
        own = root.tk.call("bind", name, "<<Paste>>")
        root.tk.call("bind", name, "<<Paste>>",
                     "if {![catch {::tk::GetSelection %W CLIPBOARD}]} {catch {%W delete sel.first sel.last}}\n"
                     f"{own}")


def bind_shortcut(widget: tk.Misc, key: str, func: Callable[[], Any]) -> None:
    """Bind the platform's shortcut for ``key`` on ``widget`` to ``func()``."""
    windows = sys.platform == "win32" and not is_mac()

    def invoke(event: tk.Event) -> Any:
        # Windows Tk uses bit 17 for Alt (including AltGr), Mod1 for NumLock.
        if windows and isinstance(event.state, int) and event.state & 0x20000:
            return None
        return func()

    for seq in bind_sequences(key):
        widget.bind(seq, invoke)

    if not windows or len(key) != 1 or not key.isascii() or not key.isalpha():
        return

    # Tk picks the most specific sequence per bind tag. Share one fallback
    # per window so rebinding a letter replaces its previous action too.
    actions: dict[int, Callable[[tk.Event], Any]] = widget.__dict__.setdefault("_shortcut_actions", {})
    if not actions:
        def fallback(event: tk.Event) -> Any:
            symbol = event.keysym
            if len(symbol) == 1 and symbol.isascii() and symbol.isalpha():
                return None  # Respect the layout even for unbound Latin letters.
            action = actions.get(event.keycode) if isinstance(event.keycode, int) else None
            return action(event) if action else None

        widget.bind("<Control-KeyPress>", fallback, add="+")
    actions[ord(key.upper())] = invoke


def bind_shift_shortcut(widget: tk.Misc, key: str, func: Callable[[], Any]) -> None:
    """Bind Ctrl+Shift+letter (Cmd+Shift+letter on macOS).

    Without it the capital of :func:`bind_shortcut`, meant for Caps Lock, answers with Shift too."""
    for seq in bind_sequences(key):
        widget.bind(seq.replace("-", "-Shift-", 1), lambda _event: func())


def menu_accelerator(key: str) -> str:
    """The ``accelerator`` of a menu item: Tk on macOS draws the symbol itself, from the word."""
    return f"Command-{_key_name(key)}" if is_mac() else accel_text(key)


def menu_item(text: str, key: str, *, gap: int = 0) -> dict[str, Any]:
    """``add_command`` keyword arguments for a menu item with a shortcut.

    Windows/Linux keep the label-with-padding form (``text`` + ``gap`` spaces +
    ``Ctrl+O``). macOS uses Tk's ``accelerator`` option, which Tk draws as the
    native right-aligned command-key hint.
    """
    if is_mac():
        return {"label": text, "accelerator": menu_accelerator(key)}
    return {"label": f"{text}{' ' * gap}{accel_text(key)}"}


def quit_label() -> str:
    """``Quit`` on macOS, ``Exit`` elsewhere, in the interface language (the File menu's
    ``_("Exit")`` is the same message)."""
    return _("Quit") if is_mac() else _("Exit")
