"""The viewer's play, skip and Copy buttons stay visible in a short window (real Tk geometry).

Needs a mapped desktop: the tests skip themselves when the viewer cannot be mapped.
"""
import json

import pytest

tk = pytest.importorskip("tkinter")

from app.dialogs import transcript_viewer as tv  # noqa: E402

SEGMENTS = [
    {"start": 0.0, "end": 1.5, "text": "Hello world", "speaker": "Speaker 00"},
    {"start": 1.5, "end": 3.0, "text": "Second segment", "speaker": "Speaker 01"},
]


@pytest.fixture
def viewer(tmp_path, monkeypatch):
    # No embedded player: the red "not available" note shows under the buttons, the tallest
    # layout the media tab has.
    monkeypatch.setattr(tv, "_try_load_vlc", lambda: (None, "Embedded playback is not available. " * 3))
    json_path = tmp_path / "demo.json"
    json_path.write_text(json.dumps(SEGMENTS, ensure_ascii=False), encoding="utf-8")
    root = tk.Tk()
    root.withdraw()
    try:
        window = tv.TranscriptViewer(root, str(json_path))
        try:
            root.deiconify()
            window.deiconify()
            window.update()
            if not window.winfo_ismapped():
                pytest.skip("requires a mapped desktop")
            # A long active segment makes the word line under the buttons several lines tall.
            window._words_lbl.configure(text="word " * 40)
            window.update()
            yield window
        finally:
            window._on_close()
    finally:
        root.destroy()


def _resize(window, width, height):
    window.minsize(1, 1)  # the viewer's own minimum would hide the short sizes
    window.geometry(f"{width}x{height}")
    for _ in range(3):
        window.update()


def _squeeze(window, tab, deficit):
    """Make the window so short that ``tab`` has ``deficit`` px less than its content asks for."""
    window.update()
    excess = tab.winfo_height() - (tab.winfo_reqheight() - deficit)
    _resize(window, window.winfo_width(), window.winfo_height() - excess)
    assert tab.winfo_height() < tab.winfo_reqheight(), "the window is not shorter than the tab needs"


def _show(window, tab):
    window._right_notebook.select(tab)
    window.update()


def _assert_whole(widget, window, tab):
    name = f"{widget.winfo_class()} {widget}"
    assert widget.winfo_ismapped(), f"{name} is not shown"
    assert widget.winfo_height() >= widget.winfo_reqheight(), f"{name} is cut at the bottom"
    bottom = widget.winfo_rooty() + widget.winfo_height()
    assert bottom <= tab.winfo_rooty() + tab.winfo_height(), f"{name} is outside the tab"
    assert bottom <= window.winfo_rooty() + window.winfo_height(), f"{name} is outside the window"


def _media_buttons(window):
    controls = window.play_btn.master
    return [*controls.winfo_children(), window.seek_scale, *window._skip_btns]


def test_media_buttons_stay_visible_when_the_window_is_squeezed(viewer):
    tab = viewer.play_btn.master.master
    _show(viewer, tab)
    # From the top of the skip buttons to the bottom of the tab: the rows to keep in view.
    kept = tab.winfo_rooty() + tab.winfo_height() - viewer._skip_btns[0].winfo_rooty()
    assert 0 < kept < 250, kept
    # Short enough that the rows packed after the video frame would be cut through the skip buttons.
    _squeeze(viewer, tab, kept + 4)
    for button in _media_buttons(viewer):
        _assert_whole(button, viewer, tab)
    # The video frame gave up the room, not the buttons.
    assert viewer.video_canvas.winfo_height() < 300
    assert viewer.video_canvas.winfo_rooty() < viewer.play_btn.winfo_rooty()


@pytest.mark.parametrize("size", ["minimum", "1000x700"])
def test_media_buttons_stay_visible_at_the_usual_short_sizes(viewer, size):
    tab = viewer.play_btn.master.master
    if size == "minimum":
        width, height = viewer.minsize()
    else:
        width, height = 1000, 700
    _resize(viewer, width, height)
    _show(viewer, tab)
    for button in _media_buttons(viewer):
        _assert_whole(button, viewer, tab)


def test_copy_result_button_stays_visible_when_the_window_is_squeezed(viewer):
    tab = viewer._ai_copy_btn.master
    _show(viewer, tab)
    kept = tab.winfo_rooty() + tab.winfo_height() - viewer._ai_copy_btn.winfo_rooty()
    assert 0 < kept < 100, kept
    _squeeze(viewer, tab, kept + 40)
    _assert_whole(viewer._ai_copy_btn, viewer, tab)
    # The result box gave up the room, not the button.
    assert viewer._ai_result_text.master.winfo_rooty() < viewer._ai_copy_btn.winfo_rooty()


@pytest.mark.parametrize("script", ["latin", "persian"])
@pytest.mark.parametrize("size", [(1770, 950), (1100, 620)])
def test_a_very_long_caption_leaves_the_player_its_place(viewer, monkeypatch, size, script):
    tab = viewer.play_btn.master.master
    _show(viewer, tab)
    _resize(viewer, *size)
    word = "word" if script == "latin" else "گفتگو"
    viewer.segments[0].update(text=" ".join([word] * 400), end=400.0, words=[
        {"word": word, "start": float(n), "end": n + 0.9} for n in range(400)])
    viewer.segments[1].update(start=401.0, end=402.0)
    viewer.segments = list(viewer.segments)  # a new list: the times are read again
    label, view = viewer._words_lbl, viewer._words_lbl.master

    def shown(y):
        """Is this height of the text (from its top) inside the visible part?"""
        return view.winfo_rooty() <= label.winfo_rooty() + y <= view.winfo_rooty() + view.winfo_height()

    viewer._set_active_segment(0)
    for _ in range(3):
        viewer.update()
    for button in _media_buttons(viewer):
        _assert_whole(button, viewer, tab)
    assert label.winfo_reqheight() > view.winfo_height(), "the caption is not long enough for this test"
    assert viewer.video_canvas.winfo_height() > 60 or size[1] < 900
    assert shown(5) and not shown(label.winfo_height() - 5)
    bar = viewer._caption._bar
    assert bar.winfo_ismapped()
    viewer._caption._on_bar("moveto", "1.0")
    viewer.update()
    assert shown(label.winfo_height() - 5) and not shown(5)

    viewer._set_active_segment(None)
    viewer._set_active_segment(0)  # a caption starts at its top
    viewer.update()
    assert shown(5)

    # The highlighted word is followed, and a short caption has no scrollbar.
    viewer._update_karaoke(0.5)
    viewer.update()
    assert shown(5)
    viewer._update_karaoke(399.5)
    viewer.update()
    assert shown(label.winfo_height() - 12)
    viewer._update_karaoke(401.5)
    for _ in range(3):
        viewer.update()
    assert shown(5) and shown(label.winfo_height() - 5) and not bar.winfo_ismapped()
