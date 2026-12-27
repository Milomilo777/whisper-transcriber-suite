"""Exercise the picker with real widgets on a virtual display."""
import time
import tkinter as tk
from unittest.mock import Mock

import pytest

from app.dialogs.playlist_dialog import PlaylistDialog
from core.playlist import Entry


def test_floor_once():
    from app.dialogs.playlist_dialog import _selected_length

    items = [Entry("youtube", "1", "1", "中文", d) for d in (2.8, 1.2)]
    assert "0:00:04" in _selected_length(items, {0, 1})


def test_rtl_clock(monkeypatch):
    from app import i18n
    from app.dialogs.playlist_dialog import _selected_length

    monkeypatch.setattr(i18n, "rtl_marks", lambda: True)
    items = [Entry("youtube", "1", "1", "درس‌اول", 3601)]
    assert i18n.LRE + "1:00:01" + i18n.PDF in _selected_length(items, {0})


@pytest.mark.parametrize("partial", [False, True])
def test_picker_filters_without_losing_selection(tmp_path, partial):
    app = tk.Tk()
    app.withdraw()
    try:
        from core.history import HistoryDB
        from app.widgets.tabs import missing_parts_text
        app.history = None
        if partial:
            app.history = HistoryDB(tmp_path / "history.db")
            media = tmp_path / "درس‌اول.mp4"
            media.write_bytes(b"partial")
            row = app.history.insert_download("https://example.org/0")
            app.history.finish_download(row, "finished", [str(media)], media_info={"missing_parts": 2})
        app.app_config = {}
        app.download_folder_var = tk.StringVar(value=str(tmp_path))
        app.output_format_var = tk.StringVar(value="mp4")
        app.download_rate_limit_var = tk.StringVar(value="")
        app._selected_transcribe_language = lambda: "fa"
        app.download_service = Mock()
        items = [Entry("youtube", str(i), "https://example.org/" + str(i), "فیلم‌中文" * 30 + str(i), 61,
                       "Videos" if i < 250 else "Shorts") for i in range(500)]
        start = time.perf_counter()
        dialog = PlaylistDialog(app, "Course", items)
        while not dialog.ready and time.perf_counter() - start < 5:
            app.update()
            time.sleep(.01)
        app.update()
        print("picker ms", (time.perf_counter() - start)*1000)
        assert len(dialog.tree.get_children()) == 500
        assert not dialog.selected and dialog.mode.get() == "Audio" and dialog.auto.get()
        assert not dialog.captions.get()
        assert dialog.tree.set("0", "saved") == (missing_parts_text(2) if partial else "")
        assert not dialog.tree.set("1", "saved")
        if app.history is not None:
            app.history.close()
        dialog.search.set("Shorts")
        assert len(dialog.tree.get_children()) == 250
        dialog.select_all()
        assert len(dialog.selected) == 200 and min(dialog.selected) == 250
        dialog.search.set("Videos")
        dialog.toggle(1)
        assert 1 not in dialog.selected
        dialog.search.set("")
        dialog.toggle(256)
        dialog.toggle(1)
        assert len(dialog.selected) == 200 and 1 in dialog.selected
        assert "3:23:20" in dialog.count.get()
        dialog.clear()
        assert "Selected length" not in dialog.count.get()
        dialog.entries = [Entry("youtube", str(i), str(i), str(i), d)
                          for i, d in enumerate((.6, .6, float("nan"), 90000))]
        dialog.render()
        dialog.toggle(2)
        assert "Length unknown" in dialog.count.get()
        dialog.toggle(0)
        assert "<1 s" in dialog.count.get()
        dialog.search.set("1")
        dialog.select_all()
        assert "0:00:01" in dialog.count.get() and "1 unknown length" in dialog.count.get()
        dialog.search.set("")
        dialog.toggle(3)
        assert "25:00:01" in dialog.count.get()
        assert not app.download_service.mock_calls
        dialog.entries = items
        dialog.selected = (set(range(250, 450)) - {256}) | {1}
        dialog.render()
        dialog.mode.set("Audio and video")
        assert dialog.space.get()
        dialog.submit()
        end = time.monotonic() + 5
        while not app.download_service.enqueue_entries.called and time.monotonic() < end:
            app.update()
            time.sleep(.01)
        call = app.download_service.enqueue_entries.call_args
        assert call.args[0][0] == items[1] and len(call.args[0]) == 200
        assert call.kwargs["output"] == "mp4" and call.kwargs["language"] == "fa"
    finally:
        app.destroy()
