"""The Media pane's transport bar keeps its full height on a short window (FQ-22).

On a 1366x768 screen with the taskbar (about 728 px of window; the report saw it
at 1514x732) the media pane could leave the transport bar only a slice of the
height it requests: the video frame was packed first and the packer shrank the
rows packed after it, so the row of four skip buttons was clipped. Display
scaling is simulated with ``tk scaling`` and the theme fonts (a real scaled
Windows display is a manual check); the factor below reproduces on the CI
display the squeeze a scaled laptop shows at that window size.
"""
from __future__ import annotations

import pytest

tk = pytest.importorskip("tkinter")
pytest.importorskip("sv_ttk")

from app import dpi  # noqa: E402
from app.dialogs import transcript_viewer as tv  # noqa: E402
from app.theme import script_fonts  # noqa: E402

# A 225 % Windows display: at the 1366x728 window this squeezes the media pane
# the same way the reported scaled laptop screens do.
_FACTOR = 2.25


@pytest.fixture
def root():
    try:
        r = tk.Tk()
    except tk.TclError as e:  # pragma: no cover - headless box
        pytest.skip(f"no Tk display: {e}")
    r.geometry("200x200+40+40")
    # ``tk scaling`` belongs to the display, not to this root: restore it so a
    # later test does not build its windows with 225 % fonts.
    scaling = r.tk.call("tk", "scaling")
    yield r
    try:
        r.tk.call("tk", "scaling", scaling)
    finally:
        r.destroy()


def _open_viewer(root, tmp_path, monkeypatch):  # noqa: ANN001, ANN002
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, ""))
    import sv_ttk

    sv_ttk.set_theme("dark", root)
    root.tk.call("tk", "scaling", _FACTOR * 96 / 72)
    script_fonts.apply_theme_fonts(root)
    monkeypatch.setattr(dpi, "_process_factor", _FACTOR)
    json_path = tmp_path / "talk.json"
    json_path.write_text('[{"start": 0.0, "end": 2.0, "text": "hello"}]', encoding="utf-8")
    media = tmp_path / "talk.mp3"
    media.write_bytes(b"")
    viewer = tv.TranscriptViewer(root, str(json_path), media_path=str(media))
    # A 1366x768 screen with the taskbar leaves the window about 728 px tall.
    viewer.geometry("1366x728+0+0")
    viewer.update()
    if not viewer.winfo_ismapped():  # pragma: no cover - headless box
        pytest.skip("requires a mapped desktop")
    return viewer


def test_skip_buttons_fully_visible_on_a_short_window(root, tmp_path, monkeypatch) -> None:
    viewer = _open_viewer(root, tmp_path, monkeypatch)
    try:
        transport = viewer._transport
        tab = transport.master
        assert transport.winfo_height() >= transport.winfo_reqheight()
        tab_bottom = tab.winfo_rooty() + tab.winfo_height()
        window_bottom = viewer.winfo_rooty() + viewer.winfo_height()
        for button in viewer._skip_btns:
            assert button.winfo_ismapped(), f"{button.cget('text')} is not mapped"
            assert button.winfo_height() >= button.winfo_reqheight(), (
                f"{button.cget('text')} is clipped to {button.winfo_height()} px "
                f"of the {button.winfo_reqheight()} px it requests"
            )
            assert button.winfo_rooty() + button.winfo_height() <= tab_bottom
            assert button.winfo_rooty() + button.winfo_height() <= window_bottom
    finally:
        viewer._on_close()
