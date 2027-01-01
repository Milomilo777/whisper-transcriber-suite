"""The finished transcript is written under the web handler's 60 s socket timeout, so a
network pause that the client is ready to sit out (180 s) still loses a longer reply.

Real HTTP server, handler and loopback socket. Scaled down: the handler timeout is 1 s
instead of 60 s and the pause is 3 s, so the order (timeout < pause < 180 s) is the same.
"""
import json
import socket
import threading
import time
from types import SimpleNamespace

from core.server import httpd, lan_queue


def test_reply_survives_a_pause_longer_than_the_handler_timeout(monkeypatch):
    result = {"segments": ["x" * 1000] * 12_000}  # 12 MB; MAX_RESULT allows 16 MiB
    monkeypatch.setattr(lan_queue, "_process", lambda handler, stack: result)
    monkeypatch.setattr(httpd.JobRequestHandler, "timeout", 1.0)
    monkeypatch.setattr(httpd.JobHTTPServer, "verify_request", lambda *_a: True)  # loopback
    server = httpd.JobHTTPServer(
        ("127.0.0.1", 0), SimpleNamespace(stopped=False, lan_stopped=lambda: False), token="t")
    server.speech_access = object()
    threading.Thread(target=server.serve_forever, args=(.05,), daemon=True).start()
    try:
        with socket.create_connection(server.server_address[:2], timeout=10) as client:
            client.sendall(b"POST /api/speech/v1/audio HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\n\r\n")
            data = bytearray(client.recv(65536))
            assert data.startswith(b"HTTP/1.1 200"), data[:80]
            time.sleep(3)  # the Wi-Fi pause: nothing is acknowledged
            while block := client.recv(1 << 20):
                data += block
    finally:
        server.shutdown()
        server.server_close()
    body = bytes(data).partition(b"\r\n\r\n")[2]
    expected = len(json.dumps(result).encode())
    assert len(body) == expected, f"only {len(body)} of {expected} bytes of the transcript arrived"
