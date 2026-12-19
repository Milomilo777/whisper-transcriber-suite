"""Multipart request framing on both upload routes. Only transcription is fake."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import select
import socket
import threading
import time

import pytest

from core import storage
from core.server import httpd
from tests.core.test_server_openai import _json_transcribe
from tests.core.test_server_security import _RunningServer, _multipart, _wait_terminal

_JOBS = "/api/jobs"
_SYNC = "/v1/audio/transcriptions"
_TYPE = "multipart/form-data; boundary=BOUND"
_TE = b"Transfer-Encoding: chunked\r\n"
_END = b"0\r\n\r\n"
_NAME = "\u0635\u062f\u0627\u200c\u06cc \u97f3.wav"
_MODEL = b'--BOUND\r\nContent-Disposition: form-data; name="model"\r\n\r\nwhisper-1\r\n'
_BODY = _MODEL + _multipart(_NAME, b"abc")


def _chunk(data, extension=b""):
    return f"{len(data):X}".encode() + extension + b"\r\n" + data + b"\r\n"


def _post(srv, route, data, headers=_TE):
    sock = socket.create_connection(("127.0.0.1", srv.port), timeout=4)
    sock.sendall(f"POST {route} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                 f"Content-Type: {_TYPE}\r\n".encode() + headers + b"\r\n" + data)
    return sock


def _error(sock, status, route):
    with http.client.HTTPResponse(sock) as response:
        response.begin()
        assert response.status == status
        assert response.getheader("Connection") == "close"
        error = json.loads(response.read())["error"]
        assert isinstance(error, dict if route == _SYNC else str)
    assert sock.recv(1) == b""


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "temp_dir", lambda: str(tmp_path))
    received = []

    def transcribe(task, *args, **kwargs):
        received.append(Path(task.file_path).read_bytes())
        _json_transcribe(task, *args, **kwargs)

    with _RunningServer(tmp_path, transcribe_fn=transcribe) as srv:
        srv.received = received
        yield srv
    assert not list(tmp_path.glob("upload-*.part"))


@pytest.mark.parametrize("route", [_JOBS, _SYNC])
def test_chunked_client_at_cap(server, route):
    audio = bytes(range(256)) * 600
    body = _MODEL + _multipart(_NAME, audio)
    server.server.max_upload_bytes = len(body)
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    try:
        blocks = (body[i:i + 701] for i in range(0, len(body), 701))
        conn.request("POST", route, blocks, {"Content-Type": _TYPE,
                     "Expect": "100-continue"}, encode_chunked=True)
        resp = conn.getresponse()
        result = json.loads(resp.read())
        if route == _JOBS:
            assert resp.status == 202, result
            job = _wait_terminal(server.manager, result["job_id"])
            # The existing filename sanitizer drops format characters.
            assert Path(job.media_path).name == _NAME.replace("\u200c", "")
        else:
            assert resp.status == 200 and result["text"] == "Hello world", result
        assert len(server.manager.list()) == 1
        assert server.received == [audio]
    finally:
        conn.close()


def test_extensions_trailers_and_keep_alive(server):
    # Exactly 1024 bytes including CRLF, followed by a second request.
    data = _chunk(_BODY, b";x=" + b"a" * (1019 - len(f"{len(_BODY):x}")))
    data += b"0;done\r\n" + b"X-Check: yes\r\n" * 100 + b"\r\n"
    with _post(server, _JOBS, data, b"Transfer-Encoding: ChUnKeD \t\r\n") as sock:
        with http.client.HTTPResponse(sock) as response:
            response.begin()
            assert response.status == 202
            response.read()
        sock.sendall(b"GET /api/jobs HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        assert sock.recv(64).startswith(b"HTTP/1.1 200")


@pytest.mark.parametrize("route", [_JOBS, _SYNC])
def test_over_cap_closes_and_removes_partial(server, route, tmp_path):
    server.server.max_upload_bytes = len(_BODY)
    for data in (_chunk(_BODY) + _chunk(b"!") + _END,
                 _chunk(_BODY) + b"1\r\n",  # reject before reading the excess
                 _chunk(_BODY + b"!") + _END, b"100000000\r\n"):
        with _post(server, route, data) as sock:
            sock.shutdown(socket.SHUT_WR)
            _error(sock, 413, route)
        assert not list(tmp_path.glob("upload-*.part"))
        assert not server.manager.list()


@pytest.mark.parametrize("route", [_JOBS, _SYNC])
def test_ambiguous_headers(server, route):
    length = f"Content-Length: {len(_BODY)}\r\n".encode()
    for headers, status in (
        (_TE + length, 400), (_TE + _TE, 400), (length + length, 400),
        (b"Content-Length: " + b"1" * 5000 + b"\r\n", 413),
        (b"Transfer-Encoding: gzip, chunked\r\n", 501),
        (b"Transfer-Encoding: \r\n", 501), (b"", 411),
        (b"Content-Length: +" + str(len(_BODY)).encode() + b"\r\n", 400),
    ):
        body = _chunk(_BODY) + _END if headers.startswith(_TE) else _BODY
        with _post(server, route, body, headers) as sock:
            _error(sock, status, route)
        assert not server.manager.list()


@pytest.mark.parametrize("route", [_JOBS, _SYNC])
def test_invalid_or_incomplete_framing(server, route):
    chunk = _chunk(_BODY)
    for data in (
        chunk, chunk + b"0\r\n", chunk + b"0\r\nX: value\r\n",
        chunk + b"0\r\n\n", chunk + b"0\r\n" + b"X: v\r\n" * 101 + b"\r\n",
        chunk + b"0\r\nX: " + b"a" * 1024 + b"\r\n\r\n",
        chunk + b"0\r\nnot-a-field\r\n\r\n",
        chunk + b"0\r\nbad name: no\r\n\r\n",
        chunk + b"0\r\nX: a\x00b\r\n\r\n",
        chunk + b"0\r\nContent-Length: 0\r\n\r\n",
        chunk + b"0\r\nTransfer-Encoding: chunked\r\n\r\n",
        chunk[:-2] + b"!!" + _END, chunk[:-1] + _END,
        chunk.replace(b"\r\n", b"\n", 1) + _END,
        b"+" + chunk + _END, b"0x" + chunk + _END, b"zz\r\n",
        _chunk(_BODY, b";x=" + b"a" * (1020 - len(f"{len(_BODY):x}"))) + _END,
        b"1000\r\npartial", b"1000\r\n" + _BODY,
    ):
        with _post(server, route, data) as sock:
            sock.shutdown(socket.SHUT_WR)
            _error(sock, 400, route)
        assert not server.manager.list()


def test_padded_content_length(server):
    length = b"0" * 5000 + str(len(_BODY)).encode()
    with _post(server, _JOBS, _BODY, b"Content-Length: " + length + b"\t\r\n") as sock:
        assert sock.recv(64).startswith(b"HTTP/1.1 202")


def test_large_overrun_returns_413_to_streaming_client(server):
    data = _multipart("clip.wav", b"x" * (2 * 1024 * 1024))
    server.server.max_upload_bytes = len(data) - 1
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=6)
    try:
        conn.request("POST", _JOBS, iter([data, data]), {"Content-Type": _TYPE},
                     encode_chunked=True)
        resp = conn.getresponse()
        assert resp.status == 413 and resp.will_close
        assert json.loads(resp.read())["error"]
        assert not server.manager.list()
    finally:
        conn.close()


def test_oversize_discard_is_bounded(server, monkeypatch):
    server.server.max_upload_bytes = 1
    monkeypatch.setattr(httpd, "_DISCARD_TOTAL_S", 0.45)
    with _post(server, _SYNC, b"2\r\n") as sock:
        sock.settimeout(0.1)
        with pytest.raises(socket.timeout):
            sock.recv(1)
        sock.settimeout(2)
        sock.sendall(b"xx\r\n")
        _drip(sock, _chunk(b"x"), 413)
    monkeypatch.setattr(httpd, "_DISCARD_TOTAL_S", 10)
    monkeypatch.setattr(httpd, "_DISCARD_IDLE_S", 0.25)
    with _post(server, _SYNC, b"1000\r\n") as sock:
        sock.settimeout(2)
        _error(sock, 413, _SYNC)


def test_steady_chunked_upload_renews_stall(server, monkeypatch):
    monkeypatch.setattr(httpd, "_UPLOAD_STALL_S", 0.85)
    data = _multipart("clip.wav", b"x" * (3 * 65536))
    with _post(server, _JOBS, b"") as sock:
        for i in range(0, len(data), 65536):
            time.sleep(0.32)
            sock.sendall(_chunk(data[i:i + 65536]))
        sock.sendall(_END)
        assert sock.recv(64).startswith(b"HTTP/1.1 202")


def test_small_chunked_body_has_size_based_total(server, monkeypatch):
    monkeypatch.setattr(httpd, "_UPLOAD_MIN_TOTAL_S", 0.25)
    monkeypatch.setattr(httpd, "_UPLOAD_SANITY_RATE_BPS", 1024 * 1024)
    with _post(server, _SYNC, _chunk(_BODY)) as sock:
        sock.settimeout(2)
        _error(sock, 408, _SYNC)
    assert not server.manager.list()


def test_pending_block_gets_its_own_transfer_time(server, monkeypatch):
    monkeypatch.setattr(httpd, "_UPLOAD_MIN_TOTAL_S", 0.75)
    monkeypatch.setattr(httpd, "_UPLOAD_SANITY_RATE_BPS", 65536 / 0.75)
    data = _multipart("clip.wav", b"x" * (2 * 65536))
    with _post(server, _JOBS, _chunk(data[:65536])) as sock:
        time.sleep(1)
        sock.sendall(_chunk(data[65536:]) + _END)
        assert sock.recv(64).startswith(b"HTTP/1.1 202")
    # A short final block cannot claim a whole 64 KiB once it is complete.
    data = _multipart("clip.wav", b"x" * 65536)
    with _post(server, _JOBS, _chunk(data[:65536])) as sock:
        time.sleep(1)
        sock.sendall(_chunk(data[65536:]) + _END)
        _error(sock, 408, _JOBS)


@pytest.mark.parametrize("phase", ["data", "end"])
def test_buffered_reads_cannot_finish_late(server, monkeypatch, phase):
    # Model a thread resuming late after the last socket read, with all
    # framing already in the buffer. No further recv will check the time.
    blocks = httpd.JobRequestHandler._upload_blocks

    def delayed(self, length):
        for block in blocks(self, length):
            if phase == "data" and len(block) == 65536:
                time.sleep(0.5)
            yield block
        if phase == "end":
            time.sleep(0.5)

    monkeypatch.setattr(httpd.JobRequestHandler, "_upload_blocks", delayed)
    monkeypatch.setattr(httpd, "_UPLOAD_STALL_S", 0.25)
    body = _multipart("clip.wav", b"x" * 65536)
    with _post(server, _JOBS, _chunk(body) + _END) as sock:
        _error(sock, 408, _JOBS)
    assert not server.manager.list()


def _drip(sock, block, status):
    # Stop sending as soon as the reply is readable. A concurrent send
    # after the peer's FIN can discard the unread response on Windows.
    end = time.monotonic() + sock.gettimeout()
    while not select.select([sock], [], [], 0.04)[0]:
        assert time.monotonic() < end, "no reply while the body kept arriving"
        sock.sendall(block)
    _error(sock, status, _SYNC)


def test_stall_covers_small_chunks_and_framing(server, monkeypatch):
    monkeypatch.setattr(httpd, "_UPLOAD_STALL_S", 0.35)
    for start, drip in ((b"", _chunk(b"x")), (b"1;x=", b"a"),
                        (b"0\r\nX: ", b"a"), (b"ffff\r\n", b"x")):
        with _post(server, _SYNC, start) as sock:
            _drip(sock, drip, 408)
    assert not server.manager.list()


def test_total_bounds_even_continuous_progress(server, monkeypatch):
    monkeypatch.setattr(httpd, "_UPLOAD_MAX_TOTAL_S", 0.35)
    with _post(server, _SYNC, b"") as sock:
        _drip(sock, _chunk(b"x" * 65536), 408)
    assert not server.manager.list()


def test_timeout_sends_fin_before_handler_closes(server, monkeypatch):
    # Hold the handler open just after the error is sent. The client must
    # already be able to see EOF while the server lets in-flight bytes settle.
    release = threading.Event()
    send = httpd.JobRequestHandler._send_json_close

    def hold(self, *args, **kwargs):
        send(self, *args, **kwargs)
        release.wait(4)

    monkeypatch.setattr(httpd.JobRequestHandler, "_send_json_close", hold)
    monkeypatch.setattr(httpd, "_UPLOAD_STALL_S", 0.25)
    try:
        with _post(server, _SYNC, b"1;x=") as sock:
            sock.settimeout(2)
            _error(sock, 408, _SYNC)
    finally:
        release.set()


def test_early_auth_reject_drains_but_is_bounded(tmp_path, monkeypatch):
    closed = threading.Event()
    allowances = []
    discard = httpd.JobRequestHandler._discard_body

    def record(self, length, total_s, idle_s):
        allowances.append((length, total_s, idle_s))
        closed.set()
        return discard(self, length, total_s, idle_s)

    monkeypatch.setattr(httpd.JobRequestHandler, "_discard_body", record)
    monkeypatch.setattr(httpd, "_EARLY_REJECT_DRAIN_S", 0.5)
    monkeypatch.setattr(httpd, "_EARLY_REJECT_IDLE_S", 0.25)
    with _RunningServer(tmp_path, token="test") as srv:
        srv.server.max_upload_bytes = 2
        with _post(srv, _SYNC, b"1\r\n") as sock:
            sock.settimeout(0.1)
            with pytest.raises(socket.timeout):
                sock.recv(1)
            sock.settimeout(2)
            sock.sendall(b"a\r\n" + _END)
            _error(sock, 401, _SYNC)
        assert not allowances
        with _post(srv, _SYNC, b"1;x=") as sock:
            _drip(sock, b"x", 401)
        assert closed.wait(2)
        count, total, idle = allowances[0]
        assert count == 2 and 0 < total == idle <= 0.1
        monkeypatch.setattr(httpd, "_EARLY_REJECT_DRAIN_S", 10)
        with _post(srv, _SYNC, b"") as sock:
            sock.settimeout(2)
            _error(sock, 401, _SYNC)
        monkeypatch.setattr(httpd, "_EARLY_REJECT_IDLE_S", 10)
        with _post(srv, _SYNC, _chunk(b"ab") + b"1\r\n") as sock:
            sock.settimeout(2)
            _error(sock, 401, _SYNC)
        assert not srv.manager.list()
