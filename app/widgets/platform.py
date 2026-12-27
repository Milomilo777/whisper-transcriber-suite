"""Cross-platform UI helpers."""
from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
import unicodedata
from collections.abc import Callable
from tkinter import commondialog, filedialog, messagebox, ttk
from typing import Any

from app import i18n
from app.i18n import _
from app.widgets.error_dialog import show_error
from core.opener import NoDefaultAppError
from core.opener import run_opener as _run_opener

logger = logging.getLogger(__name__)


# Windows ERROR_NO_ASSOCIATION, raised by os.startfile for such a file.
_WINERROR_NO_ASSOCIATION = 1155
# Plain-text formats the Mac text editor can show when no app is set for them.
_TEXT_EXTENSIONS = frozenset(
    {".srt", ".vtt", ".ass", ".ssa", ".lrc", ".txt", ".json", ".csv", ".tsv", ".md"}
)


def open_with_default_app(path: str) -> None:
    """Open the file *path* with the system's default app (Windows, macOS,
    Linux). Raises :class:`NoDefaultAppError` when no app is set for the file
    type, and another ``OSError`` when it cannot be opened. On macOS and Linux
    this waits for the opener (a few seconds): from the Tk thread use
    :func:`open_async` or :func:`open_file`."""
    if sys.platform == "win32":
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except OSError as e:
            if getattr(e, "winerror", None) == _WINERROR_NO_ASSOCIATION:
                raise NoDefaultAppError(
                    "No app is set to open this kind of file."
                ) from e
            raise
    elif sys.platform == "darwin":
        _run_opener(["open", path], path)
    else:
        _run_opener(["xdg-open", path], path)


def translate_message_buttons(root: tk.Misc) -> None:
    """Give message boxes the buttons of the interface language. Tk's own box (Linux) knows a few
    languages and follows the desktop's, the box of Windows follows Windows. On macOS use Tk's script
    dialog for translations."""
    if i18n.current_language() == i18n.SOURCE_LANGUAGE:
        texts = {"OK": "&OK", "Cancel": "&Cancel", "Yes": "&Yes", "No": "&No"}  # with their keys
    else:
        texts = {"OK": _("OK"), **_with_keys({"Yes": _("Yes"), "No": _("No"), "Cancel": _("Cancel")})}
    if sys.platform == "win32":
        texts = {name: i18n.plain(text) for name, text in texts.items()}
        messagebox.Message.show = lambda box, **options: _show_native(box, options, texts)  # type: ignore
        filedialog.Open.show = lambda box, **options: _show_native(box, options)  # type: ignore
    else:
        if sys.platform == "darwin":
            messagebox.Message.command = "tk_messageBox"
            if i18n.current_language() == i18n.SOURCE_LANGUAGE:
                return
        try:
            root.tk.call("package", "require", "msgcat")
            locale = root.tk.call("::msgcat::mclocale")
            for name, text in texts.items():
                root.tk.call("namespace", "inscope", "::tk", "::msgcat::mcset", locale, "&" + name, text)
            if sys.platform == "darwin" and root.tk.getboolean(root.tk.call("auto_load", "::tk::MessageBox")):
                messagebox.Message.command = "::tk::MessageBox"
        except tk.TclError:  # Tk works without msgcat too, with English buttons
            logger.warning("Message boxes keep the buttons of Tk", exc_info=True)
        if sys.platform == "darwin":
            return
        # GNOME opens such a box a few pixels lower than Tk asks, and the last line of the question is cut.
        root.tk.call("bind", "Dialog", "<Map>", "wm minsize %W [winfo reqwidth %W] [winfo reqheight %W]")


def _with_keys(texts: dict[str, str]) -> dict[str, str]:
    """*texts* with "&" before the letter that presses the button: the first one, or the next free
    one when it has an accent or is taken. Scripts without capitals have no such keys."""
    at: dict[str, int] = {}
    used: set[str] = set()
    for first in (True, False):  # the first letters of all come before the other letters of one
        for name, text in texts.items():
            for index, letter in enumerate(text[:1] if first else text):
                if (name not in at and letter.upper() != letter.lower() and letter.lower() not in used
                        and not unicodedata.decomposition(letter)):
                    at[name] = index
                    used.add(letter.lower())
    return {name: text[:at[name]] + "&" + text[at[name]:] if name in at else text for name, text in texts.items()}


def _show_native(box: commondialog.Dialog, options: dict[str, Any], texts: dict[str, str] | None = None) -> Any:
    """Paint a native dialog on activation. Only message boxes get translated buttons.

    It is shown then too. Windows itself shows it only once no message is waiting, and activating it
    already runs the events of Tk: with a busy computer and a window still being drawn that took
    seconds, in which the program did not answer and no question was to be seen.
    https://devblogs.microsoft.com/oldnewthing/20060925-02/?p=29603"""
    if sys.platform != "win32":
        raise OSError("Windows only")
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    hook_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.SetWindowsHookExW.argtypes = (ctypes.c_int, hook_type, ctypes.c_void_p, wintypes.DWORD)
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user32.UnhookWindowsHookEx.argtypes = (ctypes.c_void_p,)
    user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user32.SetDlgItemTextW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LPCWSTR)
    user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, *(ctypes.c_int,) * 4, wintypes.UINT)
    user32.RedrawWindow.argtypes = (wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT)
    # The numbers of the buttons. The only button of an "ok" box has the number of Cancel.
    only_ok = str(options.get("type") or box.options.get("type") or "ok") == "ok"
    buttons = {1: "OK", 2: "OK" if only_ok else "Cancel", 6: "Yes", 7: "No"}
    done = False

    def on_event(code: int, window: int, detail: int) -> int:
        nonlocal done
        if code == 5 and not done:  # HCBT_ACTIVATE
            name = ctypes.create_unicode_buffer(16)
            user32.GetClassNameW(window, name, 16)
            if name.value == "#32770":
                done = True
                if texts is not None:
                    for number, button in buttons.items():
                        user32.SetDlgItemTextW(window, number, texts[button])  # absent button: no effect
                # Show it (0x40) and nothing else: a message to the window behind it runs events too.
                user32.SetWindowPos(window, None, 0, 0, 0, 0, 0x657)
                user32.RedrawWindow(window, None, None, 0x185)  # with its buttons, now and not when idle
        return user32.CallNextHookEx(None, code, window, detail)

    callback = hook_type(on_event)
    hook = user32.SetWindowsHookExW(5, callback, None, ctypes.windll.kernel32.GetCurrentThreadId())  # WH_CBT
    try:
        return commondialog.Dialog.show(box, **options)
    finally:
        if hook:
            user32.UnhookWindowsHookEx(hook)


_POLL_MS = 50


def open_async(
    path: str,
    parent: "tk.Misc | None",
    on_done: "Callable[[BaseException | None], None]",
    *,
    text_editor: bool = False,
) -> None:
    """Open ``path`` without making the Tk thread wait; ``on_done(error)`` follows.

    The opener runs on a daemon thread; the Tk thread only polls a queue with
    ``parent.after`` (never calls Tk from the thread), so the window stays
    responsive. ``on_done`` runs on the Tk thread with None or the exception
    (any exception, e.g. a ``ValueError`` for a path with a null byte). It is not
    called when the window is destroyed first. ``text_editor`` (macOS) opens in
    the text editor instead (``open -t``). Windows ``os.startfile`` returns at
    once, and with no ``parent`` there is no window to deliver to: both run inline.
    """
    def work() -> None:
        if text_editor:
            _run_opener(["open", "-t", path], path)
        else:
            open_with_default_app(path)

    if sys.platform == "win32" or parent is None:
        error: BaseException | None = None
        try:
            work()
        except Exception as e:  # noqa: BLE001 - reported through on_done
            error = e
        on_done(error)
        return
    outcome: "queue.SimpleQueue[BaseException | None]" = queue.SimpleQueue()

    def run() -> None:
        try:
            work()
            outcome.put(None)
        except Exception as e:  # noqa: BLE001 - handed to the Tk thread
            outcome.put(e)

    def poll() -> None:
        try:
            error = outcome.get_nowait()
        except queue.Empty:
            try:
                parent.after(_POLL_MS, poll)
            except tk.TclError:
                pass  # the window is gone
            return
        on_done(error)

    threading.Thread(target=run, name="open-file", daemon=True).start()
    try:
        parent.after(_POLL_MS, poll)
    except tk.TclError:
        pass


def open_file(
    path: str,
    parent: "tk.Misc | None" = None,
    error_text: str | None = None,
) -> None:
    """Open ``path`` with the default app and always tell the person how it went.

    Never blocks the Tk thread (:func:`open_async`). When no app is set for the file
    type, a text file opens in the Mac text editor; anything else is shown in its
    folder with a short notice. Any other failure shows an error with ``error_text`` (by
    default "Could not open that file with your system's default app.").
    """
    def done(error: BaseException | None) -> None:
        if error is None:
            return
        if isinstance(error, NoDefaultAppError):
            _no_app(path, parent)
        else:
            text = error_text if error_text is not None else _(
                "Could not open that file with your system's default app.")
            _show_open_error(parent, text, str(error))

    open_async(path, parent, done)


def _no_app(path: str, parent: "tk.Misc | None") -> None:
    if is_darwin() and os.path.splitext(path)[1].lower() in _TEXT_EXTENSIONS:
        def edited(error: BaseException | None) -> None:
            if error is not None:
                _reveal_with_notice(path, parent)  # not even the text editor

        open_async(path, parent, edited, text_editor=True)
        return
    _reveal_with_notice(path, parent)


def _reveal_with_notice(path: str, parent: "tk.Misc | None") -> None:
    shown = open_folder(os.path.dirname(path) or ".", parent=parent, select=path)
    ext = os.path.splitext(path)[1].lower()
    if shown and ext:
        message = _("No app is set to open {ext} files; the file is shown in its folder.", ext=ext)
    elif shown:
        message = _("No app is set to open this kind of file; the file is shown in its folder.")
    elif ext:
        message = _("No app is set to open {ext} files, and its folder could not be opened "
                    "either.", ext=ext)
    else:
        message = _("No app is set to open this kind of file, and its folder could not be "
                    "opened either.")
    if parent is not None:
        from app.widgets.notice import notify

        notify(parent, message, "warning")
    else:
        messagebox.showinfo(_("No app to open the file"), message)


def _show_open_error(parent: "tk.Misc | None", text: str, detail: str) -> None:
    if isinstance(parent, (tk.Tk, tk.Toplevel)):
        show_error(parent, _("Open failed"), text, detail=detail)
    else:
        kwargs = {"parent": parent} if parent is not None else {}
        messagebox.showerror(
            _("Open failed"), f"{text}\n{detail}", **kwargs  # type: ignore[arg-type]
        )


def is_darwin() -> bool:
    """True on macOS (the platform the Finder wording and ``open -R`` are for)."""
    return sys.platform == "darwin"


def bind_context_menu(widget: tk.Misc, post: "Callable[[tk.Event], object]") -> None:
    """Open a menu with a right click; on a Mac also with Control-click, for a mouse with one button."""
    widget.bind("<Button-3>", post)
    if not is_darwin():
        return
    # macOS Tk generates Button-2 for a right click (Button-3 is the rarely used third button there).
    widget.bind("<Button-2>", post)

    def control_click(event: tk.Event) -> str:
        post(event)
        return "break"  # or the click itself would reduce several selected rows to one

    widget.bind("<Control-Button-1>", control_click)


def reveal_label(default: str) -> str:
    """Wording of an action that shows one file in the file manager.

    macOS says "Reveal in Finder"; ``default`` (already translated by the caller) is
    returned unchanged elsewhere.
    Use it only where a file is selected (see :func:`open_folder`'s ``select``).
    """
    return _("Reveal in Finder") if is_darwin() else default


def folder_label(default: str, mac_label: str | None = None) -> str:
    """Wording of an action that only opens a folder: ``mac_label`` on macOS.

    Both come translated from the caller, each a whole label ("Open log folder" /
    "Open Log Folder in Finder"), so no folder name is set into another sentence. Without
    ``mac_label`` macOS shows "Open Folder in Finder".
    """
    if not is_darwin():
        return default
    return mac_label if mac_label is not None else _("Open Folder in Finder")


def folder_action_label(default: str, mac_label: str, target: "str | None") -> str:
    """:func:`reveal_label` when ``target`` (a file to select) exists, else :func:`folder_label`."""
    return reveal_label(default) if target else folder_label(default, mac_label)


def open_folder(
    folder: str,
    parent: "tk.Misc | None" = None,
    select: "str | None" = None,
) -> bool:
    """Show ``folder`` in the file manager; True when it was opened (a failure has
    already been shown to the person).

    ``select``: a file to highlight. Only macOS uses it (``open -R`` reveals the
    file inside its folder, like Finder's own Reveal in Finder; when that fails
    the folder is opened instead); Windows and Linux ignore it. On Linux with a
    ``parent``, True means the opener was started: a later failure is shown then.
    """
    if (
        is_darwin() and select and os.path.isfile(select)
        and folder and os.path.isdir(folder)
    ):
        try:
            if subprocess.run(
                ["open", "-R", select], stdin=subprocess.DEVNULL, check=False
            ).returncode == 0:
                return True
        except OSError:
            pass
        # `open -R` failed: open the folder the usual way below.
    if not folder or not os.path.isdir(folder):
        kwargs = {"parent": parent} if parent is not None else {}
        messagebox.showwarning(
            _("Folder missing"),
            _("Could not open: {folder}", folder=folder) if folder else _("Could not open: (empty)"),
            **kwargs,  # type: ignore[arg-type]
        )
        return False
    opened = True

    def failed(error: "BaseException | None") -> None:
        nonlocal opened
        if error is None:
            return
        opened = False
        # show_error needs a real Tk/Toplevel to attach to and to read
        # geometry from; open_folder's own signature allows a looser
        # tk.Misc (or no parent at all) for callers that don't have one,
        # so fall back to the plain messagebox in that rarer case.
        if isinstance(parent, (tk.Tk, tk.Toplevel)):
            show_error(
                parent, _("Open folder failed"),
                _("Could not open that folder."), detail=str(error),
            )
        else:
            kwargs = {"parent": parent} if parent is not None else {}
            messagebox.showerror(
                _("Open folder failed"), str(error), **kwargs  # type: ignore[arg-type]
            )

    try:
        if os.name == "nt":
            os.startfile(folder)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.run(["open", folder], stdin=subprocess.DEVNULL, check=True)
        else:
            # xdg-open runs the file manager in the foreground on some desktops
            # (i3, sway, Openbox): wait off the Tk thread (inline without a parent).
            open_async(folder, parent, failed)
    except Exception as e:  # noqa: BLE001
        failed(e)
    return opened


def pack_dialog_buttons(action: ttk.Button, *others: ttk.Button) -> None:
    """Lay out a dialog's closing buttons at the right end of their row, in the order of the
    system: the action first and Cancel (the last of ``others``) at the edge on Windows;
    the action at the edge and Cancel first on macOS and Linux. Tab follows what is seen.
    """
    row = [action, *others]
    if sys.platform != "win32":
        row.reverse()
    for index, button in enumerate(reversed(row)):
        button.pack(side="right", padx=(0, 8) if index else 0)
    for button in row:
        button.lift()
