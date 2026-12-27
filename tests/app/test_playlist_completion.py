"""Playlist results must survive a busy main queue and delayed permission."""
import json
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.app import App
from app.dialogs import playlist_dialog as picker
from app.services import format_service as fs
from app.services.download_service import _media_stamp
from app.services.playlist_service import downloaded
from core.history import HistoryDB
from tests.app.test_link_handoff import _Var, _download_tab_app
from tests.app.test_playlist_probe import COURSE, LIST
from tests.app.test_playlist_queue import videos


@pytest.mark.parametrize("title", ["فیلم‌نامه", "العربية", "中文", "ไทย", "Tiếng Việt", "Course"])
def test_replaced_media_and_surviving_transcript(tmp_path, title):
    entries = videos(1)
    media = tmp_path / (title + ".mp3")
    media.write_bytes(b"original")
    transcript = tmp_path / (title + ".srt")
    with HistoryDB(tmp_path / "history.db") as db:
        row = db.insert_download(entries[0].url, title=title)
        db.finish_download(row, "finished", [str(media)], media_info={"stamp": _media_stamp(str(media))})
        tr = db.insert_transcription(str(media))
        db.finish_transcription(tr, "finished", [str(transcript)])
    with HistoryDB(tmp_path / "history.db") as db:
        assert downloaded(db, entries) == {("youtube", "0")}
        media.write_bytes(b"unrelated file")
        assert not downloaded(db, entries)
        transcript.write_text(title, encoding="utf8")
        assert downloaded(db, entries) == {("youtube", "0")}


@pytest.mark.parametrize("stage", ["history", "submit", "close", "shutdown", "bad-folder", "control"])
def test_picker_required_completion(tmp_path, monkeypatch, stage):
    app = _download_tab_app(LIST, pending="")
    app.history = None
    app._main_thread_calls = Queue(maxsize=2000)
    app.post_to_main = lambda fn: App.post_to_main(app, fn)
    app.download_rate_limit_var = _Var("")
    app.output_format_var = _Var("mp3")
    app._selected_transcribe_language = lambda: "fa"
    app.download_service = Mock()
    dialog = object.__new__(picker.PlaylistDialog)
    dialog.app = app
    dialog.ready = dialog.busy = False
    dialog.entries = videos(3)
    dialog.folder = _Var(str(tmp_path / "فیلم‌中文"))
    dialog.mode, dialog.auto, dialog.captions = _Var("Audio"), _Var(True), _Var(False)
    dialog.render = dialog._space = dialog._update_count = Mock()
    dialog.winfo_exists = Mock(return_value=True)
    dialog.destroy = Mock()
    workers = []
    warning = Mock()
    monkeypatch.setattr(picker, "_warn_folder", warning)
    monkeypatch.setattr(picker, "safe_thread", lambda fn, **kw: workers.append(fn))

    def finish(when):
        if stage == when:
            for _ in range(2000):
                app.post_to_main(lambda: None)
        workers.pop(0)()
        while not app._main_thread_calls.empty():
            app._main_thread_calls.get_nowait()()
        for _, callback in list(app.calls):
            callback()
        app.calls.clear()

    dialog._lookup(dialog.folder.get(), initial=True)
    finish("history")
    assert dialog.ready and dialog.selected == {0, 1, 2}
    if stage == "bad-folder":
        dialog.folder.set(str(tmp_path / "bad\0folder"))
    dialog.submit()
    dialog.submit()
    if stage == "close":
        dialog.winfo_exists.return_value = False
    app._closing = stage == "shutdown"
    finish("submit")
    if stage in {"close", "shutdown", "bad-folder"}:
        app.download_service.enqueue_entries.assert_not_called()
        if stage == "bad-folder":
            assert not dialog.busy
            warning.assert_called_once()
    else:
        assert not dialog.busy
        app.download_service.enqueue_entries.assert_called_once()
        assert app.download_service.enqueue_entries.call_args.args[0] == dialog.entries
        dialog.destroy.assert_called_once()


def test_slow_initial_lookup_keeps_newer_space_result(tmp_path, monkeypatch):
    dialog = object.__new__(picker.PlaylistDialog)
    app = dialog.app = _download_tab_app(LIST, pending="")
    app.history = None
    dialog.entries = videos(1)
    dialog.folder = _Var(str(tmp_path))
    dialog.render = dialog._space = Mock()
    dialog.winfo_exists = lambda: True
    workers = []
    monkeypatch.setattr(picker, "safe_thread", lambda fn, **kw: workers.append(fn))
    monkeypatch.setattr(picker.shutil, "disk_usage", Mock(side_effect=[
        SimpleNamespace(free=2e9), SimpleNamespace(free=1e9),
    ]))
    dialog._lookup(dialog.folder.get(), initial=True)
    dialog._lookup(dialog.folder.get(), initial=False)
    app.calls.pop(0)[1]()  # initial worker still pending
    workers.pop()()
    app.calls.pop(0)[1]()
    recent = dialog.free
    workers.pop()()
    app.calls.pop(0)[1]()
    assert dialog.ready and dialog.selected == {0}
    assert dialog.free == recent


def test_online_retry_opens_picker_without_url_edit(monkeypatch):
    app = _download_tab_app(LIST, pending="")
    app.format_events = Queue()
    app.grab_current = lambda: None
    app.open_playlist_dialog = Mock()
    app.format_service = fs.FormatService(app)
    monkeypatch.setattr(fs.offline, "is_offline", lambda: True)
    app.format_service._handle_event("formats", LIST, COURSE)
    app.open_playlist_dialog.assert_not_called()
    assert isinstance(app.format_lookup_error, fs.RefusalText)
    monkeypatch.setattr(fs.offline, "is_offline", lambda: False)
    monkeypatch.setattr("core._threads.safe_thread", lambda fn, **kw: fn())
    probe = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(COURSE)))
    monkeypatch.setattr(fs, "probe_video", probe)
    App._retry_refused_link_lookup(app)
    app.format_service.poll()
    probe.assert_called_once()
    app.open_playlist_dialog.assert_called_once()
    app.format_service._handle_event("formats", LIST, COURSE)
    app.open_playlist_dialog.assert_called_once()


def test_replacement_transcript(tmp_path):
    media = tmp_path / "درس‌اول.wav"
    text = tmp_path / "中文.txt"
    media.write_bytes(b"first")
    text.write_text("second")
    with HistoryDB(tmp_path / "history.db") as db:
        row = db.insert_download(videos(1)[0].url)
        db.finish_download(row, "finished", [str(media)], media_info={"stamp": _media_stamp(str(media))})
        media.write_bytes(b"second")
        tr = db.insert_transcription(str(media))
        db.finish_transcription(tr, "finished", [str(text)], run_options={"task": "transcribe"})
    with HistoryDB(tmp_path / "history.db") as db:
        assert not downloaded(db, videos(1))


def test_incomplete_playlist(tmp_path):
    media = tmp_path / "درس‌اول.wav"
    text = tmp_path / "ไทย.txt"
    media.write_bytes(b"part")
    text.write_text("part")
    with HistoryDB(tmp_path / "history.db") as db:
        row = db.insert_download(videos(1)[0].url)
        info = {"stamp": _media_stamp(str(media)), "missing_parts": 2}
        db.finish_download(row, "finished", [str(media)], media_info=info)
        tr = db.insert_transcription(str(media))
        db.finish_transcription(tr, "finished", [str(text)])
        assert not downloaded(db, videos(1))
        missing = {}
        assert not downloaded(db, videos(1), missing)
        assert missing == {("youtube", "0"): 2}
        media.unlink()
        assert not downloaded(db, videos(1))
