"""Exercise the picker with real widgets on a virtual display."""
import time
import tkinter as tk
from unittest.mock import Mock

from app.dialogs.playlist_dialog import PlaylistDialog
from core.playlist import Entry


def test_picker_filters_without_losing_selection(tmp_path):
    app = tk.Tk()
    app.withdraw()
    try:
        app.history = None
        app.app_config = {}
        app.download_folder_var = tk.StringVar(value=str(tmp_path))
        app.output_format_var = tk.StringVar(value="mp4")
        app.download_rate_limit_var = tk.StringVar(value="")
        app._selected_transcribe_language = lambda: "fa"
        app.download_service = Mock()
        app.post_to_main = lambda fn: callbacks.append(fn)
        callbacks = []
        items = [Entry("youtube", str(i), "https://example.org/" + str(i), "فیلم‌中文" * 30 + str(i), 61,
                       "Videos" if i < 250 else "Shorts") for i in range(500)]
        start = time.perf_counter()
        dialog = PlaylistDialog(app, "Course", items)
        while not callbacks and time.perf_counter() - start < 5:
            app.update()
            time.sleep(.01)
        while callbacks:
            callbacks.pop(0)()
        app.update()
        print("picker ms", (time.perf_counter() - start)*1000)
        assert len(dialog.tree.get_children()) == 500
        assert not dialog.selected and dialog.mode.get() == "Audio" and dialog.auto.get()
        assert not dialog.captions.get()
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
        dialog.mode.set("Audio and video")
        assert dialog.space.get()
        dialog.submit()
        end = time.monotonic() + 5
        while not app.download_service.enqueue_entries.called and time.monotonic() < end:
            while callbacks:
                callbacks.pop(0)()
            app.update()
            time.sleep(.01)
        call = app.download_service.enqueue_entries.call_args
        assert call.args[0][0] == items[1] and len(call.args[0]) == 200
        assert call.kwargs["output"] == "mp4" and call.kwargs["language"] == "fa"
    finally:
        app.destroy()
