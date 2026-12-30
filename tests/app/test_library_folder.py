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
    if language != "en":
        side.unlink()
        side = media.with_suffix(".fa.vtt" if language == "fa" else ".de.srt")
        side.write_text(("WEBVTT\n\n" if language == "fa" else "") +
                        "1\n00:00:00.000 --> 00:00:01.000\nfirst\n\n2\n00:00:08.750 --> 00:00:09.000\nمی‌روم", encoding="utf8")
    bad = folder / "bad.wav"
    bad.write_bytes(b"media")
    bad.with_suffix(".json").write_text("[]")
    monkeypatch.setattr("tkinter.filedialog.askdirectory", lambda **kw: str(folder))
    ask = Mock(side_effect=[False, True])
    monkeypatch.setattr("tkinter.messagebox.askyesno", ask)
    sample = Mock()
    monkeypatch.setattr("core.media_audio.start_recording_samples", sample)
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
        until(lambda: not bar.busy)
        root.update()
        assert dialog._open_btn.winfo_ismapped()
        assert not any(isinstance(w, tk.Toplevel) for w in dialog.winfo_children())
        assert bar.queue_btn.winfo_ismapped() and bar.skipped.winfo_ismapped()
        assert "bad.json" in str(bar.skipped.item("0", "values"))
        assert not ask.called
        bar.queue_btn.invoke()
        assert not root._bulk_enqueue.called
        bar.queue_btn.invoke()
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
        sample.assert_not_called()
        assert args.args[1] == str(side) + ("" if language == "en" else ".json")
        assert set(folder.iterdir()) == {media, side, missing, bad, bad.with_suffix(".json")}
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
        media.write_bytes(b"other file")
        callbacks.pop()()
        monkeypatch.delattr(dialog, "_run_worker")
        until(lambda: not bar.busy)
        assert not dialog._hits and opened.call_count == 1
        bar.forget_btn.invoke()
        until(lambda: not bar.busy)
        assert not lib.current() and side.exists() and media.read_bytes() == b"other file"
    finally:
        root.destroy()
        i18n.set_language(old)


def test_reindexed_media_cannot_reuse_old_player(tmp_path, monkeypatch):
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
        lib.refresh(scope, Event())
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
    media.write_bytes(b"other file")
    tv.open_viewer(None, str(side), prepared=prepared, search_hit=hit())
    assert viewer._seek_to.call_count == 1
    tv.notify.assert_called_once()


def test_defer_sound_until_play(monkeypatch):
    from app.dialogs import viewer_sound
    monkeypatch.setattr(viewer_sound, "SoundPlayer", Mock())
    prepare = Mock(return_value=("movie.mp4", 0, 60000))
    monkeypatch.setattr(viewer_sound, "prepare", prepare)
    for play in (False, True):
        sound = viewer_sound.Playback()
        sound.open("movie.mp4", None, 8750, defer=True)
        assert not sound.ready.wait(.1)
        if play:
            sound.play()
        else:
            sound.close()
        assert sound.ready.wait(3)
        assert prepare.call_count == int(play)
        if play:
            sound.poll()
            sound.child.open.assert_called_once_with("movie.mp4", 0, 8750)
            sound.close()


def test_defer_vlc_and_picture_probe(monkeypatch):
    from app.dialogs import transcript_viewer as tv

    viewer = tv.TranscriptViewer.__new__(tv.TranscriptViewer)
    viewer.vlc_instance = Mock()
    viewer.vlc_mod = Mock()
    viewer.vlc_player = Mock()
    viewer.media_path = "movie.mp4"
    viewer._caption = Mock()
    viewer._apply_speed = Mock()
    viewer._defer_media = True
    viewer._pending_seek_ms = 8750
    viewer._playback_audio_track = None
    viewer._sound = None
    viewer.after = Mock()
    thread = Mock()
    monkeypatch.setattr(tv.threading, "Thread", thread)
    viewer._fit_recording()
    thread.assert_not_called()
    viewer._load_media()
    viewer._vlc_media.parse_with_options.assert_not_called()
    viewer._vlc_media.add_option.assert_called_once_with(":start-time=8.750")
    viewer._defer_media = False
    viewer._load_media()
    viewer._vlc_media.parse_with_options.assert_called_once()
