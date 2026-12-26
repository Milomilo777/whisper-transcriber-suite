"""File types, object launches and the first paint of a busy native picker."""
from types import SimpleNamespace
from unittest.mock import Mock
import sys

import pytest

import gui
from app.dialogs import transcript_viewer as viewer


@pytest.mark.parametrize("action,fmt", [("_export_document", "docx"), ("_export_paragraphs", "txt")])
def test_export_dialog_lists_selected_format(monkeypatch, tmp_path, action, fmt):
    choose = Mock(return_value="")
    monkeypatch.setattr(viewer.filedialog, "asksaveasfilename", choose)
    dialog = SimpleNamespace(json_path=str(tmp_path / "یک‌دو.json"),
                             segments=[dict(text="第一行", start=0, end=1)])
    getattr(viewer.TranscriptViewer, action)(dialog, fmt)
    options = choose.call_args.kwargs
    assert options["filetypes"] == [(fmt.upper(), f"*.{fmt}")]
    assert options["defaultextension"] == "." + fmt


@pytest.mark.parametrize("name", ["گفت‌وگو.mp4", "失踪.wav", "talk.mp3"])
def test_missing_media_at_launch_still_reaches_window(tmp_path, name):
    for path in (name, str(tmp_path / name)):
        assert gui._split_launch_args([path]) == ([], [path])
    for cli in (["transcibe"], ["--bad.mp4"], ["https://example.org/" + name], ["serve", name]):
        assert gui._split_launch_args(cli) == (cli, [])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native file dialog")
def test_open_is_visible_at_activation_under_load(monkeypatch):
    import ctypes
    from ctypes import wintypes
    import tkinter as tk
    from tkinter import filedialog, messagebox
    from app.widgets import platform

    root = tk.Tk()
    root.withdraw()
    monkeypatch.setattr(messagebox.Message, "show", messagebox.Message.show)
    monkeypatch.setattr(filedialog.Open, "show", filedialog.Open.show)
    platform.translate_message_buttons(root)
    user = ctypes.WinDLL("user32")
    callback = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user.SetWindowsHookExW.restype = ctypes.c_void_p
    user.SetWindowsHookExW.argtypes = (ctypes.c_int, callback, ctypes.c_void_p, wintypes.DWORD)
    user.CallNextHookEx.restype = ctypes.c_ssize_t
    user.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user.UnhookWindowsHookEx.argtypes = (ctypes.c_void_p,)
    user.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    user.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    user.GetDesktopWindow.restype = wintypes.HWND
    desktop_visible = bool(user.IsWindowVisible(user.GetDesktopWindow()))
    seen = []

    @callback
    def check(code, window, detail):
        if code == 5:
            name = ctypes.create_unicode_buffer(32)
            user.GetClassNameW(window, name, 32)
            if name.value == "#32770":
                # IsWindowVisible includes every ancestor, even an invisible service desktop.
                shown = bool(user.GetWindowLongW(window, -16) & 0x10000000)  # GWL_STYLE, WS_VISIBLE
                seen.append((shown, bool(user.IsWindowVisible(window))))
                user.PostMessageW(window, 0x0010, 0, 0)  # WM_CLOSE
        return user.CallNextHookEx(None, code, window, detail)

    thread = ctypes.windll.kernel32.GetCurrentThreadId()
    hook = user.SetWindowsHookExW(5, check, None, thread)
    try:
        assert hook
        for _ in range(100):
            user.PostThreadMessageW(thread, 0x8000, 0, 0)
        assert not filedialog.askopenfilenames(parent=root, title="Open media")
        assert seen and seen[0] == (True, desktop_visible)
    finally:
        user.UnhookWindowsHookEx(hook)
        root.destroy()
