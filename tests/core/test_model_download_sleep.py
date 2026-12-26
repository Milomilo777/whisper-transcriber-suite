"""Windows monotonic time advances across suspend. Exercise actual HTTP retries."""
import socket
from types import SimpleNamespace

import pytest

from core import model_download as md
from tests.core.test_model_download import PAYLOAD, REPO, Server, entry


@pytest.mark.parametrize("phase", ["probe", "retry", "body", "between", "opened", "deferred", "created", "storage", "returned", "loop"])
def test_sleep_preserves_download_budget(tmp_path, monkeypatch, phase):
    now = [0.]
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0]))
    actions = [{"status": 503}] if phase == "retry" else []
    with Server(actions=actions) as first, Server() as backup:
        client = md.ModelDownloader(hosts=[first.url, backup.url], chunk_size=8192)
        original = client._open

        def opening(*args, **kwargs):
            response = original(*args, **kwargs)
            if phase == "opened" and not kwargs.get("probe") and not seen:
                wake()
            return response

        monkeypatch.setattr(client, "_open", opening)
        if phase == "deferred":
            client._resume_at[first.url] = (10., 503)
        check = md._check_cancel

        def checking(cancel):
            if phase == "loop" and client._prepared_parts and current and current[0].body_started and not seen:
                wake()
            check(cancel)

        monkeypatch.setattr(md, "_check_cancel", checking)
        connect = socket.create_connection
        recv = socket.socket.recv_into
        init = md._SocketReader.__init__

        def initializing(reader, *args):
            if phase == "created" and args[-1] and not seen:
                wake()
            init(reader, *args)

        monkeypatch.setattr(md._SocketReader, "__init__", initializing)
        if phase == "storage":
            original_open = md.verified.open_part

            def slow_open(*args, **kwargs):
                wake()
                return original_open(*args, **kwargs)

            monkeypatch.setattr(md.verified, "open_part", slow_open)
        read = md._SocketReader.readinto
        seen = []

        def wake():
            now[0] += 130
            seen.append(phase)

        def connecting(*args, **kwargs):
            if phase == "probe" and not seen:
                wake()
            return connect(*args, **kwargs)

        def waiting(delay, cancel):
            now[0] += delay
            wake()

        def receiving(sock, *args):
            if phase == "body" and not seen and sock.getpeername()[1] == first.httpd.server_port and first.gets:
                wake()
                raise socket.timeout
            if phase == "created" and seen and sock.getpeername()[1] == first.httpd.server_port and len(seen) == 1:
                assert current[0].last_byte <= now[0]
                seen.append("timeout")
                raise socket.timeout
            return recv(sock, *args)

        current = []

        def reading(reader, buffer):
            current[:] = [reader]
            if phase == "between" and reader.body_started and not seen:
                wake()
            count = read(reader, buffer)
            if phase == "returned" and reader.body_started and not seen:
                wake()
                return count
            if reader.rate and seen:
                assert client._mirror_at == (30 if phase == "storage" else 160)
            return count

        monkeypatch.setattr(socket, "create_connection", connecting)
        monkeypatch.setattr(socket.socket, "recv_into", receiving)
        monkeypatch.setattr(md._SocketReader, "readinto", reading)
        monkeypatch.setattr(client, "_wait", waiting)
        folder = tmp_path / "مدل‌من-中文"
        assert client.download(REPO, folder, entry())
        assert seen == ([phase, "timeout"] if phase == "created" else [phase])
        assert (folder / "model.bin").read_bytes() == PAYLOAD
        if phase != "probe":
            assert not backup.gets
            assert len(first.gets) == (2 if phase == "retry" else 1)
            assert client._rate.started == (140 if phase == "deferred" else 130)


def test_connect_poll_and_late_worker(monkeypatch):
    import threading

    now = [0.]
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0]))
    client = md.ModelDownloader(probe_timeout=5)
    client._idle_until = 60
    release = threading.Event()
    entered = threading.Event()
    pending = []

    def connect(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        raise OSError("late connection")

    def wait(futures, timeout):
        pending.extend(futures)
        assert entered.wait(5)
        now[0] += 8
        return SimpleNamespace(done=False)

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(md, "wait", wait)
    try:
        assert not client._probe("test", "http://127.0.0.1/", None)
        assert client._idle_until == 68
    finally:
        now[0] += 130
        release.set()
        assert pending[0].exception(timeout=5)
    assert client._idle_until == 68


def test_blocking_read_counts_but_between_poll_gap_does_not(monkeypatch):
    now = [0.]
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0]))
    client = md.ModelDownloader()
    client._idle_until = 60
    with Server() as server, client._open(server.url, {}, None) as response:
        reader = response.download_reader
        reader.body_started = True

        def blocked(*args):
            assert now[0] == 0
            now[0] += 30
            raise socket.timeout

        monkeypatch.setattr(socket.socket, "recv_into", blocked)
        with pytest.raises(md._Stalled):
            reader.readinto(bytearray(1))
        assert now[0] == 30 and client._idle_until == 60
        now[0] += 5
        reader.poll(5)
        assert client._idle_until == 60
        now[0] += 6
        reader.poll(5)
        assert client._idle_until == 66 and reader.last_byte == 6


def test_normal_retry_charges_the_requested_delay(monkeypatch):
    now = [1.]
    monkeypatch.setattr(md, "time", SimpleNamespace(monotonic=lambda: now[0]))
    client = md.ModelDownloader()
    client._idle_until = 61
    monkeypatch.setattr(client, "_wait", lambda delay, cancel: now.__setitem__(0, 26.))
    client._retry_wait(20, None)
    assert client._idle_until == 61
