"""Read again compares the displayed words without changing the editable transcript."""
import sys
import tkinter as tk

import pytest

from app import dpi, i18n, rtl_shaping
from app.dialogs import transcript_viewer as tv, viewer_reread as rr
from app.widgets import reading_text as rt
from core import config, reread


@pytest.fixture
def viewer(monkeypatch):
    root = tk.Tk()
    root.withdraw()
    root.app_config = config.load_config(fetch_online=False)
    win = tk.Toplevel(root)
    win.media_path = "گفت‌وگو.mp3"
    win._chosen_audio_track = lambda: 0
    win._app_config = lambda: root.app_config
    win._insert_reading_text = tv.TranscriptViewer._insert_reading_text
    monkeypatch.setattr(rr.Compare, "background", lambda *_a, **_kw: None)
    try:
        yield win
    finally:
        root.destroy()


def dialog(viewer, *lines):
    cues = [dict(start=i, end=i + 1, text=text) for i, text in enumerate(lines)]
    win = rr.Compare(viewer, reread.Selection(cues, list(range(len(lines)))))
    win.update()
    return win


def test_resized_comparison_reopens_from_disk(viewer, monkeypatch):
    win = dialog(viewer, "one")
    assert all(win.resizable())
    assert win.winfo_width() >= min(850, dpi.scaled_size(win, 960, 540)[0])
    width, height = win.winfo_width() - 40, win.winfo_height() - 32
    win.geometry(f"{width}x{height}")
    win.update()
    size = win.winfo_width(), win.winfo_height()
    win.destroy()
    viewer.master.app_config = config.load_config(fetch_online=False)
    reopened = dialog(viewer, "two")
    assert (reopened.winfo_width(), reopened.winfo_height()) == size
    reopened.destroy()
    monkeypatch.setattr(dpi, "work_area", lambda _w: (0, 0, 800, 500, False))
    fitted = dialog(viewer, "three")
    assert fitted.winfo_width() <= 800 and fitted.winfo_height() <= 500


def test_bad_size_or_unmapped_dialog_preserves_profile(viewer):
    viewer.master.app_config["viewer_reread_size"] = [True, "9000"]
    win = dialog(viewer, "one")
    assert win.winfo_width() >= min(850, dpi.scaled_size(win, 960, 540)[0])
    win.withdraw()
    win.destroy()
    assert viewer.master.app_config["viewer_reread_size"] == [True, "9000"]


@pytest.mark.parametrize("old,new,marked", [
    ("one 🙂 pear, three", "one 🙂 peach, three", ["peach"]),
    ("come back", "come right back!", ["right", "!"]),
    ("we're here", "we're here", []),
    ("we can now", "we can't now", ["can't"]),
    ("เห็น แมว", "เห็น ปลา", ["ปลา"]),
    ("永遠漂亮", "永遠美麗", ["美麗"]),
    ("tôi đi", "tôi về", ["về"]),
    ("what?", "what!", ["!"]),
    ("they  agree", "they agree", []),
])
def test_only_changed_words_are_marked(viewer, old, new, marked):
    win = dialog(viewer, old, "keep", "silent")
    win.compared([(.1, .8, new), (1.2, 1.7, "keep")])
    ranges = iter(win.new.tag_ranges("changed"))
    assert [win.new.get(a, b) for a, b in zip(ranges, ranges)] == marked
    assert not win.old.tag_ranges("changed")
    assert win.preview[0].text == new and win.part.rows[0]["text"] == old
    win.fill(win.new, [])
    assert not win.new.tag_ranges("changed")


@pytest.mark.parametrize("shaping", [True, False])
def test_joined_words_survive_copy_and_rewrap(viewer, monkeypatch, shaping):
    here = {sys.platform}
    if shaping:
        pytest.importorskip("arabic_reshaper")
        pytest.importorskip("bidi")
    for module in (i18n, rtl_shaping, tv):
        monkeypatch.setattr(module, "SHAPED_PLATFORMS", here if shaping else set())
    for module in (i18n, rt):
        monkeypatch.setattr(module, "RTL_PLATFORMS", set() if shaping else here)
    before = "امروز به خانه می‌روم و صبح فردا برمی‌گردم"
    after = before.replace("می‌روم", "می‌آیم")
    win = dialog(viewer, before)
    win.compared([(.1, .9, after)])
    box = win.new
    for width in (900, 640):
        win.geometry(f"{width}x420")
        win.update()
        assert rt.RTL_TAG in box.tag_names("1.0")
        if shaping:
            shaped = box.shaped
            shaped._lay_out()
            places = {p for n, line in enumerate(shaped._lines)
                      for j, p in enumerate(line.places)
                      if "changed" in box.tag_names(shaped._column(n, j))}
            assert places and all(after.index("می‌آیم") <= p < after.index("می‌آیم") + len("می‌آیم")
                                  for p in places)
        else:
            # Tk draws the halves of a line split by a style tag in the wrong order.
            assert not box.tag_ranges("changed")
            assert "‹می‌آیم›" in box.get("1.0", "end")
        box.select_all()
        assert rt._selected(box, box._parts) == after + "\n"


@pytest.mark.parametrize("end", ["last", ""])
def test_long_reading_does_not_mark_frequent_words_that_stayed(end):
    old = "first " + "away we go " * 90 + end
    new = "first " + "away we go " * 30 + "away you go " + "away we go " * 59 + end
    assert [new[a:b] for a, b in rr._changes(old, new)] == ["you"]


def test_mixed_cues_retain_their_own_offsets_and_clear_stale_tags(viewer):
    win = dialog(viewer, "first one", "نقش اول", "last one")
    win.compared([(.1, .8, "first two"), (1.1, 1.9, "نقش دوم"), (2.2, 2.7, "last three")])
    for i, start in ((0, 6), (2, 5)):
        assert "changed" in win.new.tag_names(f"line{i}.first+{start}c")
        assert "changed" not in win.new.tag_names(f"line{i}.first+{start - 1}c")
    win.compared([(.1, .8, "first one"), (1.1, 1.9, "نقش اول"), (2.2, 2.7, "last one")])
    win.geometry("710x440")
    win.update()
    if win.new.shaped:
        win.new.shaped._lay_out()
    assert not win.new.tag_ranges("changed")


def test_unavailable_settings_do_not_trap_the_comparison(viewer, monkeypatch):
    def locked(*args):
        raise config.ConfigBusyError("busy")

    win = dialog(viewer, "first")
    monkeypatch.setattr(rr, "update_config", locked)
    win.geometry("780x425")
    win.update()
    size = win.winfo_width(), win.winfo_height()
    win.destroy()
    again = dialog(viewer, "next")
    assert (again.winfo_width(), again.winfo_height()) == size
