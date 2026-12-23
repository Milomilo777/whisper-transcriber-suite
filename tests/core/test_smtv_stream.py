"""Hermetic tests for SMTV chunked-download truncation handling.

A CDN that drops the connection mid-transfer returns a clean empty
``read()`` with no exception. Without a Content-Length check the partial
file was renamed to the final name and auto-transcribed — a silent
corruption. ``_stream_smtv_file`` now raises when fewer than
Content-Length bytes arrive. These tests fake ``urlopen`` so no network
is touched.
"""
from __future__ import annotations

import queue
import socket
import threading
import time
import types
import urllib.request

import pytest

from app.services.download_service import DownloadService


class _FakeResp:
    def __init__(self, body_chunks, content_length):
        self._chunks = list(body_chunks)
        self.headers = (
            {"Content-Length": str(content_length)}
            if content_length is not None else {}
        )

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read1(self, _n):
        return self._chunks.pop(0) if self._chunks else b""


def _svc():
    app = types.SimpleNamespace(download_events=queue.Queue())
    return DownloadService(app)  # type: ignore[arg-type]


def _patch_urlopen(monkeypatch, resp):
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=None: resp
    )


def test_stream_smtv_raises_on_truncated_download(tmp_path, monkeypatch):
    # Server promises 1000 bytes but the connection closes after 500.
    _patch_urlopen(monkeypatch, _FakeResp([b"x" * 500], content_length=1000))
    task = types.SimpleNamespace(cancelled=False)
    dest = str(tmp_path / "clip.mp4.part")
    with pytest.raises(RuntimeError, match="truncated"):
        _svc()._stream_smtv_file(task, "http://cdn/clip.mp4", dest)


def test_stream_smtv_accepts_complete_download(tmp_path, monkeypatch):
    _patch_urlopen(
        monkeypatch, _FakeResp([b"x" * 600, b"x" * 400], content_length=1000)
    )
    task = types.SimpleNamespace(cancelled=False)
    dest = str(tmp_path / "clip.mp4.part")
    _svc()._stream_smtv_file(task, "http://cdn/clip.mp4", dest)  # no raise
    with open(dest, "rb") as f:
        assert f.read() == b"x" * 1000


def test_stream_smtv_unknown_length_is_accepted(tmp_path, monkeypatch):
    # No Content-Length: truncation is undetectable, so don't false-alarm.
    _patch_urlopen(monkeypatch, _FakeResp([b"x" * 300], content_length=None))
    task = types.SimpleNamespace(cancelled=False)
    dest = str(tmp_path / "clip.mp4.part")
    _svc()._stream_smtv_file(task, "http://cdn/clip.mp4", dest)  # no raise


def test_stream_smtv_cancel_is_not_reported_as_truncation(tmp_path, monkeypatch):
    # Cancelled before completion must return cleanly, NOT raise truncated.
    _patch_urlopen(monkeypatch, _FakeResp([b"x" * 500], content_length=1000))
    task = types.SimpleNamespace(cancelled=True)
    dest = str(tmp_path / "clip.mp4.part")
    _svc()._stream_smtv_file(task, "http://cdn/clip.mp4", dest)  # no raise


def test_stream_refuses_split_html_with_generic_content_type(tmp_path, monkeypatch):
    response = _FakeResp([b"\xef\xbb\xbf \n<!DO", b"CTYPE html><html>Login</html>"], None)
    response.headers["Content-Type"] = "application/octet-stream"
    _patch_urlopen(monkeypatch, response)
    with pytest.raises(RuntimeError, match="HTML"):
        _svc()._stream_smtv_file(types.SimpleNamespace(cancelled=False),
                                 "http://cdn/clip.mp4", str(tmp_path / "clip.mp4.part"))


class _SlowServer:
    """A loopback server that answers with *head*, then *drip* every 50 ms until it is closed."""

    def __init__(self, head: bytes, drip: bytes = b""):
        self.closed = threading.Event()
        self.hung_up = threading.Event()
        self._sock = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._sock.getsockname()[1]}/clip.mp4"
        self._head, self._drip = head, drip
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        try:
            conn, _ = self._sock.accept()
        except OSError:
            return                       # closed before anybody connected
        with conn:
            conn.recv(65536)
            conn.sendall(self._head)
            while not self.closed.wait(0.05):
                try:
                    conn.sendall(self._drip)
                except OSError:
                    self.hung_up.set()
                    return

    def close(self):
        self.closed.set()
        self._sock.close()


_HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\nContent-Length: 100000\r\n\r\n"


@pytest.fixture
def slow_server(monkeypatch):
    monkeypatch.setattr("app.services.download_service.offline.require_online", lambda _what: None)
    started = []

    def start(*args):
        started.append(_SlowServer(*args))
        return started[-1]

    yield start
    for server in started:
        server.close()


@pytest.mark.parametrize("head, drip", [
    (b"", b""),                          # connected, but no answer
    (_HEAD, b""),                        # headers, then silence
    (_HEAD + b"first", b""),             # stalls in the middle
    (_HEAD, b"x"),                       # a few bytes at a time
], ids=["no answer", "no data", "stall", "drip"])
@pytest.mark.parametrize("stop", ["cancel", "newer run"])
def test_a_stop_does_not_wait_for_a_slow_server(tmp_path, slow_server, head, drip, stop):
    server = slow_server(head, drip)
    task = types.SimpleNamespace(cancelled=False, _run_generation=1)

    def halt():
        if stop == "cancel":
            task.cancelled = True
        else:
            task._run_generation = 2

    timer = threading.Timer(0.6, halt)
    timer.start()
    dest = tmp_path / "clip.mp4.part"
    started = time.monotonic()
    _svc()._stream_smtv_file(task, server.url, str(dest), run_generation=1)
    assert time.monotonic() - started < 10
    if dest.exists():
        dest.unlink()                    # nothing holds the file any more
    if drip:
        assert server.hung_up.wait(10)   # and the transfer itself ended


def test_a_slow_transfer_shows_progress(tmp_path, slow_server):
    server = slow_server(_HEAD, b"x" * 1000)
    svc = _svc()
    task = types.SimpleNamespace(cancelled=False)
    svc._stream_smtv_file(task, server.url, str(tmp_path / "clip.mp4.part"))
    percents = []
    while not svc.app.download_events.empty():
        percents.append(svc.app.download_events.get()[2])
    assert (tmp_path / "clip.mp4.part").stat().st_size == 100000
    assert len(percents) > 3 and percents == sorted(percents) and percents[-1] == 100.0
