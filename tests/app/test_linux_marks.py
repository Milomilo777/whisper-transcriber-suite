"""Basic tray and help marks remain visible on a minimal Linux desktop."""
import tkinter as tk

import pytest

from app.theme import tokens
from app.widgets import tooltip, tray
from tests.app.test_accessibility_audit import ratio


@pytest.mark.parametrize("active", [True, False])
def test_linux_tray_mark_contrasts_with_its_backing_and_dark_panel(monkeypatch, active):
    pytest.importorskip("PIL")
    monkeypatch.setattr(tray.sys, "platform", "linux")
    icon = tray._build_icon_image(active)
    backing = icon.getpixel((32, 14))
    ring = icon.getpixel((32, 6))
    assert backing[3] == 255
    assert ratio(bytes(backing[:3]).hex(), tokens.DARK_PANELS[1]) >= 3
    assert ratio(bytes(ring[:3]).hex(), bytes(backing[:3]).hex()) >= 3
    assert icon.getpixel((0, 0))[3] == 0


def test_windows_keeps_transparent_tray_icon(monkeypatch):
    pytest.importorskip("PIL")
    monkeypatch.setattr(tray.sys, "platform", "win32")
    assert tray._build_icon_image(False).getpixel((32, 14))[3] == 0


def test_linux_help_needs_no_symbol_font(monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Needs a display")
    try:
        monkeypatch.setattr(tooltip.sys, "platform", "linux")
        monkeypatch.setattr(tooltip, "_glyph_metrics", lambda parent, char: ("DejaVu Sans", 8))
        icon = tooltip.help_icon(root, "راهنمای گفت‌وگو")
        assert icon.cget("text") == "?"
        assert icon.help_text == "راهنمای گفت‌وگو"
        assert icon.bind("<Return>")
    finally:
        root.destroy()


@pytest.mark.parametrize("sign,plain", [("ⓘ", "?"), ("⏮", "|◀"), ("⏸", "||"), ("⏪", "◀◀"), ("⏩", "▶▶")])
def test_linux_glyph_replacement_only_when_font_lacks_it(monkeypatch, sign, plain):
    from types import SimpleNamespace

    monkeypatch.setattr(tooltip.sys, "platform", "linux")

    def query(font, action, *args):
        if action == "actual":
            return "DejaVu Sans"
        return 8 if missing or args[-1] == "\u0378" else 13

    parent = SimpleNamespace(tk=SimpleNamespace(call=query))
    for missing in (True, False):
        label = sign + " گفت‌وگو 中文"
        assert tooltip.readable_symbols(parent, label) == (plain if missing else sign) + label[1:]
    monkeypatch.setattr(tooltip.sys, "platform", "win32")
    missing = True
    assert tooltip.readable_symbols(parent, sign) == sign
