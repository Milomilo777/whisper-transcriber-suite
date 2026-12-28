"""A lookup can open the picker, never silently enqueue a collection."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.services import format_service as fs
from tests.app.test_link_handoff import _download_tab_app, _PAYLOAD


LIST = "https://www.youtube.com/playlist?list=PLcourse"
WATCH = "https://www.youtube.com/watch?v=abcdefghijk&list=PLcourse"
COURSE = {"title": "Course", "entries": [
    {"id": "1", "url": "https://example.org/video/1"},
    {"id": "2", "url": "https://example.org/video/2"},
]}


@pytest.mark.parametrize("pending", [LIST, ""])
def test_collection_opens_once_from_either_tab(monkeypatch, pending):
    monkeypatch.setattr(fs.offline, "is_offline", lambda: False)
    app = _download_tab_app(LIST, pending=pending)
    app.grab_current = lambda: None
    app.open_playlist_dialog = Mock()
    service = fs.FormatService(app)
    for _ in range(2):
        service._handle_event("formats", LIST, COURSE)
    app.open_playlist_dialog.assert_called_once()
    url, title, entries = app.open_playlist_dialog.call_args.args
    assert (url, title, [e.id for e in entries]) == (LIST, "Course", ["1", "2"])
    assert not app.pending_link_start and not app.calls
    assert not app.audio_format_map and not app.video_format_map


def test_grab_wait_does_not_open_a_stale_result(monkeypatch):
    monkeypatch.setattr(fs.offline, "is_offline", lambda: False)
    app = _download_tab_app(LIST, pending=LIST)
    app.grab_current = lambda: object()
    app.open_playlist_dialog = Mock()
    service = fs.FormatService(app)
    service._handle_event("formats", LIST, COURSE)
    app.open_playlist_dialog.assert_not_called()
    assert not app.pending_link_start
    _, retry = app.calls.pop()
    app.grab_current = lambda: None
    app.download_url_var.set(WATCH)
    retry()
    app.open_playlist_dialog.assert_not_called()


def test_native_modal_waits_and_rechecks_offline(monkeypatch):
    app = _download_tab_app(LIST, pending=LIST)
    app.grab_current = Mock(side_effect=[KeyError("native"), None])
    app.open_playlist_dialog = Mock()
    service = fs.FormatService(app)
    service._handle_event("formats", LIST, COURSE)
    app.open_playlist_dialog.assert_not_called()
    _, retry = app.calls.pop()
    monkeypatch.setattr(fs.offline, "is_offline", lambda: True)
    retry()
    assert isinstance(app.format_lookup_error, fs.RefusalText)
    app.open_playlist_dialog.assert_not_called()


@pytest.mark.parametrize("url", [WATCH, "https://youtu.be/abcdefghijk?list=PLcourse",
                                 "https://youtube.com/shorts/abcdefghijk?list=PLcourse"])
def test_watch_keeps_formats_and_cannot_open_a_collection(url):
    app = _download_tab_app(url, pending=url)
    app.grab_current = lambda: None
    app.open_playlist_dialog = Mock()
    app.add_download = Mock()
    service = fs.FormatService(app)
    service._handle_event("formats", url, dict(_PAYLOAD, id="abcdefghijk", playlist_count=32))
    assert app.current_video_key == ("youtube", "abcdefghijk") and app.current_video_key_url == url
    _, start = app.calls.pop()
    start()
    app.add_download.assert_called_once()
    assert any(value.get("format_id") == "0" for value in app.audio_format_map.values())
    service._handle_event("formats", url, COURSE)
    app.open_playlist_dialog.assert_not_called()


def test_probe_is_flat_bounded_and_single_video_wins(monkeypatch):
    app = SimpleNamespace(yt_dlp_path=lambda: "yt-dlp", bin_path=lambda: "", entry_file=__file__)
    monkeypatch.setattr(fs.yt_dlp_update, "wait_while_updating", Mock())
    monkeypatch.setattr(fs, "yt_dlp_js_args", lambda path: [])
    monkeypatch.setattr(fs.offline, "is_offline", lambda: False)
    run = Mock()
    monkeypatch.setattr(fs.yt_dlp_update, "run_killing_tree", run)
    for url in (LIST, WATCH):
        fs.probe_video(app, url, [], collection=True)
        command = run.call_args.args[0]
        assert "--no-playlist" in command and "--yes-playlist" not in command
        assert command[-2:] == ["--", url]
        if url == LIST:
            assert "--flat-playlist" in command
            assert command[command.index("--playlist-items") + 1] == "1:500"
    fs.probe_video(app, WATCH, [])
    assert "--flat-playlist" not in run.call_args.args[0]
    monkeypatch.setattr(fs.offline, "is_offline", lambda: True)
    with pytest.raises(fs.offline.OfflineModeError):
        fs.probe_video(app, LIST, [], collection=True)
    assert run.call_count == 3
    monkeypatch.setattr(fs.offline, "is_offline", lambda: False)
    monkeypatch.setattr(fs.distribution, "require_link_download",
                        Mock(side_effect=fs.distribution.StoreFeatureUnavailable("Unavailable")))
    with pytest.raises(fs.distribution.StoreFeatureUnavailable):
        fs.probe_video(app, LIST, [], collection=True)
    assert run.call_count == 3

@pytest.mark.parametrize("page,title", [(None, "خانه‌ام"), (LIST, "العربية"), (WATCH, "中文")])
@pytest.mark.parametrize("flat", [False, True])
def test_single_video_wrapper_preserves_pasted_link(monkeypatch, page, title, flat):
    monkeypatch.setattr(fs.offline, "is_offline", lambda: False)
    link = "https://example.org/article"
    app = _download_tab_app(link, pending=link)
    app.grab_current = lambda: None
    app.open_playlist_dialog = Mock()
    app.add_download = Mock()
    child = dict({} if flat else _PAYLOAD, title=title, id="clip", url="https://cdn.example.org/movie")
    if page:
        child["webpage_url"] = page
    fs.FormatService(app)._handle_event("formats", link, {
        "_type": "playlist" if flat else "multi_video", "entries": [child],
    })
    app.open_playlist_dialog.assert_not_called()
    (_, start), = app.calls
    start()
    app.add_download.assert_called_once()
    assert app.current_video_title == title and app.current_video_id == "clip"
    assert app.current_video_key_url == app.download_url_var.get() == link
    if not flat:
        assert any(v.get("format_id") == "0" for v in app.audio_format_map.values())


def test_one_live_video_with_formats_is_still_one_video():
    live = dict(_PAYLOAD, id="live", is_live=True, live_status="is_live")
    assert fs.single_video({"_type": "multi_video", "entries": [live]}) is live


@pytest.mark.parametrize("extra", [{"playlist_count": 2}, {"entries": [COURSE["entries"][0], None]},
                                   {"entries": [dict(COURSE["entries"][0], availability="private")]}])
def test_one_visible_entry_is_not_proof_of_one_video(monkeypatch, extra):
    monkeypatch.setattr(fs.offline, "is_offline", lambda: False)
    app = _download_tab_app(LIST, pending=LIST)
    app.grab_current = lambda: None
    app.open_playlist_dialog = Mock()
    fs.FormatService(app)._handle_event("formats", LIST, {"entries": COURSE["entries"][:1], **extra})
    assert not app.calls and not app.pending_link_start
