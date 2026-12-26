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
        icon = tooltip.help_icon(root, "راهنمای گفت‌وگو")
        assert icon.cget("text") == "?"
        assert icon.help_text == "راهنمای گفت‌وگو"
        assert icon.bind("<Return>")
    finally:
        root.destroy()
