"""A successful HTTP reply can still be a sign-in page instead of a movie."""
from email.message import Message
from io import BytesIO
from queue import Queue
from types import SimpleNamespace
from urllib.response import addinfourl

from app.domain.tasks import VideoDownloadTask
from app.services import download_service as downloads


def test_direct_download_refuses_a_login_page_with_http_200(tmp_path, monkeypatch):
    page = b"<!doctype html><html><body>Please sign in to continue</body></html>"
    headers = Message()
    headers["Content-Type"] = "text/html; charset=UTF-8"
    headers["Content-Length"] = str(len(page))
    monkeypatch.setattr(
        downloads.urllib.request, "urlopen",
        lambda request, **kw: addinfourl(BytesIO(page), headers, request.full_url, code=200),
    )
    episode = downloads.smtv_mod.SmtvEpisode("123", "Talk", "https://example.org/talk", "en")
    media = {"kind": "smtv", "mode": "video-720", "url": "https://example.org/get?file=Talk.mp4"}
    task = VideoDownloadTask(
        episode.page_url, str(tmp_path), "Video",
        {"mode": "Audio and video", "video": media, "episode": episode},
    )
    events = Queue()
    service = downloads.DownloadService(SimpleNamespace(download_events=events))

    service._run_smtv_with_fallback(task, 1, object())

    assert [kind for kind, _, _ in events.queue if kind in ("done_full", "error")] == ["error"]
    assert not list(tmp_path.iterdir())
