"""The caption window of the Live tab (app/widgets/caption_window.py)."""
from __future__ import annotations

import tkinter as tk
import time
import types
from tkinter import ttk

import pytest

from app import i18n
from app.theme import tokens
from app.widgets import caption_window, live_tab
from app.widgets.caption_window import Screen, fit_into, parse_font_size, parse_geometry, wrap
from tests.app.test_accessibility_audit import ratio
from tests.app.tk_pump import pump, wait_for_scan

PERSIAN = "\u0633\u0644\u0627\u0645 \u062f\u0646\u06cc\u0627"
CHINESE = "\u4eca\u5929\u5929\u6c14\u5f88\u597d\uff0c\u6211\u4eec\u53bb\u516c\u56ed\u3002"


# ------------------------------------------------------------ without a window

@pytest.mark.parametrize("motion, delta", [(None, 60), (20, 60), (20, 0), (None, 0)])
def test_a_quick_corner_drag_uses_the_release_position(motion, delta) -> None:
    """A release can arrive without a final B1-Motion, or without any motion at all."""
    captions = object.__new__(caption_window.CaptionWindow)
    captions.scale = 1.0
    captions._config = {}
    places = [(100, 80, 500, 150)]
    captions.rect = lambda: places[-1]
    captions._place = places.append
    captions._height_for = lambda _lines: 60
    captions._screen = lambda _rect: Screen((0, 0, 1920, 1080), (0, 0, 1920, 1040), 1.0)
    captions._use_scale_of = lambda _screen: None
    captions._drag = ("se", 599, 229, places[0])
    if motion is not None:
        captions._move(types.SimpleNamespace(x_root=599 + motion, y_root=229 + motion))
    captions._release(types.SimpleNamespace(x_root=599 + delta, y_root=229 + delta))
    expected = (100, 80, 500 + delta, 150 + delta)
    assert captions.rect() == expected
    assert parse_geometry(captions._config[caption_window.GEOMETRY_KEY]) == expected
    captions._release(types.SimpleNamespace(x_root=999, y_root=999))
    assert captions.rect() == expected


def _at_most(count: int):
    return lambda piece: len(piece) <= count


def test_wrap_breaks_at_spaces_and_keeps_every_word() -> None:
    text = "the quick brown fox jumps over the lazy dog"
    lines = wrap(text, _at_most(12))
    assert all(len(line) <= 12 for line in lines)
    assert " ".join(lines) == text


def test_wrap_cuts_a_word_that_is_too_long() -> None:
    assert wrap("abcdefghij kl", _at_most(4)) == ["abcd", "efgh", "ij", "kl"]


def test_wrap_breaks_chinese_without_stranding_punctuation() -> None:
    # Six characters fit; the seventh is a comma, which may not begin a line.
    lines = wrap(CHINESE, _at_most(6))
    assert "".join(lines) == CHINESE
    assert lines[0] == CHINESE[:5]
    assert not any(line[0] in "\uff0c\u3002" for line in lines)


def test_wrap_keeps_a_mark_with_its_letter() -> None:
    lines = wrap("e\u0301" * 5, _at_most(3))
    assert "".join(lines) == "e\u0301" * 5
    assert not any(line.startswith("\u0301") for line in lines)


def test_wrap_ends_when_nothing_fits() -> None:
    assert wrap("abc", lambda _piece: False) == ["a", "b", "c"]
    assert wrap("  ", _at_most(5)) == []


def test_every_piece_of_a_right_to_left_line_has_its_own_direction(monkeypatch) -> None:
    monkeypatch.setattr(caption_window.rtl_shaping, "applies", lambda: False)
    assert caption_window.display_line("Google", True) == f"{i18n.RLE}Google{i18n.PDF}"
    assert caption_window.display_line("Google", False) == "Google"


def test_a_window_from_a_missing_monitor_comes_back() -> None:
    area = (0, 0, 1920, 1080)
    assert fit_into((2500, 900, 600, 150), area) == (1320, 900, 600, 150)
    assert fit_into((-900, -300, 600, 150), area) == (0, 0, 600, 150)
    assert fit_into((10, 10, 4000, 150), area) == (0, 10, 1920, 150)
    assert fit_into((-1500, 40, 600, 150), (-1920, 0, 1920, 1080)) == (-1500, 40, 600, 150)


@pytest.mark.parametrize("value", [None, "", 5, "600x150", "0x150+1+1", "axb+1+1", "600x150+1+1; exit"])
def test_a_damaged_saved_place_is_ignored(value: object) -> None:
    assert parse_geometry(value) is None


def test_a_saved_place_left_of_the_main_monitor() -> None:
    assert parse_geometry("600x150+-1200+-5") == (-1200, -5, 600, 150)


@pytest.mark.parametrize(("value", "size"), [(None, 28), ("40", 28), (True, 28), (40, 40), (0, 16), (9999, 70)])
def test_saved_font_size(value: object, size: int) -> None:
    assert parse_font_size(value) == size


def test_text_is_readable_and_the_theme_switch_leaves_the_colours_alone() -> None:
    assert ratio(tokens.CAPTION_FG, tokens.CAPTION_BG) >= 7
    assert ratio(tokens.CAPTION_HINT, tokens.CAPTION_BG) >= 7
    assert ratio(tokens.CAPTION_FG, tokens.CAPTION_BORDER) >= 7
    for colour in (tokens.CAPTION_BG, tokens.CAPTION_FG, tokens.CAPTION_HINT, tokens.CAPTION_BORDER):
        assert tokens.themed(colour, "light") == tokens.themed(colour, "dark") == colour


# --------------------------------------------------------------- on a real tab

@pytest.fixture
def app(monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no Tk display available")
    root.withdraw()
    forced: list[tk.Misc] = []
    monkeypatch.setattr(tk.Misc, "focus_force", lambda self: forced.append(self))
    monkeypatch.setattr(caption_window, "screen_at",
                        lambda *_a: Screen((0, 0, 1920, 1080), (0, 0, 1920, 1040)))
    saved: list[dict] = []
    monkeypatch.setattr("core.config.save_config", lambda config: saved.append(dict(config)))
    a = types.SimpleNamespace(
        app_config={}, entry_file="gui.py", log=lambda _m: None, post_to_main=lambda fn: fn(),
        after=root.after, root=root, forced=forced, saved=saved,
    )
    frame = ttk.Frame(root)
    live_tab.build_live_tab(a, frame)
    wait_for_scan(root, a)
    frame.pack()
    pump(root)
    yield a
    root.destroy()


def _drawn(app) -> list[str]:
    """What the window shows, top to bottom, without direction marks."""
    app.root.update_idletasks()
    canvas = app._live_captions.canvas
    items = sorted(canvas.find_all(), key=lambda item: canvas.coords(item)[1])
    return [i18n.plain(canvas.itemcget(item, "text")) for item in items]


def _button(app) -> ttk.Button:
    def walk(widget):
        for child in widget.winfo_children():
            yield child
            yield from walk(child)
    found, = [w for w in walk(app.root) if isinstance(w, ttk.Button) and w.cget("text") == "Caption window"]
    return found


def _open(app) -> None:
    _button(app).invoke()
    pump(app.root)  # the window is on screen before a person can touch it


def test_opens_with_a_hint_and_then_shows_the_lines_of_the_tab(app) -> None:
    button = _button(app)
    assert str(button.cget("state")) != "disabled"
    button.invoke()
    assert _drawn(app) == ["Start listening"]
    live_tab._set_running(app, True)
    app.live_status_var.set("Listening\u2026")
    assert _drawn(app) == ["Listening\u2026"]
    for line in ("one", "Me: two", "three", PERSIAN):
        live_tab._append_line(app, line)
    assert _drawn(app) == ["Me: two", "three", PERSIAN]
    live_tab._set_running(app, False)
    app.live_status_var.set("Stopped.")
    assert _drawn(app) == ["Me: two", "three", PERSIAN]
    live_tab._clear(app)
    assert _drawn(app) == ["Start listening"]


def test_never_asks_for_the_keyboard_on_its_own(app) -> None:
    _open(app)
    window = app._live_captions.window
    assert window.overrideredirect()
    live_tab._append_line(app, "text")
    pump(app.root)
    assert app.forced == []
    _button(app).invoke()  # pressed again: the only way in for the keyboard
    assert app.forced == [app._live_captions.canvas]
    assert app._live_captions.window is window


def test_on_a_mac_a_click_gives_the_keyboard_back_to_the_main_window(app, monkeypatch) -> None:
    """Tk there sends all later clicks to a frameless window that was clicked."""
    _open(app)
    captions = app._live_captions
    monkeypatch.setattr(caption_window.sys, "platform", "darwin")
    active = [app.root]
    monkeypatch.setattr(tk.Misc, "focus_displayof", lambda _self: active[0])
    captions._press(types.SimpleNamespace(x=50, y=30, x_root=50, y_root=30))
    assert app.forced == []
    captions._release(None)
    captions._give_back()
    time.sleep(0.02)  # it waits a millisecond
    pump(app.root)
    assert len(app.forced) == 1 and app.forced[0] is not captions.canvas
    active[0] = None  # another program is in front: it stays there
    captions._give_back()
    time.sleep(0.02)  # it waits a millisecond
    pump(app.root)
    assert len(app.forced) == 1


def test_on_a_mac_closing_gives_the_keyboard_back_too(app, monkeypatch) -> None:
    """The focus is asked for before the window that has it is gone."""
    _open(app)
    captions = app._live_captions
    monkeypatch.setattr(caption_window.sys, "platform", "darwin")
    monkeypatch.setattr(tk.Misc, "focus_displayof", lambda _self: app.root if captions.window.winfo_exists() else None)
    captions.close()
    time.sleep(0.02)
    pump(app.root)
    assert len(app.forced) == 1


def test_closing_leaves_the_session_and_the_text(app) -> None:
    app.live_session = session = object()
    _open(app)
    live_tab._append_line(app, "first")
    app._live_captions.close()
    assert app._live_captions is None
    live_tab._append_line(app, "second")
    app.live_status_var.set("Listening\u2026")
    pump(app.root)
    assert app.live_session is session
    assert app.live_lines == ["first", "second"]
    app.live_session = None
    _open(app)
    assert _drawn(app) == ["first", "second"]


def test_a_long_line_shows_its_end(app) -> None:
    _open(app)
    words = [f"word{i}" for i in range(200)]
    live_tab._append_line(app, " ".join(words))
    shown = " ".join(_drawn(app)).split()
    assert 3 < len(shown) < 200
    assert shown == words[-len(shown):]


def test_right_to_left_lines_start_at_the_right_edge(app) -> None:
    _open(app)
    live_tab._append_line(app, "left")
    live_tab._append_line(app, PERSIAN)
    app.root.update_idletasks()
    canvas = app._live_captions.canvas
    anchors = {i18n.plain(canvas.itemcget(i, "text")): canvas.itemcget(i, "anchor") for i in canvas.find_all()}
    assert anchors == {"left": "sw", PERSIAN: "se"}


def test_place_and_text_size_are_remembered(app) -> None:
    _open(app)
    captions = app._live_captions
    # The first place follows the main window, which may be near a screen edge; reopening moves a
    # window that sticks out back onto the screen (test_a_window_from_a_missing_monitor_comes_back).
    captions._place((200, 500, *captions.rect()[2:]))
    x, y, width, height = captions.rect()
    event = types.SimpleNamespace
    captions._press(event(x=width // 2, y=height // 2, x_root=500, y_root=500))
    captions._move(event(x_root=470, y_root=440))
    captions._release(None)
    assert captions.rect() == (x - 30, y - 60, width, height)
    captions.change_font(1)
    captions.close()
    assert app.saved[-1][caption_window.FONT_SIZE_KEY] == 34
    _open(app)
    assert app._live_captions.rect()[:2] == (x - 30, y - 60)
    assert app._live_captions.font_size == 34


def test_an_edge_resizes_and_the_opposite_edge_stays(app) -> None:
    _open(app)
    captions = app._live_captions
    x, y, width, height = captions.rect()
    event = types.SimpleNamespace
    captions._press(event(x=1, y=height // 2, x_root=500, y_root=500))
    captions._move(event(x_root=400, y_root=300))
    assert captions.rect() == (x - 100, y, width + 100, height)
    captions._move(event(x_root=5000, y_root=300))
    left, _y, narrow, _h = captions.rect()
    assert narrow >= 260 and left + narrow == x + width


def test_an_unplugged_monitor_brings_the_window_back(app) -> None:
    app.app_config[caption_window.GEOMETRY_KEY] = "600x150+2500+100"
    _open(app)
    captions = app._live_captions
    x, _y, width, _h = captions.rect()
    assert x + width == 1920
    captions._place((3000, 100, width, 150))
    live_tab._append_line(app, "text")
    app.root.update_idletasks()
    assert captions.rect()[0] + width == 1920


def test_a_monitor_with_another_scale_keeps_the_visible_size(app, monkeypatch) -> None:
    _open(app)
    captions = app._live_captions
    _x, _y, width, height = captions.rect()
    monkeypatch.setattr(caption_window, "screen_at",
                        lambda *_a: Screen((0, 0, 3840, 2160), (0, 0, 3840, 2100), 1.5))
    captions._press(types.SimpleNamespace(x=width // 2, y=height // 2, x_root=0, y_root=0))
    captions._release(None)
    assert captions.rect()[2:] == (round(width * 1.5), round(height * 1.5))
    remembered = parse_geometry(app.app_config[caption_window.GEOMETRY_KEY])
    assert remembered is not None and remembered[2] == round(width / (captions.scale / 1.5))


def test_buttons_and_escape(app) -> None:
    _open(app)
    captions = app._live_captions
    assert [b.cget("text") for b in captions.buttons] == ["A\u2212", "A+", "\u2715"]
    assert all(b.bind("<space>") and b.bind("<Return>") for b in captions.buttons)
    for _ in range(20):
        captions.change_font(1)
    assert captions.font_size == caption_window.FONT_SIZES[-1]
    assert captions.rect()[3] >= captions._height_for(2)
    assert captions.window.bind("<Escape>")
    app.root.tk.call("focus", "-force", str(captions.canvas))  # keys go to the focus window
    pump(app.root)
    captions.canvas.event_generate("<Escape>")
    pump(app.root)
    assert app._live_captions is None


def test_leaving_the_app_closes_it_first(app) -> None:
    app._live_exit_discard = True
    _open(app)
    live_tab.stop_live_session(app)
    assert app._live_captions is None
