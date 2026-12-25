"""Tall tabs scroll on small screens instead of being cut off; on a big
window they still fill it (app.widgets.tabs.fit_or_scroll)."""
from __future__ import annotations

import time

import pytest


def _pump(root, sec=0.6):
    t = time.time()
    while time.time() - t < sec:
        root.update()
        time.sleep(0.02)


@pytest.fixture
def root():
    tk = pytest.importorskip("tkinter")
    try:
        r = tk.Tk()
    except tk.TclError as e:
        pytest.skip(f"Tk unavailable: {e}")
    yield r
    r.destroy()


def _page(root, height):
    from tkinter import ttk

    from app.widgets.tabs import fit_or_scroll

    root.geometry(f"400x{height}")
    page = ttk.Frame(root)
    page.pack(fill="both", expand=True)
    inner = fit_or_scroll(page)
    for i in range(12):
        ttk.Label(inner, text=f"row {i}").pack(anchor="w", pady=8)
    _pump(root)
    canvas = next(c for c in page.winfo_children() if c.winfo_class() == "Canvas")
    return page, inner, canvas


def test_short_window_gets_a_scrollbar_and_the_wheel_scrolls(root):
    _page_, inner, canvas = _page(root, 200)
    assert canvas.yview()[1] < 1.0  # content overflows -> scrollable
    label = inner.winfo_children()[3]
    label.event_generate("<Button-5>")
    _pump(root, 0.2)
    assert canvas.yview()[0] > 0.0


def test_tall_window_is_filled_and_does_not_scroll(root):
    _page_, inner, canvas = _page(root, 900)
    assert canvas.yview() == (0.0, 1.0)
    assert inner.winfo_height() >= canvas.winfo_height() - 1  # fills the page


@pytest.mark.parametrize("screen, expected", [
    ((1366, 768), "1320x678+23+19"),    # laptop: fits with a margin
    ((1920, 1080), "1320x900+300+49"),  # desktop: the layout's full size
    # tiny: fits the screen even below the 960x640 layout size (the pages scroll); the old
    # floor put the bottom of the window under the taskbar (card C2.61, S10-4)
    ((1024, 700), "984x610+20+19"),
])
def test_first_run_window_fits_the_screen(monkeypatch, screen, expected):
    import types

    from app.app import App

    monkeypatch.setattr("app.app.sys.platform", "linux")  # no Windows maximise here
    calls: list = []
    fake = types.SimpleNamespace(
        winfo_screenwidth=lambda: screen[0],
        winfo_screenheight=lambda: screen[1],
        geometry=lambda g=None: calls.append(g),
        state=lambda s: calls.append(("state", s)),
    )
    App._apply_default_geometry(fake)  # type: ignore[arg-type]
    assert calls == [expected]


@pytest.mark.parametrize("platform, zoomed, saved", [
    ("linux", 1, "maximised"),
    ("linux", 0, "1296x676+23+19"),
    ("win32", 1, "maximised+-1920+23"),
    ("win32", 0, "1296x676+23+19"),
    ("darwin", 1, "1296x676+23+19"),
])
def test_the_size_of_a_maximised_window_is_not_saved(monkeypatch, platform, zoomed, saved):
    # Opened with that size, Ubuntu 22.04 maximised it at once and Tk left the menu bar 1 pixel high;
    # Windows gives it with the place of the restored window, so it opened partly off the screen.
    import types

    from app.app import App

    monkeypatch.setattr("app.app.sys.platform", platform)
    written: list = []
    monkeypatch.setattr("app.app.save_config", written.append)
    fake = types.SimpleNamespace(app_config={}, geometry=lambda: "1296x676+23+19",
                                 state=lambda: "zoomed" if zoomed and platform == "win32" else "normal",
                                 winfo_rootx=lambda: -1920, winfo_rooty=lambda: 23,
                                 attributes=lambda name: {"-zoomed": zoomed}[name])
    App._save_window_geometry(fake)  # type: ignore[arg-type]
    assert written == [{"window_geometry": saved}]


def test_a_linux_window_closed_maximised_opens_maximised(monkeypatch):
    import types

    from app.app import App

    monkeypatch.setattr("app.app.sys.platform", "linux")
    calls: list = []
    fake = types.SimpleNamespace(
        winfo_screenwidth=lambda: 1366, winfo_screenheight=lambda: 768,
        geometry=lambda g=None: calls.append(g),
        attributes=lambda *a: calls.append(a),
    )
    App._apply_default_geometry(fake, maximised=True)  # type: ignore[arg-type]
    assert calls == ["1320x678+23+19", ("-zoomed", True)]


@pytest.mark.parametrize("saved, opened", [
    ("maximised", "default, maximised"),
    ("1296x676+23+19", "1296x676+23+19"),
    ("960x640+5+5", "default"),
    ("", "default"),
    (7, "default"),
])
def test_what_the_saved_window_size_opens(monkeypatch, saved, opened):
    # "maximised" has one "x", like a size: it was tried as one, refused, and never maximised.
    import types

    from app.app import App

    monkeypatch.setattr("app.app.sys.platform", "linux")
    calls: list = []
    fake = types.SimpleNamespace(
        geometry=calls.append,
        _apply_default_geometry=lambda maximised=False: calls.append(
            "default, maximised" if maximised else "default"))
    App._apply_saved_geometry(fake, saved)  # type: ignore[arg-type]
    assert calls == [opened]


@pytest.mark.parametrize("corner, area, scale", [
    ("+0+34", (0, 0, 1920, 1020), 1.5),
    ("+0+23", (0, 0, 1366, 728), 1.0),
    ("+0+23", (0, 40, 2560, 1400), 1.0),  # taskbar at the top
    ("+1920+23", (1920, 0, 1920, 1040), 1.0),  # the second monitor
    ("+-1920+0", (-1920, -200, 1920, 1020), 1.5),
    ("+1920+23", None, 1.5),  # that monitor is gone
])
def test_a_windows_window_closed_maximised_opens_maximised_on_its_monitor(monkeypatch, corner, area, scale):
    # Made smaller again it lies on that monitor too, frame and menu bar included; it was 38 pixels
    # beyond the right edge and 58 below the bottom.
    import re
    import types

    from app import dpi
    from app.app import App

    primary = (0, 0, 1920, 1020)
    asked: list = []
    monkeypatch.setattr("app.app.sys.platform", "win32")
    monkeypatch.setattr("app.app._point_on_a_monitor", lambda x, y: area is not None)
    monkeypatch.setattr("app.app.work_area_at", lambda x, y: asked.append((x, y)) or area)
    monkeypatch.setattr(dpi, "_windows_work_area", lambda _w: primary)
    calls: list = []
    fake = types.SimpleNamespace(
        geometry=calls.append, state=calls.append, winfo_fpixels=lambda _d: 96 * scale,
        winfo_screenwidth=lambda: 1920, winfo_screenheight=lambda: 1080)
    fake._apply_default_geometry = lambda **options: App._apply_default_geometry(fake, **options)  # type: ignore[arg-type]
    App._apply_saved_geometry(fake, "maximised" + corner)  # type: ignore[arg-type]
    size, state = calls
    assert state == "zoomed"
    x, y = map(int, corner[1:].split("+"))
    assert asked == ([(x + 40, y + 40)] if area else [])
    width, height, left, top = map(int, re.match(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)$", size).groups())  # type: ignore[union-attr]
    area_x, area_y, area_w, area_h = area or primary
    assert area_x <= left and left + width + 16 * scale <= area_x + area_w
    assert area_y <= top and top + height + 59 * scale <= area_y + area_h  # title bar 31, menu 20, frame 8


@pytest.mark.parametrize("platform, saved", [("linux", "maximised"), ("win32", "maximised+0+23")])
def test_a_maximised_window_hidden_to_the_tray_is_saved_as_maximised(monkeypatch, platform, saved):
    # Hidden, the window no longer has the maximised state; Exit in the tray menu saved its size.
    import tkinter as tk

    from app.app import App

    monkeypatch.setattr("app.app.sys.platform", platform)
    written: list = []
    monkeypatch.setattr("app.app.save_config", lambda config: written.append(config["window_geometry"]))
    app = App.__new__(App)
    window = {"state": "zoomed" if platform == "win32" else "normal", "zoomed": 1}

    def hide(_self) -> None:
        window.update(state="withdrawn", zoomed=0)

    monkeypatch.setattr(tk.Tk, "withdraw", hide)
    for name, value in {
        "app_config": {}, "geometry": lambda: "1296x676+23+19", "state": lambda: window["state"],
        "winfo_rootx": lambda: 0, "winfo_rooty": lambda: 23,
        "attributes": lambda name: {"-zoomed": window["zoomed"]}[name],
    }.items():
        app.__dict__[name] = value
    app.withdraw()
    app.withdraw()  # Hide in the menu of a window that is hidden already
    app._save_window_geometry()
    assert written == [saved]
    window.update(state="normal")  # shown again, not maximised
    app._save_window_geometry()
    assert written[-1] == "1296x676+23+19"


@pytest.mark.parametrize("hidden, state, after", [
    ("maximised+0+64", "withdrawn", ["shown", "zoomed"]),
    ("maximised+0+64", "iconic", ["shown"]),  # Windows itself knows how a minimised window was
    ("", "withdrawn", ["shown"]),
])
def test_a_maximised_window_comes_back_maximised_from_the_tray(monkeypatch, hidden, state, after):
    import tkinter as tk
    from app.app import App

    monkeypatch.setattr("app.app.sys.platform", "win32")
    calls: list[str] = []
    monkeypatch.setattr(tk.Tk, "deiconify", lambda self: calls.append("shown"))
    monkeypatch.setattr(tk.Tk, "state", lambda self, new=None: calls.append(new) if new else state)
    window = App.__new__(App)
    window.__dict__["_hidden_maximised"] = hidden
    window.deiconify()
    assert calls == after


def test_small_windows_screen_is_maximised(monkeypatch):
    import types

    from app.app import App

    monkeypatch.setattr("app.app.sys.platform", "win32")
    calls: list = []
    fake = types.SimpleNamespace(
        winfo_screenwidth=lambda: 1366, winfo_screenheight=lambda: 768,
        geometry=lambda g=None: calls.append(g),
        state=lambda s: calls.append(("state", s)),
    )
    App._apply_default_geometry(fake)  # type: ignore[arg-type]
    assert calls[-1] == ("state", "zoomed")
