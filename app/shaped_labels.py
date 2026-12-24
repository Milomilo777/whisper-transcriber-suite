"""The rows of wrapped labels in a right-to-left interface where Tk cannot order the text (Linux).

``_()`` returns such a text as one line in visual order. Tk wraps it from the left, which puts the
end of the sentence on the first row. While a shaped interface is in use, every label with a
``wraplength`` is therefore given its rows (:func:`app.rtl_shaping.wrapped`), made again when its
text, its variable or its width changes. The program sees none of this: ``cget`` answers with what
it set. A label without a ``wraplength`` or without a right-to-left letter is left alone, and on
Windows, macOS and in any other language nothing here is installed.
"""
from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from functools import lru_cache
from tkinter import commondialog, messagebox, ttk
from typing import Any

from app import rtl_shaping

_STATE = "_wts_given"  # on a label: what the program set
_LOOKS = frozenset({"text", "textvariable", "wraplength", "font", "style"})
_undo: list[Callable[[], None]] = []


class _Given:
    def __init__(self) -> None:
        self.text = ""
        self.variable = ""  # its name; "" for a label with a fixed text
        self.command = ""  # called when the variable changes


def _rows(widget: tk.Misc, text: str, font: str, room: int) -> str:
    logical = rtl_shaping.logical(text)
    if room <= 0 or not rtl_shaping.has_rtl_letter(logical):
        return text

    @lru_cache(None)
    def measure(part: str) -> int:
        return int(widget.tk.call("font", "measure", font, "-displayof", str(widget), part))

    # A name beside an English sentence was shaped from left to right, everything else is Persian or Arabic.
    line = str(rtl_shaping.visual(logical, "R", logical_input=True))
    named = text != line and text == str(rtl_shaping.visual(logical, "L", logical_input=True))
    return rtl_shaping.wrapped(logical, "L" if named else "R", measure, room)


def _fit(label: Any, plain_configure: Callable[..., Any], plain_cget: Callable[..., Any]) -> None:
    given: _Given = getattr(label, _STATE)
    font = str(plain_cget(label, "font"))
    if not font:
        font = str(ttk.Style(label).lookup(str(plain_cget(label, "style")) or "TLabel", "font") or "TkDefaultFont")
    room = int(float(str(plain_cget(label, "wraplength")) or 0))
    text = str(label.tk.globalgetvar(given.variable)) if given.variable else given.text
    shown = _rows(label, text, font, room)
    if given.variable:
        label.tk.globalsetvar(_own_variable(label), shown)
    elif str(plain_cget(label, "text")) != shown:
        plain_configure(label, {"text": shown})


def _own_variable(label: Any) -> str:
    return f"wts_rows{label}"


def _wrap_class(kind: Any) -> Callable[[], None]:
    plain_init, plain_configure, plain_cget = kind.__init__, kind.configure, kind.cget

    def follow(label: Any, options: dict[str, Any]) -> None:
        """The program has set *options*."""
        given: _Given | None = getattr(label, _STATE, None)
        if given is None:
            if not float(str(plain_cget(label, "wraplength")) or 0):
                return  # it does not wrap
            given = _Given()
            setattr(label, _STATE, given)
            options = {"text": plain_cget(label, "text"), "textvariable": plain_cget(label, "textvariable")}
        if "text" in options:
            given.text = options["text"] if isinstance(options["text"], str) else str(options["text"])
        if "textvariable" in options:
            watch(label, given, str(options["textvariable"]))
        _fit(label, plain_configure, plain_cget)

    def watch(label: Any, given: _Given, variable: str) -> None:
        if given.variable:
            label.tk.call("trace", "remove", "variable", given.variable, "write", given.command)
        given.variable = variable
        if not variable:
            return
        if not given.command:
            given.command = label.register(lambda *_a: _fit(label, plain_configure, plain_cget))

            def gone(_event: Any) -> None:
                watch(label, given, "")
                label.tk.call("unset", "-nocomplain", "::" + _own_variable(label))

            label.bind("<Destroy>", gone, add="+")
        if not int(label.tk.call("info", "exists", "::" + variable)):
            label.tk.globalsetvar(variable, "")
        label.tk.globalsetvar(_own_variable(label), "")
        label.tk.call("trace", "add", "variable", variable, "write", given.command)
        plain_configure(label, {"textvariable": _own_variable(label)})

    def init(self: Any, *args: Any, **options: Any) -> None:
        plain_init(self, *args, **options)
        follow(self, {})

    def configure(self: Any, cnf: Any = None, **options: Any) -> Any:
        result = plain_configure(self, cnf, **options)
        changed = {**(cnf if isinstance(cnf, dict) else {}), **options}
        if _LOOKS & changed.keys():
            follow(self, changed)
        return result

    def cget(self: Any, key: str) -> Any:
        given: _Given | None = getattr(self, _STATE, None)
        if given is not None and key == "text" and not given.variable:
            return given.text
        if given is not None and key == "textvariable":
            return given.variable
        return plain_cget(self, key)

    before = {name: kind.__dict__.get(name) for name in ("__init__", "configure", "config", "cget", "__getitem__")}
    kind.__init__, kind.configure, kind.config, kind.cget, kind.__getitem__ = init, configure, configure, cget, cget

    def undo() -> None:
        for name, own in before.items():
            if own is None:
                delattr(kind, name)
            else:
                setattr(kind, name, own)

    return undo


def _wrap_messages() -> Callable[[], None]:
    """The text of a message box: Tk's own dialog on X11, its labels three inches wide."""
    def show(self: Any, **options: Any) -> Any:
        parent = options.get("parent") or self.options.get("parent") or self.master or tk._default_root  # type: ignore[attr-defined]
        if parent is not None:
            room = int(parent.winfo_fpixels("3i"))
            for key, font in (("message", "TkCaptionFont"), ("detail", "TkDefaultFont")):
                text = options.get(key) or self.options.get(key)
                if isinstance(text, str):
                    options[key] = _rows(parent, text, font, room)
        return commondialog.Dialog.show(self, **options)

    messagebox.Message.show = show  # type: ignore[method-assign]
    return lambda: delattr(messagebox.Message, "show")


def install() -> None:
    """Give the wrapped labels of a shaped interface their rows; installing twice is a no-op."""
    if not _undo:
        _undo.extend([_wrap_class(ttk.Label), _wrap_class(tk.Label), _wrap_messages()])


def uninstall() -> None:
    while _undo:
        _undo.pop()()
