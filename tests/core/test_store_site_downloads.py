"""Store edition without the link downloader: only the built-in video tab's own episodes download."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.domain.tasks import VideoDownloadTask
from app.services import download_service as ds
from app.services.format_service import FormatService
from core import distribution, yt_dlp_update
from core.integrations import smtv, smtv_browse
from tests.core.test_smtv_audio_from_video import _format_app

EPISODE = smtv_browse.page_url("en", "v/123456.html")
OTHER = "https://www.youtube.com/watch?v=jNQXAC9IVRw"


@pytest.fixture(params=["omit", "retain"])
def policy(monkeypatch, request):
    marker = {"schema": 1, "variant": "microsoft-store", "runtime_guards": True, "download_policy": request.param}
    monkeypatch.setattr(distribution, "_store_metadata", lambda: marker)
    return request.param


def episode(url: str = EPISODE, **kw) -> smtv.SmtvEpisode:
    return smtv.SmtvEpisode(vid="123456", title="Clip", page_url=url, lang_prefix="en1", **kw)


def site_task(folder, cdn="https://example.invalid/clip.mp4", **kw) -> VideoDownloadTask:
    return VideoDownloadTask(folder=str(folder), url=EPISODE, format_label="", format_info={
        "mode": "Audio and video", "output": "mp4",
        "episode": episode(files=[smtv.SmtvFile("720p", "clip.mp4", cdn)], **kw),
        "video": {"kind": "smtv", "mode": "video-720", "quality": "720p", "url": cdn}})


def test_only_the_site_is_exempt_from_the_policy(policy):
    distribution.require_link_download(EPISODE)
    for url in ("", OTHER, smtv_browse.SITE + "/en1/", "https://example.com/en1/v/123456.html"):
        if policy == "retain":
            distribution.require_link_download(url)
        else:
            with pytest.raises(distribution.StoreFeatureUnavailable):
                distribution.require_link_download(url)


def test_an_unreadable_marker_exempts_nothing(monkeypatch):
    monkeypatch.setattr(distribution, "_store_metadata", Mock(side_effect=distribution.StoreBuildError("x")))
    with pytest.raises(distribution.StoreBuildError):
        distribution.require_link_download(EPISODE)


@pytest.mark.parametrize("policy", ["omit"], indirect=True)
def test_lookup_reads_an_episode_and_refuses_other_links(policy, monkeypatch):
    from core import offline

    monkeypatch.setattr(offline, "is_offline", lambda *_: False)
    app = _format_app()
    app.download_url_var, app.format_status_var = Mock(), Mock()
    app.format_lookup_after = None
    app.after, app.after_cancel = Mock(return_value="timer"), Mock()
    service = FormatService(app)
    service._lookup_smtv = Mock()  # type: ignore[method-assign]
    app.download_url_var.get.return_value = EPISODE
    service.schedule_lookup()
    app.after.assert_called_once_with(800, service.lookup_formats)
    service.lookup_formats()
    service._lookup_smtv.assert_called_once_with(EPISODE)
    app.download_url_var.get.return_value = OTHER
    app.after.reset_mock()
    service.schedule_lookup()
    service.lookup_formats()
    app.after.assert_not_called()
    service._lookup_smtv.assert_called_once()
    assert "Microsoft Store" in app.format_lookup_error


@pytest.mark.parametrize("policy", ["omit"], indirect=True)
def test_queue_runs_an_episode_and_refuses_everything_else(policy, tmp_path):
    app = SimpleNamespace(download_events=Queue(), log=Mock(), download_url_var=Mock())
    service = ds.DownloadService(app)
    good = site_task(tmp_path)
    assert not service._refused_store_policy(good, 0)
    link = VideoDownloadTask(folder=str(tmp_path), url=OTHER, format_label="",
                             format_info={"mode": "Audio", "output": "mp3", "audio": {"kind": "best_audio"}})
    # An episode address without the site's own file would go to the missing link downloader.
    disguised = VideoDownloadTask(folder=str(tmp_path), url=EPISODE, format_label="",
                                  format_info={"mode": "Audio", "output": "mp3", "audio": {"kind": "best_audio"}})
    for task in (link, disguised):
        assert service._refused_store_policy(task, 0)
        assert app.download_events.get_nowait()[0] == "error"
    app.download_url_var.get.return_value = EPISODE
    assert not service._refused_store_policy()
    service.enqueue_caption_only_from_form()  # captions come from the link downloader
    app.log.assert_called_once()


@pytest.mark.parametrize("policy", ["omit"], indirect=True)
def test_download_without_a_pick_says_where_to_pick(policy, monkeypatch):
    from tkinter import messagebox

    warn = Mock()
    monkeypatch.setattr(messagebox, "showwarning", warn)
    app = SimpleNamespace(log=Mock(), download_url_var=Mock())
    app.download_url_var.get.return_value = "  "
    ds.DownloadService(app).enqueue_from_form()
    text = warn.call_args.args[1]
    assert "video tab" in text and "not support" not in text and "Paste" not in text
    app.log.assert_not_called()


class _Site(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"video" * 2000
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@pytest.mark.parametrize("policy", ["omit"], indirect=True)
def test_download_saves_the_file_and_the_article(policy, tmp_path):
    server = HTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        app = SimpleNamespace(download_events=Queue(), log=Mock(), app_config={}, history=None)
        task = site_task(tmp_path, f"http://127.0.0.1:{server.server_port}/clip.mp4", transcript_text="Article text")
        ds.DownloadService(app)._run_task(task, None)
    finally:
        server.shutdown()
        server.server_close()
    events = [app.download_events.get_nowait() for _ in range(app.download_events.qsize())]
    done = [e for e in events if e[0] in ("done_full", "error")]
    assert [e[0] for e in done] == ["done_full"], events
    media = [p for p in tmp_path.iterdir() if p.suffix == ".mp4"]
    assert len(media) == 1 and media[0].stat().st_size == 10000
    assert (tmp_path / (media[0].stem + ".description.txt")).read_text(encoding="utf-8") == "Article text\n"


@pytest.mark.parametrize("policy", ["omit"], indirect=True)
def test_a_site_failure_is_reported_without_the_missing_downloader(policy, tmp_path, monkeypatch):
    app = SimpleNamespace(download_events=Queue(), log=Mock(), app_config={})
    service = ds.DownloadService(app)
    monkeypatch.setattr(service, "_run_smtv_task", Mock(side_effect=RuntimeError("site is down")))
    monkeypatch.setattr(service, "_run_media_process", Mock(side_effect=AssertionError("no yt-dlp here")))
    monkeypatch.setattr(yt_dlp_update, "begin_download", Mock(side_effect=AssertionError("no yt-dlp here")))
    monkeypatch.setattr(smtv, "youtube_watch_url", lambda _episode: OTHER)
    service._run_smtv_with_fallback(site_task(tmp_path), 0, object())
    kind, _task, message = app.download_events.get_nowait()[:3]
    assert (kind, message) == ("error", "site is down")
