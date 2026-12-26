import http.client
import json
import socket
import time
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
