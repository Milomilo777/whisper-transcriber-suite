"""The download proxy's idle limit counts both directions of a tunnel: a client that only listens is busy."""
from __future__ import annotations

import socket
import threading
import time
from types import SimpleNamespace

import pytest

from core.server import dlproxy

IDLE = 0.8


@pytest.fixture
def tunnel(monkeypatch):
    """(client end, upstream end, relay thread): real sockets with a relay between them."""
    monkeypatch.setattr(dlproxy, "_IDLE_TIMEOUT_S", IDLE)
    client, inner_client = socket.socketpair()
    inner_upstream, upstream = socket.socketpair()

    def relay():
        with inner_client, inner_upstream:
            dlproxy._Handler._relay(SimpleNamespace(connection=inner_client), inner_upstream)  # type: ignore[arg-type]

    thread = threading.Thread(target=relay, daemon=True)
    thread.start()
    client.settimeout(20)
    upstream.settimeout(20)
    yield client, upstream, thread
    client.close()
    upstream.close()
    thread.join(20)
    assert not thread.is_alive()


def _receive_all(sock: socket.socket) -> bytes:
    data = b""
    while chunk := sock.recv(65536):
        data += chunk
    return data


@pytest.mark.parametrize("half_closed", [False, True])
def test_a_long_download_outlives_the_idle_limit_of_its_silent_client(tunnel, half_closed):
    client, upstream, _ = tunnel
    client.sendall(b"GET")
    assert upstream.recv(3) == b"GET"
    if half_closed:
        client.shutdown(socket.SHUT_WR)
        assert upstream.recv(1) == b""

    def send():
        for number in range(40):                  # 4 s, five times the idle limit
            upstream.sendall(b"%02d" % number)
            time.sleep(0.1)
        upstream.shutdown(socket.SHUT_WR)

    threading.Thread(target=send, daemon=True).start()
    assert _receive_all(client) == b"".join(b"%02d" % n for n in range(40))


def test_a_long_upload_outlives_the_idle_limit_of_its_silent_server(tunnel):
    client, upstream, _ = tunnel

    def send():
        for number in range(30):
            client.sendall(b"%02d" % number)
            time.sleep(0.1)
        client.shutdown(socket.SHUT_WR)

    threading.Thread(target=send, daemon=True).start()
    assert _receive_all(upstream) == b"".join(b"%02d" % n for n in range(30))


def test_a_tunnel_with_no_traffic_at_all_still_ends(tunnel):
    client, _upstream, thread = tunnel
    started = time.monotonic()
    assert client.recv(1) == b""
    thread.join(10)
    assert not thread.is_alive()
    assert IDLE * 0.9 < time.monotonic() - started < 10


def test_a_large_answer_reaches_a_reader_that_pauses(tunnel):
    client, upstream, _ = tunnel
    body = bytes(range(256)) * 20_000              # far more than the socket buffers hold
    sender = threading.Thread(target=lambda: (upstream.sendall(body), upstream.shutdown(socket.SHUT_WR)), daemon=True)
    sender.start()
    time.sleep(IDLE / 2)
    assert _receive_all(client) == body


def test_a_plain_http_answer_waits_for_a_busy_reader(monkeypatch):
    """The short limit of the request header also cut the answer when its reader paused."""
    monkeypatch.setattr(dlproxy, "_HEADER_TIMEOUT_S", 0.3)
    client, inner_client = socket.socketpair()
    inner_upstream, upstream = socket.socketpair()
    body = b"x" * 5_000_000
    inner_client.settimeout(dlproxy._HEADER_TIMEOUT_S)          # as _serve leaves it

    def relay():
        with inner_client, inner_upstream, inner_client.makefile("wb", buffering=0) as wfile:
            handler = SimpleNamespace(connection=inner_client, wfile=wfile)
            dlproxy._Handler._relay_response(handler, inner_upstream)  # type: ignore[arg-type]

    def send():
        with upstream:
            upstream.sendall(body)

    threading.Thread(target=relay, daemon=True).start()
    threading.Thread(target=send, daemon=True).start()
    time.sleep(1.2)
    client.settimeout(20)
    with client:
        assert len(_receive_all(client)) == len(body)
