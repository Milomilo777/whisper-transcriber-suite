"""Refused uploads that keep sending must not keep everybody else out."""
from __future__ import annotations

import socket
import threading
import time

import pytest

from core.server.httpd import JobHTTPServer
from core.server.jobs import JobManager

_REFUSED = (b"POST /api/jobs HTTP/1.1\r\nHost: 127.0.0.1\r\n"  # no password: not a guess
            b"Content-Type: multipart/form-data; boundary=X\r\n"
            b"Content-Length: 1000000\r\n\r\n--X")


def _status(port: int) -> int:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(b"GET /api/jobs HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                     b"X-Auth-Token: right\r\nConnection: close\r\n\r\n")
        return int(sock.recv(64).split()[1])


# per_host 100 stands for many addresses: none of them reaches its own limit.
# A foreign Origin is refused before the password is looked at: same rule.
@pytest.mark.parametrize("per_host", [4, 100])
@pytest.mark.parametrize("refused", [_REFUSED, _REFUSED.replace(
    b"Host: 127.0.0.1\r\n", b"Host: 127.0.0.1\r\nOrigin: http://elsewhere.invalid\r\n")])
def test_a_right_password_gets_in_beside_stalled_refused_uploads(tmp_path, per_host, refused):
    manager = JobManager(lambda *a: None, jobs_root=str(tmp_path / "jobs"),
                         record_history=False)
    manager.start()
    server = JobHTTPServer(("127.0.0.1", 0), manager, token="right",
                           max_connections=8, max_pending_per_host=per_host)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    held = []
    try:
        for _ in range(8):
            sock = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=10)
            held.append(sock)
            sock.sendall(refused)
            time.sleep(0.05)
        time.sleep(0.2)
        assert _status(server.server_address[1]) == 200
    finally:
        for sock in held:
            sock.close()
        server.shutdown()
        server.server_close()
        manager.stop()


def test_an_evicted_silent_connection_gives_its_slot_back_at_once(tmp_path):
    manager = JobManager(lambda *a: None, jobs_root=str(tmp_path / "jobs"),
                         record_history=False)
    manager.start()
    # Eight slots, two of them for connections already evicted but not ended.
    server = JobHTTPServer(("127.0.0.1", 0), manager, token="right",
                           max_connections=8, max_pending=8, max_pending_per_host=100)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    held = []
    try:
        for _ in range(8):
            held.append(socket.create_connection(
                ("127.0.0.1", server.server_address[1]), timeout=10))
            time.sleep(0.05)
        for _ in range(4):  # each one has to make room for itself
            assert _status(server.server_address[1]) == 200
            held.append(socket.create_connection(
                ("127.0.0.1", server.server_address[1]), timeout=10))
            time.sleep(1.2)
    finally:
        for sock in held:
            sock.close()
        server.shutdown()
        server.server_close()
        manager.stop()
