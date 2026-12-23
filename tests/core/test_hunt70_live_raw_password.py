"""A right password sent as raw header bytes is accepted, whatever its script."""
from __future__ import annotations

import socket

import pytest

from tests.core.test_server_security import _RunningServer

_PERSIAN = "\u0631\u0645\u0632\u0645\u0646 \u06a9\u062a\u0627\u0628"  # holds bytes 85 and A9
_ACCENTED = "cl\u00e9-d\u00e9j\u00e0"  # UTF-8 ends in byte A0, a latin-1 space


def _status(port: int, header: bytes) -> int:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(b"GET /api/jobs HTTP/1.1\r\nHost: 127.0.0.1\r\n" + header
                     + b"\r\nConnection: close\r\n\r\n")
        return int(sock.recv(64).split()[1])


@pytest.mark.parametrize("name", [b"Authorization: Bearer ", b"X-Auth-Token: "])
@pytest.mark.parametrize("password, codec", [
    (_PERSIAN, "utf-8"), (_ACCENTED, "utf-8"), (_ACCENTED, "latin-1"),
    ("p\u00e4ssword", "utf-8"), ("p\u00e4ssword", "latin-1"), ("plain-1", "ascii"),
])
def test_a_right_password_in_raw_bytes_is_accepted(tmp_path, name, password, codec):
    with _RunningServer(tmp_path, token=password) as srv:
        assert _status(srv.port, name + password.encode(codec)) == 200


@pytest.mark.parametrize("password, sent", [
    (_PERSIAN, _PERSIAN[:-1].encode("utf-8")),
    (_ACCENTED, _ACCENTED.encode("utf-8")[:-1]),  # without the final A0 byte
    (_ACCENTED, _ACCENTED.encode("utf-8") + b"\xa0"),
    (_PERSIAN, b"?" * len(_PERSIAN.encode("utf-8"))),
    ("plain-1", b"plain-2"),
])
def test_a_wrong_password_in_raw_bytes_is_refused(tmp_path, password, sent):
    with _RunningServer(tmp_path, token=password) as srv:
        assert _status(srv.port, b"Authorization: Bearer " + sent) == 401
