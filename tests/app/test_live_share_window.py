import time
import tkinter as tk

import pytest

from app.widgets import live_share_window as phones
from core import live_share
from tests.timing import HANG_TIMEOUT


def test_phone_window_timing_and_shutdown(monkeypatch):
    try:
        app = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk display required")
    app.withdraw()
    monkeypatch.setattr(live_share, "_addresses", lambda: ["127.0.0.1"])
    try:
        win = app._live_phones = phones.PhoneWindow(app)
        end = time.monotonic() + HANG_TIMEOUT
        while not win.started and time.monotonic() < end:
            app.update()
            time.sleep(.02)
        assert win.started and win.link.get() == win.share.url
        if phones.qr_png_base64("sample"):
            assert win.photo.width() >= 180 and win.photo.width() == win.photo.height()
        assert not win.hint.winfo_manager()
        win.window.after_cancel(win.timer)
        win.started -= 21
        win._poll()
        assert win.hint.winfo_manager()
        win.share.connected.set()
        win.window.after_cancel(win.timer)
        win._poll()
        assert not win.hint.winfo_manager()
        win.stopped()
        assert 175 < win.deadline - time.monotonic() <= 180
        link = win.share.url
        win.window.tk.call(win.window.protocol("WM_DELETE_WINDOW"))
        assert app._live_phones is win and win.window.state() == "withdrawn"
        win.resume()
        assert not win.deadline and win.share.url == link
        win.stopped()
        win.deadline -= 181
        win.window.after_cancel(win.timer)
        win._poll()
        assert app._live_phones is None
        end = time.monotonic() + 2
        while win.share.url and time.monotonic() < end:
            time.sleep(.01)
        assert not win.share.url
    finally:
        app.destroy()
