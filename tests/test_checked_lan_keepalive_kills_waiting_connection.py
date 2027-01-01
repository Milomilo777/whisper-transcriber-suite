"""After the upload the client may wait 180 s through a network pause, but its own
TCP keep-alive ends the connection after about 20 s (Linux, macOS) or 30 s (Windows)."""
import socket
import sys

import pytest

from core.backends import lan_speech

PROMISED = 180  # seconds: sock.silence in _request(), and CHANGELOG "up to three minutes"


@pytest.mark.skipif(sys.platform == "win32", reason="reads POSIX socket options back")
def test_posix_keepalive_outlives_the_promised_pause():
    with socket.socket() as sock:
        lan_speech._keepalive(sock)
        idle_name = "TCP_KEEPIDLE" if hasattr(socket, "TCP_KEEPIDLE") else "TCP_KEEPALIVE"
        idle, interval, count = (sock.getsockopt(socket.IPPROTO_TCP, getattr(socket, name))
                                 for name in (idle_name, "TCP_KEEPINTVL", "TCP_KEEPCNT"))
    dead_after = idle + interval * count
    assert dead_after > PROMISED, f"the system drops the waiting connection after {dead_after} s"


def test_windows_keepalive_outlives_the_promised_pause(monkeypatch):
    calls = []

    class Sock:
        def setsockopt(self, *_args):
            pass

        def ioctl(self, code, values):
            calls.append((code, values))

    monkeypatch.setattr(lan_speech.sys, "platform", "win32")
    monkeypatch.setattr(lan_speech.socket, "SIO_KEEPALIVE_VALS", 0x98000004, raising=False)
    lan_speech._keepalive(Sock())
    (_code, (on, idle_ms, interval_ms)), = calls
    assert on == 1
    # Windows Vista and later always send 10 probes for SIO_KEEPALIVE_VALS.
    dead_after = (idle_ms + 10 * interval_ms) / 1000
    assert dead_after > PROMISED, f"Windows drops the waiting connection after {dead_after:.0f} s"
