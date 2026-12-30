"""Windowed tests run under a virtual display."""
import time
import tkinter as tk
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("language", ["en", "de", "fa"])
def test_folder_to_viewer(tmp_path, monkeypatch, language):
    monkeypatch.setenv("WTS_UI_LANGUAGE", language)
    from app import i18n
    old = i18n.current_language()
    i18n.set_language(language)
    from app.dialogs import search_dialog, transcript_viewer
    from core import library_index as lib, search
    monkeypatch.setattr(search, "reindex_all_history", lambda **kw: None)
    monkeypatch.setattr(lib, "user_data_dir", lambda: tmp_path)
    root = tk.Tk()
    root._bulk_enqueue = Mock()
    folder = tmp_path / "گفت‌وگو"
    folder.mkdir()
    media = folder / "例.mp4"
    media.write_bytes(b"media")
    missing = folder / "empty.wav"
    missing.write_bytes(b"new audio")
    side = media.with_suffix(".json")
    side.write_text('[{"start":0,"end":1,"text":"first"},{"start":8.75,"end":9,"text":"می‌روم"}]', encoding="utf-8")
    monkeypatch.setattr("tkinter.filedialog.askdirectory", lambda **kw: str(folder))
    windows = []
    original = transcript_viewer.open_viewer

    def open_actual(*args, **kwargs):
        windows.append(original(*args, **kwargs))

    monkeypatch.setattr(transcript_viewer.TranscriptViewer, "_init_vlc_player", lambda self: None)
    monkeypatch.setattr(transcript_viewer.TranscriptViewer, "_seek_to", Mock())
    opened = Mock(side_effect=open_actual)
    monkeypatch.setattr(transcript_viewer, "open_viewer", opened)
    dialog = search_dialog.SearchDialog(root)

    def until(check):
        start = time.monotonic()
        while not check():
            root.update()
            time.sleep(.01)
            assert time.monotonic() - start < 12

    try:
        search_dialog.open_search_dialog(root)
        assert [w for w in root.winfo_children() if isinstance(w, search_dialog.SearchDialog)] == [dialog]
        bar = dialog.library
        until(lambda: not dialog._reindexing)
        bar._begin()
        bar.cancel_btn.invoke()
        assert bar.cancel.is_set()
        bar.loaded(None)
        bar.add_btn.invoke()
        until(lambda: bar.review is not None)
        assert not bar.review.tree.selection()
        bar.review.tree.selection_set("0")
        until(lambda: bar.review.accept.instate(["!disabled"]))
        bar.review.accept.invoke()
        until(lambda: bar.review is not None)
        bar.review.tree.selection_set("0")
        until(lambda: bar.review.accept.instate(["!disabled"]))
        bar.review.accept.invoke()
        until(lambda: not bar.busy)
        root._bulk_enqueue.assert_called_once()
        paths, = root._bulk_enqueue.call_args.args
        assert paths == [str(missing)]
        assert root._bulk_enqueue.call_args.kwargs["folder"]
        check = root._bulk_enqueue.call_args.kwargs["still_selected"]
        assert check(str(missing))
        missing.write_bytes(b"replacement")
        assert not check(str(missing))
        dialog.query_var.set("میروم")
        dialog._run_search()
        until(lambda: dialog._hits)
        dialog.tree.focus("0")
        dialog._open_selected()
        until(lambda: opened.called)
        args = opened.call_args
        assert args.args[1] == str(side)
        assert args.kwargs["media_path"] == args.kwargs["prepared"].media == str(media)
        assert args.kwargs["initial_seek_seconds"] == 8.75
        assert args.kwargs["initial_segment_index"] == 1
        assert not args.kwargs["allow_media_guess"]
        viewer, = windows
        assert viewer.media_path == str(media) and viewer.tree.selection() == ("1",)
        viewer._seek_to.assert_called_with(8.75)
        viewer._on_close()
        # Swap after verification, before the main thread consumes its callback.
        callbacks = []
        monkeypatch.setattr(dialog, "_run_worker", lambda name, work, failed: callbacks.append(work()))
        dialog._open_selected()
        media.write_bytes(b"other")
        callbacks.pop()()
        monkeypatch.delattr(dialog, "_run_worker")
        until(lambda: not bar.busy)
        assert not dialog._hits and opened.call_count == 1
        bar.forget_btn.invoke()
        until(lambda: not bar.busy)
        assert not lib.current() and side.exists() and media.read_bytes() == b"other"
    finally:
        root.destroy()
        i18n.set_language(old)


def test_reconfirmed_media_cannot_reuse_old_player(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.dialogs import transcript_viewer as tv
    from core import library_index as lib
    from threading import Event

    monkeypatch.setattr(lib, "user_data_dir", lambda: tmp_path)
    scope = lib.add(tmp_path)
    side = tmp_path / "clip.json"
    side.write_text('[{"start":3.75,"end":4,"text":"hello"}]')
    media = side.with_suffix(".mp4")
    media.write_bytes(b"first")

    def hit():
        lib.confirm(scope, lib.refresh(scope, Event()).pending, Event())
        return lib.search(scope, "hello")[0]

    first = hit()
    prepared = tv.prepare_transcript(str(side), None)
    from dataclasses import replace
    prepared = replace(prepared, media=str(media), linked=True)
    viewer = SimpleNamespace(winfo_exists=lambda: True, _library_pair=first.pair_id, _ear=None,
                             _dirty=False, _disk_stamp=prepared.stamp, media_path=str(media),
                             segments=[dict(text="hello", start=3.75)], _seek_to=Mock(),
                             _select_segment_near=Mock())
    monkeypatch.setattr(tv, "_OPEN_VIEWERS", {prepared.key: viewer})
    monkeypatch.setattr(tv, "notify", Mock())
    tv.open_viewer(None, str(side), prepared=prepared, search_hit=first)
    viewer._seek_to.assert_called_once_with(3.75)
    media.write_bytes(b"other")
    tv.open_viewer(None, str(side), prepared=prepared, search_hit=hit())
    assert viewer._seek_to.call_count == 1
    tv.notify.assert_called_once()
