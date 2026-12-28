import time
import tkinter as tk
from unittest.mock import Mock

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
        assert 175 < win.deadline - time.monotonic() <= 180 + 1e-6  # float rounding on a coarse clock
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


def test_phone_window_cannot_shrink_away_its_controls(monkeypatch):
    try:
        app = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk display required")
    monkeypatch.setattr(phones.PhoneWindow, "_launch", lambda *args: None)
    try:
        phone = app._live_phones = phones.PhoneWindow(app)
        app.update_idletasks()
        phone.window.geometry("1x1")
        app.update()
        assert phone.window.winfo_width() >= phone.copy.winfo_reqwidth()
        assert phone.copy.winfo_ismapped()
    finally:
        app.destroy()


def test_failed_switch_drops_stale_reader_count(monkeypatch):
    try:
        app = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk display required")
    app.withdraw()
    app.live_phone_btn = tk.Button(app, text="Phones reading: 5")
    app.live_end_share = tk.Button(app)
    monkeypatch.setattr(phones.PhoneWindow, "_launch", lambda *args: None)
    try:
        win = app._live_phones = phones.PhoneWindow(app)
        win.window.after_cancel(win.timer)
        win.started = time.monotonic()
        win.network.set("192.168.1.2")
        win._switch(None)
        assert app.live_phone_btn["text"] == "Show on phones"
        win.result.put(None)
        win._poll()
        assert app.live_phone_btn["text"] == "Could not start web access"
        win.window.after_cancel(win.timer)
        win.result.put("")
        win._poll()
        assert app.live_phone_btn["text"] == "Phones reading: 0"
    finally:
        app.destroy()


@pytest.mark.parametrize("failure", ["status", "timer"])
def test_phone_expiry_survives_a_failed_poll(monkeypatch, failure):
    try:
        app = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk display required")
    app.withdraw()
    app.live_phone_btn = tk.Button(app)
    app.live_end_share = tk.Button(app)
    monkeypatch.setattr(phones.PhoneWindow, "_launch", lambda *args: None)
    try:
        win = app._live_phones = phones.PhoneWindow(app)
        win.window.after_cancel(win.timer)
        old = win.timer
        win.started = time.monotonic()
        win.stopped()
        if failure == "status":
            monkeypatch.setattr(win.share, "readers", Mock(side_effect=tk.TclError("status")))
        else:
            monkeypatch.setattr(win.window, "after", Mock(side_effect=tk.TclError("timer")))
        try:
            win._poll()
        except tk.TclError:
            pass
        assert app._live_phones is win and win.timer != old
        win.deadline -= 181
        end = time.monotonic() + 2
        while app._live_phones and time.monotonic() < end:
            app.update()
            time.sleep(.02)
        assert app._live_phones is None
    finally:
        app.destroy()
