import http.client
import io
import json
import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from core import live_share as share


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(share, "_addresses", lambda: ["127.0.0.1"])
    monkeypatch.setattr(share, "_private", lambda ip: ip == "127.0.0.1")
    server = share.CaptionShare()
    server.start()
    try:
        yield server
    finally:
        server.stop()


def test_readers(service):
    url = urlsplit(service.url)
    client = http.client.HTTPConnection(url.netloc, timeout=2)
    for text, language in [("Me: می‌روم", "fa"), ("你好", "zh"), ("<script>", "en")]:
        service.publish(text, language)
    client.request("GET", url.path)
    page = client.getresponse()
    assert page.status == 200 and page.getheader("Cache-Control") == "no-store"
    assert b"textContent" in page.read()
    client.request("GET", url.path + "lines?after=0")
    data = json.loads(client.getresponse().read())
    assert data == {"next": 3, "lines": [["Me: می‌روم", "fa", "rtl"], ["你好", "zh", "ltr"],
                                         ["<script>", "en", "ltr"]]}
    assert service.connected.is_set()
    client.close()


def test_captions_dimmed_after_the_end_stay_below_the_buttons():
    # opacity makes the captions a layer of their own, above a sticky header without z-index.
    assert ".lost main{opacity" in share._PAGE
    assert "position:sticky;top:0;z-index:1" in share._PAGE


def test_only_get_with_correct_host_and_key(service):
    url = urlsplit(service.url)
    for method, path, host in [("POST", url.path, url.netloc), ("GET", "/", url.netloc),
                               ("GET", url.path, "example.org"), ("GET", url.path + "other", url.netloc)]:
        client = http.client.HTTPConnection(url.netloc, timeout=2)
        client.request(method, path, headers={"Host": host})
        response = client.getresponse()
        assert response.status == 404 and not response.read()
        client.close()
    assert not service.connected.is_set()


def test_stop_with_idle_reader(service):
    url = urlsplit(service.url)
    with socket.create_connection((url.hostname, url.port), timeout=2) as idle:
        idle.sendall(b"GET ")
        start = time.monotonic()
        service.stop()
        assert time.monotonic() - start < 2
        with pytest.raises(OSError):
            socket.create_connection((url.hostname, url.port), timeout=.5)


def test_hotspot_without_gateway(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a: [
        (0, 0, 0, "", (ip, 0)) for ip in ("127.0.0.1", "203.0.113.1", "192.168.43.2")])
    monkeypatch.setattr(share, "primary_lan_ip", lambda: "")
    assert share._addresses()[0] == "192.168.43.2"
    assert not any(map(share._private, ["0.0.0.0", "127.0.0.1", "172.32.0.1", "169.254.0.3"]))


def test_publishing_does_not_wait_for_readers(service):
    start = time.perf_counter()
    for _ in range(1000):
        service.publish("می‌روم • العربية • 中文 • ภาษาไทย • Tiếng Việt", "fa")
    elapsed = time.perf_counter() - start
    assert elapsed < .020
    assert json.loads(service.read(999))["next"] == 1000


def test_restart_changes_key_and_discards_old_lines(service):
    url = urlsplit(service.url)
    service.publish("one", "en")
    service.stop()
    service.start()
    assert url.path != urlsplit(service.url).path
    assert json.loads(service.read(0))["lines"] == []


@pytest.fixture
def overlay(monkeypatch):
    captions = share.CaptionShare()
    captions.overlay = True
    captions._base = 12
    clock = Mock(return_value=10.)
    monkeypatch.setattr(share, "time", SimpleNamespace(monotonic=clock))
    return captions, clock


def test_overlay_readers_start_blank_without_interrupting_each_other(overlay):
    captions, clock = overlay
    first = json.loads(captions.read(0))["next"]
    captions.publish("می‌روم", "fa")
    clock.return_value = 11.5
    second = json.loads(captions.read(0))
    assert second == {"next": first + 1, "lines": [], "reset": True}
    assert not captions.disconnected.is_set()
    assert not json.loads(captions.read(second["next"]))["lines"]
    clock.return_value = 13.
    received = json.loads(captions.read(first))
    assert received["lines"] == [["می‌روم", "fa", "rtl"]]
    captions.publish("next", "en")
    for page in (received, second):
        assert json.loads(captions.read(page["next"]))["lines"] == [["next", "en", "ltr"]]
    assert not captions.disconnected.is_set()


def test_overlay_cursor_ahead_of_stream_starts_blank(overlay):
    captions, _ = overlay
    first = json.loads(captions.read(0))["next"]
    captions.publish("current")
    assert json.loads(captions.read(first + 500)) == {"next": first + 1, "lines": [], "reset": True}
    assert json.loads(captions.read(first))["lines"] == [["current", "und", "ltr"]]


@pytest.mark.parametrize("after", [0, 12])
def test_overlay_no_readers_for_two_seconds(overlay, after):
    captions, clock = overlay
    captions.read(0)
    captions.publish("old")
    clock.return_value = 12.01
    assert not json.loads(captions.read(after))["lines"]
    assert captions.disconnected.is_set()


def test_overlay_active_reader_does_not_extend_caption_expiry(overlay):
    captions, clock = overlay
    cursor = json.loads(captions.read(0))["next"]
    captions.publish("old")
    for stamp in (12., 14.):
        clock.return_value = stamp
        assert json.loads(captions.read(cursor))["lines"]
    clock.return_value = 15.
    assert not json.loads(captions.read(cursor))["lines"]
    assert not captions.disconnected.is_set()


def test_catch_up_and_bound_connections(service):
    for i in range(510):
        service.publish(str(i), "en")
    cursor, received = 0, []
    while cursor < 510:
        data = json.loads(service.read(cursor))
        assert 0 < len(data["lines"]) <= 200
        cursor = data["next"]
        received.extend(int(line[0]) for line in data["lines"])
    assert received == list(range(510))
    server = service._server
    with server.lock:
        saved = server.clients
        server.clients = set(range(100))
    try:
        assert not server.verify_request(object(), ("127.0.0.1", 1000))
    finally:
        server.clients = saved


def test_resume_keeps_link_and_resets_even_at_same_cursor(service):
    service.publish("می‌روم", "fa")
    link = service.url
    service.resume()
    service.publish("ใหม่", "th")
    assert service.url == link
    for cursor in (0, 1):
        data = json.loads(service.read(cursor))
        assert data["reset"] and data["lines"] == [["ใหม่", "th", "ltr"]]
        assert not json.loads(service.read(data["next"]))["lines"]


def test_route_first_then_other_private_addresses(monkeypatch):
    monkeypatch.setattr(share, "primary_lan_ip", lambda: "192.168.1.4")
    monkeypatch.setattr(share.sys, "platform", "win32")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args: [
        (0, 0, 0, "", (ip, 0)) for ip in ("172.19.0.1", "203.0.113.1", "192.168.1.4")])
    assert share._addresses() == ["192.168.1.4", "172.19.0.1"]


def test_reader_count_is_recent_devices(service, monkeypatch):
    url = urlsplit(service.url)
    client = http.client.HTTPConnection(url.netloc, timeout=2)
    for _ in range(2):
        client.request("GET", url.path + "lines?after=0")
        client.getresponse().read()
    client.close()
    assert service.readers() == 1
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 20)
    assert service.readers() == 0


def test_address_limit_releases_only_the_finished_reader(monkeypatch):
    monkeypatch.setattr(share.socketserver.ThreadingTCPServer, "__init__", lambda *a: None)
    monkeypatch.setattr(share._Server, "server_address", ("192.168.1.1", 1234), raising=False)
    server = share._Server(share.CaptionShare(), "192.168.1.1")
    first = [Mock() for _ in range(8)]
    for port, reader in enumerate(first):
        assert server.verify_request(reader, ("192.168.1.4", port))
    waiting = Mock()
    assert not server.verify_request(waiting, ("192.168.1.4", 8))
    server.shutdown_request(waiting)
    assert not server.verify_request(Mock(), ("192.168.1.4", 9))
    assert server.verify_request(Mock(), ("192.168.1.5", 10))
    server.shutdown_request(first[0])
    assert server.verify_request(Mock(), ("192.168.1.4", 11))


def _read_locally(monkeypatch, pieces, captions=None):
    # A simulated clock and ordinary requests, with no listener or network I/O.
    clock = [0.]
    incoming = iter(pieces)
    output = io.BytesIO()
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(b"".join(data for _, data in pieces))
    sock.sendall.side_effect = output.write

    def receive(size):
        seconds, data = next(incoming, (0, b""))
        clock[0] += seconds
        assert len(data) <= size
        if seconds > sock.settimeout.call_args.args[0]:
            raise TimeoutError
        return data

    sock.recv.side_effect = receive
    monkeypatch.setattr(share, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    closing = Mock()
    closing.is_set.return_value = closing.wait.return_value = False
    server = SimpleNamespace(closing=closing, key=b"example", host=b"local", connected=threading.Event(),
                             share=captions or share.CaptionShare(), seen=Mock())
    share._Reader(sock, ("192.168.1.4", 1234), server)
    return output.getvalue().count(b"HTTP/1.1 200 OK"), closing.wait.call_args_list


def test_one_budget_for_request_and_headers(monkeypatch):
    line = b"GET /example/lines?after=0 HTTP/1.1\r\n"
    headers = b"Host: local\r\nConnection: close\r\n\r\n"
    assert _read_locally(monkeypatch, [(2., line), (2., headers)])[0] == 1
    assert _read_locally(monkeypatch, [(2., line), (3.1, headers)])[0] == 0
    assert _read_locally(monkeypatch, [(0., line + headers)])[0] == 1


def test_brief_wait_between_successive_reads_only(monkeypatch):
    first = b"GET /example/ HTTP/1.1\r\nHost: local\r\n\r\n"
    last = b"GET /example/lines?after=0 HTTP/1.1\r\nHost: local\r\nConnection: close\r\n\r\n"
    assert _read_locally(monkeypatch, [(0., last)]) == (1, [])
    count, waits = _read_locally(monkeypatch, [(0., first + last)])
    assert count == 2 and len(waits) == 1 and 0.01 <= waits[0].args[0] <= .2
    assert _read_locally(monkeypatch, [(3., first), (3., last)])[0] == 2


def test_phone_returns_after_an_idle_connection_expires(monkeypatch):
    captions = share.CaptionShare()
    captions.publish("برنامه‌ی امروز", "fa")
    request = b"GET /example/lines?after=0 HTTP/1.1\r\nHost: local\r\n\r\n"
    assert _read_locally(monkeypatch, [(0., request), (5.2, request)], captions)[0] == 1
    captions.publish("next", "en")
    assert _read_locally(monkeypatch, [(0., request)], captions)[0] == 1
    assert json.loads(captions.read(1))["lines"] == [["next", "en", "ltr"]]
