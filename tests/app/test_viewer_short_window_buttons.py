"""The viewer's play, skip and Copy buttons stay visible in a short window (real Tk geometry).

Needs a mapped desktop: the tests skip themselves when the viewer cannot be mapped.
"""
import json

import pytest

tk = pytest.importorskip("tkinter")
import tkinter.ttk  # noqa: E402,F401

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
    # Restart and the system player have buttons of their own in a wide window, else they are under More.
    controls = window.play_btn.master.pack_slaves()
    assert window.play_btn in controls and window._speed_box in controls and len(controls) in (3, 4)
    return [*controls, window.seek_scale, *window._skip_btns]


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
    word, count = ("word" if script == "latin" else "گفتگو"), 700  # the narrow letters of a Linux font need so many
    viewer.segments[0].update(text=" ".join([word] * count), end=float(count), words=[
        {"word": word, "start": float(n), "end": n + 0.9} for n in range(count)])
    viewer.segments[1].update(start=count + 1.0, end=count + 2.0)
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
    viewer._update_karaoke(count - 0.5)
    viewer.update()
    assert shown(label.winfo_height() - 12)
    viewer._update_karaoke(count + 1.5)
    for _ in range(3):
        viewer.update()
    assert shown(5) and shown(label.winfo_height() - 5) and not bar.winfo_ismapped()


def _dialogue_then_paragraph():
    lines = [f"-line {n} here" for n in range(30)]
    return "\n".join(lines) + "\n" + " ".join(["everything people listen to"] * 60)


def _english_then_chinese():
    return " ".join(["everything people listen to"] * 50) + " " + "今天天气很好我们去公园散步" * 50


@pytest.mark.parametrize("make", [_dialogue_then_paragraph, _english_then_chinese])
def test_the_highlighted_word_stays_in_view_when_the_rows_differ(viewer, make):
    text = make()
    tokens = [t for word in text.split() for t in ([word] if word.isascii() else word)]
    _show(viewer, viewer.play_btn.master.master)
    _resize(viewer, 1770, 950)
    viewer.segments[0].update(text=text, end=float(len(tokens)), words=[
        {"word": t, "start": float(n), "end": n + 0.9} for n, t in enumerate(tokens)])
    viewer.segments[1].update(start=len(tokens) + 1.0, end=len(tokens) + 2.0)
    viewer.segments = list(viewer.segments)
    viewer._set_active_segment(0)
    for _ in range(3):
        viewer.update()
    label, view = viewer._words_lbl, viewer._words_lbl.master
    # The same text on a canvas, which can tell the first letter of each row.
    canvas = tk.Canvas(viewer)
    font = tk.ttk.Style(viewer).lookup("TLabel", "font") or "TkDefaultFont"
    item = canvas.create_text(0, 0, anchor="nw", font=font, width=int(str(label.cget("wraplength"))))
    line = int(viewer.tk.call("font", "metrics", font, "-displayof", str(viewer), "-linespace"))
    hidden = []
    for n in range(0, len(tokens), 3):
        viewer._update_karaoke(n + 0.5)
        viewer.update()
        shown = label.cget("text")
        canvas.itemconfigure(item, text=shown)
        rows, padding = divmod(label.winfo_reqheight(), line)
        assert rows * line > view.winfo_height(), "the caption is not long enough for this test"
        row = max(r for r in range(rows)
                  if canvas.index(item, f"@0,{r * line + line // 2}") <= shown.index("["))
        top = label.winfo_rooty() + padding // 2 + row * line
        if top < view.winfo_rooty() or top + line > view.winfo_rooty() + view.winfo_height():
            hidden.append((n, row))
    assert not hidden, f"{len(hidden)} words out of view, the first: {hidden[:5]}"
