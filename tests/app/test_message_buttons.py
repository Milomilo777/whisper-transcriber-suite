"""Message boxes have the buttons of the interface language (app.widgets.platform)."""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import messagebox

import pytest

from app import i18n
from app.widgets import platform
from tests.timing import HANG_TIMEOUT


@pytest.fixture
def root():
    try:
        window = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - no display
        pytest.skip(f"no Tk display: {e}")
    window.withdraw()
    before = messagebox.Message.__dict__.get("show")
    yield window
    if before is None and "show" in messagebox.Message.__dict__:
        del messagebox.Message.show
    i18n.set_language("en")
    window.destroy()


@pytest.mark.parametrize("language, yes, no, cancel", [
    ("de", "&Ja", "&Nein", "&Abbrechen"), ("en", "&Yes", "&No", "&Cancel"),
    ("sk", "Án&o", "&Nie", "&Zrušiť"), ("el", "&Ναι", "Ό&χι", "Ά&κυρο"), ("zh-Hans", "是", "否", "取消")])
def test_tks_own_box_speaks_the_language_of_the_app(root, monkeypatch, language, yes, no, cancel) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    i18n.set_language(language)
    root.tk.call("::msgcat::mclocale", "fr")  # the desktop's own language
    platform.translate_message_buttons(root)
    said = [root.tk.call("namespace", "eval", "::tk", ("mc", key)) for key in ("&Yes", "&No", "&Cancel")]
    assert said == [yes, no, cancel]


def test_the_app_opens_when_tk_has_no_message_catalogue(root, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    root.tk.eval("package require msgcat; rename ::msgcat::mclocale {}")
    platform.translate_message_buttons(root)
    assert root.tk.call("bind", "Dialog", "<Map>")


def test_tks_own_box_keeps_the_height_its_text_needs(root, monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    platform.translate_message_buttons(root)
    box = tk.Toplevel(root, class_="Dialog")
    tk.Label(box, text="one\ntwo\nthree", width=40).pack()  # Windows makes no window narrower than its buttons
    box.update()
    assert box.minsize() == (box.winfo_reqwidth(), box.winfo_reqheight())


@pytest.mark.skipif(sys.platform != "win32", reason="the message box of Windows")
@pytest.mark.parametrize("ask, expected, press, answer", [
    ("askyesnocancel", {6: "&Ja", 7: "&Nein", 2: "&Abbrechen"}, 7, False),
    ("askyesno", {6: "&Ja", 7: "&Nein"}, "j", True),
    ("askokcancel", {1: "OK", 2: "&Abbrechen"}, 1, True),
    ("showinfo", {2: "OK"}, 2, "ok"),
])
def test_the_box_of_windows_speaks_the_language_of_the_app(root, ask, expected, press, answer) -> None:
    import ctypes
    from ctypes import wintypes
    from uuid import uuid4

    user32 = ctypes.WinDLL("user32")
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    user32.GetDlgItem.restype = wintypes.HWND
    user32.GetDlgItem.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetDlgItemTextW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LPWSTR, ctypes.c_int)
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    i18n.set_language("de")
    platform.translate_message_buttons(root)
    # FindWindow searches the whole desktop, including parallel tests.
    title = f"message box {ask} {uuid4()}"
    user32.IsWindowEnabled.argtypes = (wintypes.HWND,)
    seen: dict[int, str] = {}

    timed_out = False

    def look(left: int) -> None:
        nonlocal timer, timed_out
        box = user32.FindWindowW("#32770", title)
        if not left:
            timed_out = True
            if box:
                user32.PostMessageW(box, 0x0010, 0, 0)  # WM_CLOSE
            return
        timer = root.after(50, look, left - 1)
        if not box or not user32.IsWindowEnabled(box):
            return
        if not all(user32.GetDlgItem(box, number) for number in expected):
            return
        for number in expected:
            text = ctypes.create_unicode_buffer(40)
            user32.GetDlgItemTextW(box, number, text, 40)
            seen.setdefault(number, text.value)
        if isinstance(press, str):
            user32.PostMessageW(user32.GetDlgItem(box, next(iter(expected))), 0x0102, ord(press), 0)  # WM_CHAR
        else:
            user32.PostMessageW(box, 0x0111, press, user32.GetDlgItem(box, press))  # WM_COMMAND

    # Posting the command does not mean the modal loop accepted it.
    timer = root.after(100, look, int(HANG_TIMEOUT * 20))
    try:
        assert getattr(messagebox, ask)(title, "text", parent=root) == answer
    finally:
        root.after_cancel(timer)
    assert not timed_out, "message box did not accept the button press"
    assert seen == expected


@pytest.mark.skipif(sys.platform != "win32", reason="the message box of Windows")
@pytest.mark.parametrize("language", ["en", "de"])
def test_the_box_of_windows_is_there_before_any_waiting_message_is_handled(root, language) -> None:
    # Windows shows it once no message waits. With a transcription running and a window still being
    # drawn that took seconds, and the disabled program looked frozen.
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    hook_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.SetWindowsHookExW.argtypes = (ctypes.c_int, hook_type, ctypes.c_void_p, wintypes.DWORD)
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user32.UnhookWindowsHookEx.argtypes = (ctypes.c_void_p,)
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    i18n.set_language(language)
    platform.translate_message_buttons(root)
    title = f"message box shown {language}"
    visible: list[bool] = []

    def on_message(code: int, removed: int, message: int) -> int:
        if not visible and (box := user32.FindWindowW("#32770", title)):
            visible.append(bool(user32.IsWindowVisible(box)))
            user32.PostMessageW(box, 0x0111, 7, 0)  # WM_COMMAND: No
        return user32.CallNextHookEx(None, code, removed, message)

    callback = hook_type(on_message)
    thread = ctypes.windll.kernel32.GetCurrentThreadId()
    hook = user32.SetWindowsHookExW(3, callback, None, thread)  # WH_GETMESSAGE
    try:
        user32.PostThreadMessageW(thread, 0x8000, 0, 0)  # WM_APP: it waits when the box opens
        assert messagebox.askyesno(title, "text", parent=root) is False
    finally:
        user32.UnhookWindowsHookEx(hook)
    assert visible == [True]


def test_mac_translated_question(root, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(messagebox.Message, "command", "tk_messageBox")
    i18n.set_language("de")
    platform.translate_message_buttons(root)
    assert messagebox.Message.command == "::tk::MessageBox"
    assert root.tk.call("namespace", "eval", "::tk", ("mc", "&No")) == "&Nein"
    root.after(150, lambda: root.tk.call(".__tk__messagebox.no", "invoke"))
    timeout = root.after(3000, lambda: root.tk.setvar("::tk::Priv(button)", "yes"))
    assert not messagebox.askyesno("Test", "Weiter?", parent=root, default="no")
    root.after_cancel(timeout)
    i18n.set_language("en")
    platform.translate_message_buttons(root)
    assert messagebox.Message.command == "tk_messageBox"
