"""Local PCM ingress. Loopback only, no device or provider."""
from contextlib import closing
import http.client
import json
from pathlib import Path
import threading
import time

import pytest

from core import config, offline
from core.server import ServerHandle, speech
from tests.core.test_server_security import _RunningServer, _request, _SHARED, _wait_terminal
from tests.timing import HANG_TIMEOUT


def wait_for(predicate):
    deadline = time.monotonic() + HANG_TIMEOUT
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(.005)


def test_stalled_decoder(tmp_path):
    gates = [threading.Event() for _ in range(2)]
    heard = []

    def decode(pcm, final):
        if final:
            heard.append(pcm)
            if len(heard) <= 2:
                assert gates[len(heard) - 1].wait(HANG_TIMEOUT)
        return "می‌روم"

    stream = speech.Stream(tmp_path / "صدا", True)
    thread = threading.Thread(target=stream.run, args=(decode,))
    thread.start()
    wait_for(lambda: stream.state == "open")
    block = b"\x23\x40" * 4000
    def fill():
        for _ in range(200):
            if stream.feed(stream.sequence, block)[0] != 200:
                break

    for index, gate in enumerate(gates):
        fill()
        wait_for(lambda: len(heard) > index)
        fill()  # the decoder took some audio before it stalled
        assert 0 < stream.accepted - stream.processed <= speech.WINDOW
        assert stream.feed(stream.sequence, block)[0] == 429
        gate.set()
        if not index:
            wait_for(lambda: stream.processed >= 32000 * 12)
    stream.stop(False)
    thread.join(HANG_TIMEOUT)
    assert stream.state == "done"
    expected = block * stream.sequence
    assert b"".join(heard) == expected == (stream.folder / "audio.pcm").read_bytes()
    assert [x["text"] for x in stream.read(0)[1]["finals"]] == (
        stream.folder / "live-journal.txt").read_text(encoding="utf8").splitlines()


def test_replaced_recording_is_never_appended(tmp_path):
    s = speech.Stream(tmp_path, True)
    s.state = "open"
    assert s.feed(0, b"aa")[0] == 200
    recording = tmp_path / "audio.pcm"
    recording.rename(tmp_path / "original")
    recording.write_bytes(b"bb")
    assert s.feed(1, b"cc")[0] == 507
    assert recording.read_bytes() == b"bb"


def test_stop_during_acceptance_drains_reserved_frame(tmp_path, monkeypatch):
    s = speech.Stream(tmp_path / "test", True)
    started = threading.Event()
    release = threading.Event()
    real_sync = speech._strict_sync

    def slow(out):
        real_sync(out)
        started.set()
        assert release.wait(4)

    monkeypatch.setattr(speech, "_strict_sync", slow)
    decoder = threading.Thread(target=s.run, args=(lambda *_: "你好",))
    decoder.start()
    wait_for(lambda: s.state == "open")
    sender = threading.Thread(target=s.feed, args=(0, b"ab" * 4000))
    sender.start()
    assert started.wait(3)
    s.stop(False)
    time.sleep(.1)
    release.set()
    sender.join(3)
    decoder.join(3)
    assert s.accepted == s.processed == 8000
    assert s.state == "done" and len(s.finals) == 1


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(speech, "launch", lambda s: s.run(
        lambda pcm, final: "هم‌خانه" if final else "هم"))
    with _RunningServer(tmp_path, token=_SHARED) as srv:
        yield srv
        srv.server.speech.configure(False, False)
        wait_for(lambda: not srv.server.speech.active())


def call(srv, path, key="", block=b"", **extra):
    headers = {"X-Auth-Token": _SHARED, "Content-Type": "application/octet-stream",
               "X-Speech-Key": key, **extra}
    status, data = _request(srv, "GET" if path.startswith("read") else "POST",
                            "/api/speech/" + path, block, headers)
    return status, json.loads(data)


def open_connection(srv):
    return closing(http.client.HTTPConnection("127.0.0.1", srv.port, timeout=HANG_TIMEOUT))


def ask(conn, path, key="", block=b"", **extra):
    """One request on a connection the caller keeps. Body, then whether it stays open."""
    conn.request("GET" if path.startswith("read") else "POST", "/api/speech/" + path, block,
                 {"X-Auth-Token": _SHARED, "Content-Type": "application/octet-stream",
                  "X-Speech-Key": key, **extra})
    reply = conn.getresponse()
    data = json.loads(reply.read())
    assert reply.headers.get_all("Cache-Control") == ["no-store"]
    assert reply.headers.get_all("Content-Security-Policy") == ["frame-ancestors 'none'"]
    return reply.status, data, not reply.will_close


def start(srv, keep=False, record=False):
    srv.server.speech.configure(True, keep)
    status, result = call(srv, "start", **{"X-Keep-Recording": str(int(record))})
    assert status == 202 and result["keep"] == (keep and record)
    wait_for(lambda: srv.server.speech.current.state == "open")
    return result["key"]


def test_owner_and_retries(local):
    assert call(local, "start")[0] == 403
    key = start(local)
    assert call(local, "start")[0] == 409
    for action in ("read", "audio?seq=0", "finish?seq=0", "cancel"):
        body = b"ab" if action.startswith("audio") else b""
        for invalid in ("", "a" * 64):
            assert call(local, action, invalid, body)[0] == (410 if invalid else 403)
        assert call(local, action, key, body, Origin="https://other.invalid")[0] == 403
    assert call(local, "read?token=x", key)[0] == 403
    assert call(local, "audio?seq=0", key, b"aaa")[0] == 400
    assert call(local, "audio?seq=0", key, b"aa", **{"Content-Type": "text/plain"})[0] == 415
    assert call(local, "audio?seq=1", key, b"aa")[0] == 409
    for _ in range(2):
        assert call(local, "audio?seq=0", key, b"aa") == (200, {"next": 1})
    assert call(local, "audio?seq=0", key, b"bb")[0] == 409
    assert call(local, "finish?seq=0", key)[0] == 409
    assert call(local, "read", key)[1]["samples"] == 1
    for _ in range(2):
        assert call(local, "finish?seq=1", key)[0] == 200
    wait_for(lambda: not local.server.speech.active())
    assert call(local, "audio?seq=1", key, b"bb")[0] == 409
    assert call(local, "read", key)[1]["state"] == "done"
    assert call(local, "read?cursor=2", key)[0] == 410
    assert not (local.server.speech.current.folder / "audio.pcm").exists()


def test_no_password(tmp_path):
    with _RunningServer(tmp_path) as srv:
        srv.server.speech.configure(True, True)
        assert call(srv, "start")[0] == 403


def test_network(monkeypatch):
    peer = speech.allowed_peer
    monkeypatch.setattr(offline, "is_offline", lambda: False)
    assert peer("192.168.1.2", True, True, True)
    assert not peer("192.168.1.2", False, True, True)
    assert not peer("192.168.1.2", True, False, True)
    assert not peer("203.0.113.1", True, True, True)
    monkeypatch.setattr(offline, "is_offline", lambda: True)
    assert not peer("192.168.1.2", True, True, True)
    assert peer("192.168.1.2", True, True, False)
    assert peer("127.0.0.1", False, False, True)


@pytest.mark.parametrize("keep,request_audio", [(True, False), (False, True), (True, True)])
def test_record_consent_and_restart(local, keep, request_audio):
    key = start(local, keep, request_audio)
    s = local.server.speech.current
    assert call(local, "audio?seq=0", key, b"ab" * 4000)[0] == 200
    local.server.speech.configure(False, False)
    wait_for(lambda: s.state == "done")
    assert (s.folder / "audio.pcm").exists() == (keep and request_audio)
    assert call(local, "start")[0] == 403
    for _ in range(2):
        assert speech.Receiver().request("read", key, 0, b"")[0] == 410
        assert (s.folder / "live-journal.txt").read_text(encoding="utf8") == "هم‌خانه\n"
    fresh = start(local)
    assert call(local, "read", fresh)[1]["finals"] == []
    assert call(local, "read", key)[1]["finals"][0]["text"] == "هم‌خانه"
    s.last -= 901
    assert call(local, "read", key) == (410, {"gap": True})


def test_cancel_draft_preserves_final_and_jobs(local):
    key = start(local)
    receiver = local.server.speech
    s = receiver.current
    for i in range(60):
        assert s.feed(i, b"ab" * 4000)[0] == 200
        wait_for(lambda: s.processed == (i + 1) * 8000)
    assert call(local, "read", key)[1]["draft"]["text"] == "هم"
    with receiver.slots, receiver.slots:
        assert call(local, "read", key)[0] == 429
        assert _request(local, "GET", "/api/health", headers={"X-Auth-Token": _SHARED})[0] == 200
        job = local.manager.submit_upload("test.wav", b"test", ["txt"])
        assert _wait_terminal(local.manager, job).status == "finished"
    assert call(local, "cancel", key)[0] == 200
    wait_for(lambda: not receiver.active())
    r = call(local, "read", key)[1]
    assert r["state"] == "cancelled" and not r["draft"]
    assert [f["text"] for f in r["finals"]] == ["هم‌خانه"]


@pytest.mark.parametrize("line", ["می‌روم", "می روم", "أَهْلًا ١", "اهلا", "中文", "中文二",
                                "ไทย", "ไทยดี", "tiếng Việt", "Viet", "English"])
def test_idle_flush_pages_and_disk_retry(tmp_path, monkeypatch, line):
    s = speech.Stream(tmp_path / "صدا", False)
    real = s.session._append_journal
    attempts = []

    def retry():
        attempts.append(True)
        if len(attempts) == 1:
            raise OSError
        real()

    monkeypatch.setattr(s.session, "_append_journal", retry)
    monkeypatch.setattr(speech, "PAGE", 1)
    t = threading.Thread(target=s.run, args=(lambda *_: line,))
    t.start()
    wait_for(lambda: s.state == "open")
    for i in range(49):
        assert s.feed(i, b"ab" * 4000)[0] == 200
    s.last -= 61
    t.join(5)
    assert s.state == "done"
    first = s.read(0)[1]
    assert first["more"] and first["cursor"] == 1 and not first["draft"]
    second = s.read(1)[1]
    assert not second["more"] and second["cursor"] == 2
    finals = first["finals"] + second["finals"]
    assert [x["text"] for x in finals] == [line, line]
    assert [x["start"] for x in finals] == [0, 192000]
    assert finals[-1]["end"] == 196000
    assert (s.folder / "live-journal.txt").read_text(encoding="utf8") == (line + "\n") * 2


def test_failed_journal_never_yields_final(tmp_path, monkeypatch):
    s = speech.Stream(tmp_path / "full", False)
    monkeypatch.setattr(s.session, "retry_journal", lambda: False)
    t = threading.Thread(target=s.run, args=(lambda *_: "line",))
    t.start()
    wait_for(lambda: s.state == "open")
    assert s.feed(0, b"ab" * 4000)[0] == 200
    s.stop(False)
    t.join(5)
    assert s.state == "failed" and s.read(0)[1]["finals"] == []


def test_retry_needs_verified_journal(tmp_path, monkeypatch):
    s = speech.Stream(tmp_path / "bad", False)
    monkeypatch.setattr(s.session, "journal_durable", lambda n: False)
    t = threading.Thread(target=s.run, args=(lambda *_: "中文",))
    t.start()
    wait_for(lambda: s.state == "open")
    assert s.feed(0, b"ab" * 4000)[0] == 200
    s.stop(False)
    t.join(5)
    assert s.state == "failed" and not s.finals


def test_session_keeps_one_connection(local, monkeypatch):
    opened = []
    accept = local.server.process_request
    monkeypatch.setattr(local.server, "process_request", lambda *a: (opened.append(1), accept(*a)))
    local.server.speech.configure(True, False)
    with open_connection(local) as conn:
        status, session, kept = ask(conn, "start")
        assert status == 202 and kept
        key = session["key"]
        wait_for(lambda: local.server.speech.current.state == "open")
        for n in range(20):
            assert ask(conn, f"audio?seq={n}", key, b"ab" * 4000) == (200, {"next": n + 1}, True)
            assert ask(conn, "read", key)[::2] == (200, True)
        # The private headers belong to the speech replies, not to the connection.
        conn.request("GET", "/api/health", headers={"X-Auth-Token": _SHARED})
        reply = conn.getresponse()
        reply.read()
        assert reply.status == 200 and not reply.will_close
        assert "Cache-Control" not in reply.headers and "Content-Security-Policy" not in reply.headers
        assert ask(conn, "finish?seq=20", key)[0] == 200
        wait_for(lambda: not local.server.speech.active())
        assert len(opened) == 1
        status, last, kept = ask(conn, "read", key)
        assert last["state"] == "done" and not kept


def test_last_reply_closes_although_the_next_session_runs(local):
    key = start(local)
    with open_connection(local) as conn:
        assert ask(conn, "finish?seq=0", key)[0] == 200
        wait_for(lambda: not local.server.speech.active())
        start(local)
        status, last, kept = ask(conn, "read", key)
    assert status == 200 and last["state"] == "done" and not kept


@pytest.mark.parametrize("path, status, extra", [
    ("read?cursor=x", 400, {}), ("read", 403, {"X-Speech-Key": ""}), ("read", 410, {"X-Speech-Key": "a" * 64}),
    ("read", 403, {"Origin": "https://other.invalid"}), ("audio?seq=7", 409, {}), ("audio?seq=0", 415, {"Content-Type": "text/plain"}),
    ("finish?seq=7", 409, {}), ("start", 409, {}), ("read", 200, {"Connection": "close"}),
])
def test_refusal_closes_connection(local, path, status, extra):
    key = start(local)
    with open_connection(local) as conn:
        assert ask(conn, "read", key)[2]
        body = b"ab" if path.startswith("audio") else b""
        assert ask(conn, path, **{"key": key, "block": body, **extra})[::2] == (status, False)


@pytest.mark.parametrize("lines, status", [
    (b"Content-Length: 8001", b"400"), (b"Content-Length: 2\r\nContent-Length: 2", b"400"),
    (b"Transfer-Encoding: chunked", b"400"), (b"broken line\r\nContent-Length: 2", b"400"),
])
def test_unread_or_malformed_body_closes_connection(local, lines, status):
    import socket
    key = start(local)
    with socket.create_connection(("127.0.0.1", local.port), timeout=HANG_TIMEOUT) as sock:
        sock.sendall(b"POST /api/speech/audio?seq=0 HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Auth-Token: " + _SHARED.encode()
                     + b"\r\nX-Speech-Key: " + key.encode() + b"\r\nContent-Type: application/octet-stream\r\n"
                     + lines + b"\r\n\r\n")
        reply = b""
        while block := sock.recv(9999):
            reply += block
    assert reply.startswith(b"HTTP/1.1 " + status) and b"Connection: close" in reply


def test_malformed_header_never_keeps_connection(local):
    """A line the parser gives up at can hide the length of a body."""
    import socket
    key = start(local)
    with socket.create_connection(("127.0.0.1", local.port), timeout=HANG_TIMEOUT) as sock:
        sock.sendall(b"GET /api/speech/read HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Auth-Token: " + _SHARED.encode()
                     + b"\r\nX-Speech-Key: " + key.encode() + b"\r\nbroken line\r\nContent-Length: 2\r\n\r\n")
        reply = b""
        while block := sock.recv(9999):
            reply += block
    assert reply.startswith(b"HTTP/1.1 200") and b"Connection: close" in reply


@pytest.mark.parametrize("end", ["stop", "off", "offline"])
def test_stop_or_offline_ends_idle_connection(local, monkeypatch, end):
    key = start(local)
    with open_connection(local) as conn:
        assert ask(conn, "read", key)[2]
        began = time.monotonic()
        if end == "stop":
            local.server.shutdown()
            local.server.server_close()
        elif end == "off":
            local.server.speech.configure(False, False)
        else:
            monkeypatch.setattr(offline, "is_offline", lambda: True)
        assert conn.sock.recv(1) == b""
        assert time.monotonic() - began < 8  # Well before an idle connection times out.
    wait_for(lambda: not local.server.active_connections())


def test_sharing_stop_counts_active_and_closes_admission(local):
    h = ServerHandle()
    h._manager, h._server = local.manager, local.server
    key = start(local)
    h.configure_speech(True, False)
    assert h.active_jobs() == 1
    assert h.prepare_stop() is None  # unknown count forces confirmation without sealing idle jobs
    assert call(local, "cancel", key)[0] == 200
    wait_for(lambda: not h.speech_active())
    assert h.prepare_stop() == 0
    assert call(local, "start")[0] == 403
    h.abandon_stop()
    assert call(local, "start")[0] == 202


def test_limits_before_acceptance(tmp_path, monkeypatch):
    s = speech.Stream(tmp_path, True)
    assert s.feed(0, b"aa")[0] == 429
    s.state = "open"
    assert s.feed(0, b"ab" * 4001)[0] == 400
    monkeypatch.setattr(speech, "LIMIT", 8000)
    assert s.feed(0, b"ab" * 4000)[0] == 200
    assert s.feed(1, b"ab")[0] == 413
    assert s.sequence == 1
    assert (tmp_path / "audio.pcm").stat().st_size == 8000


def test_interactive_reference_and_origin(local):
    start(local)
    for action in ("docs", "read"):
        status, _ = _request(local, "GET", "/api/speech/" + action, headers={
            "X-Auth-Token": _SHARED, "Origin": "null"})
        assert status == 403
    status, body = _request(local, "GET", "/api/speech/docs", headers={
        "X-Auth-Token": _SHARED})
    assert status == 200 and b"X-Speech-Key" in body
    assert b"audio?seq=" in body and b"finish?seq=" in body


def test_no_download_or_implicit_fallback(tmp_path, monkeypatch):
    def load(*, fetch_online):
        assert fetch_online is False
        return {}

    monkeypatch.setattr(config, "load_config", load)
    monkeypatch.setattr(speech.live_draft, "installed_model", lambda _: None)
    s = speech.Stream(tmp_path / "missing", False)
    speech.launch(s)
    assert s.state == "failed" and "Tiny" in s.reason
    assert not s.folder.exists()
    monkeypatch.setattr(speech.live_draft, "installed_model", lambda _: "installed")
    monkeypatch.setattr(speech.shutil, "disk_usage", lambda _: type("Usage", (), {"free": 0}))
    s = speech.Stream(tmp_path / "small", True)
    speech.launch(s)
    assert s.state == "failed" and "disk" in s.reason
    assert not s.folder.exists()


def test_stop_during_drain_and_recovery_id(local, monkeypatch):
    entered = threading.Event()
    released = threading.Event()

    def stalled(stream):
        def decode(*args):
            entered.set()
            assert released.wait(5)
            return "saved"
        stream.run(decode)

    monkeypatch.setattr(speech, "launch", stalled)
    h = ServerHandle()
    h._manager, h._server = local.manager, local.server
    h.configure_speech(True, True)
    _, started = call(local, "start")
    s = local.server.speech.current
    wait_for(lambda: s.state == "open")
    try:
        assert s.feed(0, b"ab" * 4000)[0] == 200
        h.configure_speech(False, False)
        assert entered.wait(3)
        assert h.active_jobs() == 1 and h.prepare_stop() is None
        assert started["id"] == s.folder.name != s.secret
    finally:
        released.set()
    wait_for(lambda: not h.speech_active())
    r = call(local, "read", started["key"])[1]
    assert r["state"] == "done"
    assert r["journal"] == "live-journal.txt"
    assert (s.folder / r["journal"]).read_text(encoding="utf8") == "saved\n"


def test_web_shutdown_releases_decoder(local, monkeypatch):
    released = threading.Event()

    def work(stream):
        stream.state = "open"
        stream.cancel.wait(4)
        stream.end()
        released.set()

    monkeypatch.setattr(speech, "launch", work)
    start(local)
    local.server.speech.shutdown()
    assert released.is_set()
    assert local.server.speech.current.state == "cancelled"


def test_wall_limit_and_quiet_warning(tmp_path):
    s = speech.Stream(tmp_path / "low", False)
    t = threading.Thread(target=s.run, args=(lambda *_: "line",), daemon=True)
    t.start()
    wait_for(lambda: s.state == "open")
    try:
        for volume in [0, 0, 180, 180, 180, 310, 310, 310]:
            assert s.feed(s.sequence, volume.to_bytes(2, "little") * 4000)[0] == 200
        wait_for(lambda: s.processed == s.accepted)
        s.started = time.monotonic() - 7201
        assert s.feed(s.sequence, b"aa")[0] == 409
        t.join(3)
        assert s.state == "done"
        assert "quiet" in s.read(0)[1]["warning"]
    finally:
        s.stop(True)


def test_shutdown_failure_restores_admission(local, monkeypatch):
    h = ServerHandle()
    h._manager, h._server = local.manager, local.server
    h.configure_speech(True, False)
    assert h.prepare_stop() == 0
    with monkeypatch.context() as patch:
        def fail(*_):
            raise RuntimeError
        patch.setattr(threading.Thread, "start", fail)
        with pytest.raises(RuntimeError):
            h.stop()
    assert call(local, "start")[0] == 202


@pytest.mark.parametrize("name", ["audio.pcm", "live-journal.txt"])
def test_change_before_done_is_not_success(tmp_path, name):
    s = speech.Stream(tmp_path / "change", True)
    t = threading.Thread(target=s.run, args=(lambda *_: "line",), daemon=True)
    t.start()
    wait_for(lambda: s.state == "open")
    try:
        for i in range(48):
            assert s.feed(i, b"ab" * 4000)[0] == 200
        wait_for(lambda: len(s.finals) == 1)
        path = s.folder / name
        path.write_bytes(b"other")
        s.stop(False)
        t.join(4)
        assert s.state == "failed"
        assert path.read_bytes() == b"other"
    finally:
        s.stop(True)


@pytest.mark.parametrize("n", [10, 50, 90])
def test_cancel_at_fraction(tmp_path, n):
    s = speech.Stream(tmp_path / str(n), True)
    t = threading.Thread(target=s.run, args=(lambda *_: "việt",), daemon=True)
    t.start()
    wait_for(lambda: s.state == "open")
    for i in range(n):
        assert s.feed(i, b"ab" * 4000)[0] == 200
    s.stop(True)
    t.join(4)
    assert s.state == "cancelled" and not s.draft
    assert (s.folder / "audio.pcm").read_bytes() == b"ab" * 4000 * n
    assert s.feed(n, b"xx")[0] == 409


def test_failed_start_releases_lease(local, monkeypatch):
    local.server.speech.configure(True, False)
    with monkeypatch.context() as patch:
        def fail(*_):
            raise RuntimeError
        patch.setattr(threading.Thread, "start", fail)
        assert local.server.speech.start(False)[0] == 503
    assert not local.server.speech.active()
    start(local)


@pytest.mark.parametrize("code", ["xx", "zh-Hant", "fa%00", "en,de", "fa&language=ar"])
def test_invalid_speech_language(local, code):
    local.server.speech.configure(True, False)
    assert call(local, "start?language=" + code)[0] == 400
    assert not local.server.speech.active()


@pytest.mark.parametrize("code", ["fa", "ar", "zh", "th", "vi", "de", "haw"])
def test_speech_language(local, code):
    local.server.speech.configure(True, False)
    status, _ = call(local, "start?language=" + code)
    assert status == 202
    assert local.server.speech.current.language == code


@pytest.mark.parametrize("engine, language, expected", [
    ("tinyasr", "fa", "tinyasr-fa"), ("tinyasr", "zh", "tinyasr-zh"),
    ("kirinki", "de", "kirinki-de"), ("kirinki", "fa", None),
    ("kirinki", None, None), ("openai", "en", None),
])
def test_named_main_only(monkeypatch, engine, language, expected):
    from core import language_models
    monkeypatch.setattr(language_models, "installed_here", lambda *a: True)
    choice = speech.preferred(dict(live_model="main", transcribe_backend=engine, device="cpu"), language)
    assert (choice.name if choice else None) == expected
    monkeypatch.setattr(language_models, "installed_here", lambda *a: False)
    assert not speech.preferred(dict(live_model="main", transcribe_backend=engine, device="cpu"), language)


def test_live_selection(tmp_path, monkeypatch):
    from core import live_model, model_download
    cfg = dict(hub_folder=str(tmp_path), device="cpu", live_model="auto", transcribe_backend="cloud")
    folder = Path(live_model.live_model_config(cfg, "small")["model_path"])
    folder.mkdir(parents=True)
    (folder / "model.bin").write_bytes(b"x")
    monkeypatch.setattr(model_download, "weights_match", lambda *a: True)
    assert not speech.preferred(cfg, "fa")
    (folder / "tokenizer.json").write_text("{}")
    assert speech.preferred(cfg, "fa").name == "small"
    assert not speech.preferred(cfg, "en")
    cfg["live_model"] = "small.en"
    english = Path(live_model.live_model_config(cfg, "small.en")["model_path"])
    english.mkdir()
    (english / "model.bin").write_bytes(b"x")
    (english / "tokenizer.json").write_text("{}")
    assert speech.preferred(cfg, "en").name == "small.en"
    assert not speech.preferred(cfg, "de")
    monkeypatch.setattr(model_download, "weights_match", lambda *a: False)
    assert not speech.preferred(cfg, "en")


@pytest.mark.parametrize("failure", ["busy", "ram", "crash", "slow", "cancel", "none"])
def test_final_handoff(tmp_path, monkeypatch, failure):
    from contextlib import contextmanager
    from core import hardware
    s = speech.Stream(tmp_path / "speech", False)
    s.language = "fa"
    main = speech.Choice("small", "folder")
    backup = speech.Choice("base", "backup")
    heard = []
    loaded = []
    monkeypatch.setattr(hardware, "available_ram_mb", lambda: 2800 if failure == "ram" else 8192)
    s.busy = lambda: failure == "busy"

    @contextmanager
    def decoder(choice, *args):
        loaded.append(choice)
        def decode(pcm, final):
            heard.append((choice.name, pcm))
            if choice == main:
                if failure == "cancel":
                    s.cancel.set()
                    raise InterruptedError
                if failure == "crash":
                    raise EOFError
                if failure == "slow":
                    raise TimeoutError
            return "می‌خواهم"
        yield decode

    monkeypatch.setattr(s, "_decoder", decoder)
    pcm = b"ab" * 8000
    s.pending.append(pcm)
    s.accepted = len(pcm)
    s.stop(False)
    s.worker(main, backup)
    if failure in ("busy", "ram"):
        assert loaded == [backup]
    if failure == "cancel":
        assert s.state == "cancelled" and not s.finals and heard == [("small", pcm)]
        return
    assert s.state == "done"
    name = "small" if failure == "none" else "base"
    assert s.read(0)[1]["finals"][0]["model"] == name
    assert heard == ([("small", pcm)] if failure in ("slow", "crash") else []) + [(name, pcm)]
    assert Path(s.session.journal_path).read_text(encoding="utf8") == "می‌خواهم\n"


def test_speech_preview_crash_and_desktop_priority(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from core import hardware
    s = speech.Stream(tmp_path / "test", False)
    main, small = speech.Choice("small", "a"), speech.Choice("base", "b")
    monkeypatch.setattr(hardware, "available_ram_mb", lambda: 8000)
    monkeypatch.setattr(speech.live_draft, "spare_capacity", lambda: True)
    closed = []

    @contextmanager
    def decoder(choice, *args):
        def decode(pcm, final):
            if not final:
                raise EOFError
            return choice.name
        try:
            yield decode
        finally:
            closed.append(choice)

    def run(decode, check=lambda: None):
        assert decode(b"ab", False) == ""
        assert decode(b"ab", True) == "small"
        s.busy = lambda: True
        check()
        assert main in closed
        assert decode(b"cd", True) == "base"

    monkeypatch.setattr(s, "_decoder", decoder)
    monkeypatch.setattr(s, "run", run)
    s.worker(main, small)
    assert closed == [small, main, small]


def test_speech_load_before_admission(tmp_path, monkeypatch):
    s = speech.Stream(tmp_path / "test", False)
    monkeypatch.setattr(speech, "fits", lambda _: True)
    monkeypatch.setattr(s, "_decoder", lambda *_: (_ for _ in ()).throw(EOFError()))
    monkeypatch.setattr(s, "run", lambda *_: pytest.fail("accepted without a decoder"))
    with pytest.raises(EOFError):
        s.worker(speech.Choice("small", "folder"), None)


def test_speech_busy():
    from types import SimpleNamespace
    counts = {"running": 0, "queued": 0}
    r = speech.Receiver(SimpleNamespace(queue_counts=lambda: counts))
    assert not r.busy()
    for key in counts:
        counts[key] = 1
        assert r.busy()
        counts[key] = 0
    r.desktop_busy = lambda: True
    assert r.busy()


def test_gpu_headroom(tmp_path, monkeypatch):
    from core import hardware
    monkeypatch.setattr(hardware, "available_ram_mb", lambda: 10000)
    (tmp_path / "model.bin").write_bytes(b"test")
    gpu = speech.Choice("small", str(tmp_path), "cuda")
    monkeypatch.setattr(hardware, "cuda_free_memory_mb", lambda: 100)
    assert not speech.fits(gpu)
    monkeypatch.setattr(hardware, "cuda_free_memory_mb", lambda: 4096)
    assert speech.fits(gpu)


@pytest.mark.parametrize("code, a, b, expected", [
    ("fa", "هم‌خانه", "من", "هم‌خانه من"), ("ar", "بيت", "جميل", "بيت جميل"),
    ("zh", "我", "好", "我好"), ("zh", "我", " 好", "我 好"),
    ("th", "คน", "ไทย", "คนไทย"), ("vi", "xin", "chào", "xin chào"),
    ("de", "Hallo", "Welt", "Hallo Welt"),
])
def test_live_cue_edges(code, a, b, expected):
    from types import SimpleNamespace
    lines = [SimpleNamespace(text=text) for text in (a, b)]
    assert speech.live_draft.final_text(lines, code) == (expected, False)
    bad = SimpleNamespace(text="!" * 128, tokens=[0] * 128, avg_logprob=float("nan"))
    assert speech.live_draft.final_text([bad], code)[1]


def test_transient_busy_deno(monkeypatch):
    from contextlib import nullcontext
    from core.backends.tinyasr import TinyASR
    engine = TinyASR("fa")
    monkeypatch.setattr(engine, "_prepare", lambda _: ("fa", nullcontext(), ".", lambda _: []))
    monkeypatch.setattr(engine, "load", lambda: True)
    monkeypatch.setattr(speech.subprocess, "Popen", lambda *a, **kw: nullcontext())
    busy = False

    def partial(source, child, rows, offset, duration, check, *args):
        nonlocal busy
        rows.append({"text": "partial"})
        busy = True
        check()
        busy = False

    monkeypatch.setattr(engine, "_read", partial)
    with pytest.raises(InterruptedError):
        engine.live_text(b"ab", lambda: busy)


def test_no_cold_fallback_below_floor(tmp_path, monkeypatch):
    from core import hardware
    monkeypatch.setattr(hardware, "available_ram_mb", lambda: 2300)
    s = speech.Stream(tmp_path / "test", False)
    monkeypatch.setattr(s, "_decoder", lambda *_: pytest.fail("loaded below floor"))
    with pytest.raises(MemoryError):
        s.worker(None, speech.Choice("base", "folder"))


def test_tiny_only_language(local):
    local.server.speech.configure(True, False)
    assert call(local, "start?language=ky")[0] == 202
    assert local.server.speech.current.language == "ky"


def test_decoder_deadlines_and_priority(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from contextlib import nullcontext

    s = speech.Stream(tmp_path / "speech", False)
    s.language = "fa"
    seen = []
    child = SimpleNamespace(poll=lambda: 1)
    monkeypatch.setattr(speech.subprocess, "Popen", lambda *a, **kw: nullcontext(child))

    def request(child, msg, active, deadline):
        assert active()
        seen.append((msg, deadline))
        return "ready" if "model" in msg else "result"

    monkeypatch.setattr(speech.live_draft, "_request", request)
    with s._decoder(speech.Choice("small", "a"), True) as decode:
        assert decode(bytes(320000), True) == "result"
        s.busy = lambda: True
        with pytest.raises(InterruptedError):
            decode(b"ab", True)
    assert seen[0][0]["live_slug"] == "small"
    assert seen[1][0]["language"] == "fa" and seen[1][1] == 10
    s.busy = lambda: False
    with s._decoder(speech.Choice("base", "b"), False, preview=True) as decode:
        assert decode(b"ab", False) == "result"
    assert seen[2][1] <= 2 and seen[3][1] <= 2


@pytest.mark.parametrize("slug", ["tiny", "base"])
def test_fallback_identity(tmp_path, monkeypatch, slug):
    cfg = dict(hub_folder=str(tmp_path), device="cpu", live_model="missing")
    folder = Path(speech.live_draft.draft_config(cfg, slug)["model_path"])
    folder.mkdir()
    (folder / "model.bin").write_bytes(b"\x07\0\0\0weights")
    (folder / "tokenizer.json").write_text("{}")
    monkeypatch.setattr(config, "load_config", lambda **kw: cfg)
    s = speech.Stream(tmp_path / "test", False)
    results = []
    monkeypatch.setattr(s, "worker", lambda *args: results.append(args))
    speech.launch(s)
    assert results == [(None, speech.Choice(slug, str(folder)))]
    s.language = "ky"
    speech.launch(s)
    assert len(results) == 1 and s.state == "failed"


def test_sole_model_yields_and_resumes(tmp_path, monkeypatch):
    from contextlib import contextmanager
    s = speech.Stream(tmp_path / "test", False)
    monkeypatch.setattr(speech, "fits", lambda _: True)
    starts = []

    @contextmanager
    def decoder(choice, *_):
        starts.append(choice)
        def decode(pcm, final):
            if len(starts) == 1:
                raise InterruptedError
            return "text"
        yield decode

    def run(decode, check):
        s.state = "open"
        assert decode(b"ab", True) == "text"
        s.busy = lambda: True
        check()
        assert s.feed(0, b"ab")[0] == 429
        s.busy = lambda: False
        check()
        assert s.feed(0, b"ab")[0] == 200
        assert decode(b"cd", True) == "text"

    monkeypatch.setattr(s, "_decoder", decoder)
    monkeypatch.setattr(s, "run", run)
    s.worker(speech.Choice("tinyasr-ky"), None)
    assert len(starts) == 3


@pytest.mark.parametrize("waiting", [True, False])
def test_backpressure_is_activity(tmp_path, waiting):
    s = speech.Stream(tmp_path, False)
    s.state = "open"
    s.waiting = waiting
    if not waiting:
        s.accepted = speech.WINDOW
    start = s.last
    for _ in range(3):
        s.last -= 55
        previous = s.last
        assert s.feed(1, b"ab")[0] == 409 and s.last == previous
        assert s.feed(0, b"ab")[0] == 429 and s.sequence == 0
        assert s.last >= start
    s.waiting = False
    s.processed = s.accepted
    assert s.feed(0, b"ab")[0] == 200
    s.started -= 7201
    assert s.feed(1, b"ab")[0] == 409


@pytest.mark.parametrize("model", ["kirinki-de", "tinyasr-fa", "small", "base", "tiny", "handoff", "same"])
@pytest.mark.parametrize("timeouts", [1, 2])
def test_model_timeout_drains_queue(tmp_path, monkeypatch, model, timeouts):
    from contextlib import nullcontext
    s = speech.Stream(tmp_path / "صدا", False)
    monkeypatch.setattr(speech, "fits", lambda _: True)
    heard = []

    def decode(pcm, final):
        assert final
        heard.append(pcm)
        if len(heard) <= timeouts:
            raise TimeoutError
        return "می‌روم"

    monkeypatch.setattr(s, "_decoder", lambda *_: nullcontext(decode))
    s.state = "open"
    for i in range(49):
        assert s.feed(i, b"ab" * 4000)[0] == 200
    s.stop(False)
    if model in ("same", "handoff"):
        backup = speech.Choice("base", "folder")
        s.worker(backup if model == "same" else speech.Choice("small", "main"), backup)
    elif model in ("base", "tiny"):
        s.worker(None, speech.Choice(model, "folder"))
    else:
        s.worker(speech.Choice(model, "folder" if model == "small" else ""), None)
    page = s.read(0)[1]
    assert page["state"] == "done" and s.processed == s.accepted
    assert len(heard) == 3 and heard[0] == heard[1] != heard[2]
    assert bool(page["warning"]) == (timeouts == 2)
    assert [x["start"] for x in page["finals"]] == ([0, 192000] if timeouts == 1 else [192000])
    assert Path(s.session.journal_path).read_text(encoding="utf8") == "می‌روم\n" * (3 - timeouts)


def test_backup_reload_timeouts_release_backpressure(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import Mock

    s = speech.Stream(tmp_path / "stream", False)
    decoder = Mock(side_effect=[nullcontext(Mock(side_effect=InterruptedError)), TimeoutError, TimeoutError])
    monkeypatch.setattr(speech, "fits", lambda _: True)
    monkeypatch.setattr(s, "_decoder", decoder)

    def run(decode, check):
        s.state = "open"
        assert decode(b"ab", True) == ""
        check()
        assert decoder.call_count == 3 and s.session.incomplete_reason
        assert s.feed(0, b"ab")[0] == 200

    monkeypatch.setattr(s, "run", run)
    s.worker(None, speech.Choice("base", "folder"))


def test_deno_cold_start_allowance(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from core.backends import tinyasr
    engine = tinyasr.TinyASR("fa")
    monkeypatch.setattr(engine, "_prepare", lambda _: ("fa", None, ".", lambda _: []))
    monkeypatch.setattr(engine, "load", lambda: True)
    monkeypatch.setattr(speech.subprocess, "Popen", lambda *a, **kw: nullcontext())
    clock = [0]
    monkeypatch.setattr(tinyasr, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def cold(source, child, rows, offset, duration, check, *args):
        clock[0] = 8
        assert not check()
        clock[0] = 30
        with pytest.raises(TimeoutError):
            check()

    monkeypatch.setattr(engine, "_read", cold)
    engine.live_text(b"ab", lambda: False)


@pytest.mark.parametrize("model", ["kirinki-de", "tinyasr-fa", "small", "base", "tiny"])
@pytest.mark.parametrize("reload", [False, True])
def test_model_repeated_interruptions(tmp_path, monkeypatch, model, reload):
    from contextlib import nullcontext
    s = speech.Stream(tmp_path / "صدا", False)
    monkeypatch.setattr(speech, "fits", lambda _: True)
    heard = []
    loads = []
    waits = []
    busy = False

    def decoder(choice, *_):
        assert not busy
        loads.append(choice)
        if reload and len(loads) in (2, 3):
            raise InterruptedError

        def decode(pcm, final):
            nonlocal busy
            heard.append(pcm)
            if len(loads) <= 3:
                busy = True
                raise InterruptedError
            s.stop(False)
            return "می‌روم"
        return nullcontext(decode)

    def wait(delay):
        nonlocal busy
        waits.append((delay, s.feed(s.sequence, b"ab")[0]))
        if len(waits) % 2 == 0:
            busy = False
        return False

    s.busy = lambda: busy
    monkeypatch.setattr(s.cancel, "wait", wait)
    monkeypatch.setattr(s, "_decoder", decoder)
    s.state = "open"
    for i in range(49):
        assert s.feed(i, b"ab" * 4000)[0] == 200
    if model in ("base", "tiny"):
        s.worker(None, speech.Choice(model, "folder"))
    else:
        s.worker(speech.Choice(model, "folder" if model == "small" else ""), None)
    assert s.state == "done" and s.processed == s.accepted
    assert len(waits) >= 3 and all(delay > 0 and code == 429 for delay, code in waits)
    assert heard == [b"ab" * 192000] * (2 if reload else 4) + [(b"ab" * 4000).ljust(12800, b"\0")]
    assert [x["start"] for x in s.finals] == [0, 192000]
    assert Path(s.session.journal_path).read_text(encoding="utf8") == "می‌روم\n" * 2


@pytest.mark.parametrize("failure", ["cancel", "crash", "idle", "wall", "wait_cancel"])
def test_sole_model_retry_is_bounded(tmp_path, monkeypatch, failure):
    from contextlib import nullcontext
    s = speech.Stream(tmp_path / "test", False)
    monkeypatch.setattr(speech, "fits", lambda _: True)
    calls = []

    def decode(pcm, final):
        calls.append(pcm)
        if failure == "crash" or len(calls) > 2:
            raise RuntimeError
        if failure in ("idle", "wall", "wait_cancel"):
            raise InterruptedError
        s.cancel.set()
        raise TimeoutError

    def wait(delay):
        if failure == "idle":
            s.last -= speech.IDLE
        elif failure == "wall":
            s.started -= 7200
        else:
            s.stop(True)
        return s.cancel.is_set()

    monkeypatch.setattr(s, "_decoder", lambda *_: nullcontext(decode))
    monkeypatch.setattr(s.cancel, "wait", wait)
    s.state = "open"
    assert s.feed(0, b"ab" * 4000)[0] == 200
    s.stop(False)
    s.worker(speech.Choice("tinyasr-fa"), None)
    assert s.state == ("cancelled" if "cancel" in failure else "failed")
    assert len(calls) == 1
    assert not s.finals


def test_use_tiny_when_base_will_not_fit(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from core import hardware
    monkeypatch.setattr(hardware, "available_ram_mb", lambda: 2500)
    cfg = dict(hub_folder=str(tmp_path), device="cpu", live_model="missing")
    for slug in ("base", "tiny"):
        folder = Path(speech.live_draft.draft_config(cfg, slug)["model_path"])
        folder.mkdir()
        (folder / "model.bin").write_bytes(b"\x07\0\0\0weights")
        (folder / "tokenizer.json").write_text("{}")
    monkeypatch.setattr(config, "load_config", lambda **kw: cfg)
    s = speech.Stream(tmp_path / "test", False)
    monkeypatch.setattr(s, "_decoder", lambda choice, *_: nullcontext(lambda *args: choice.name))
    results = []
    def run(decode, check):
        results.append(decode(b"ab", True))
        assert s.model == "tiny"

    monkeypatch.setattr(s, "run", run)
    speech.launch(s)
    assert results == ["tiny"]


def test_late_tiny_label(tmp_path, monkeypatch):
    from contextlib import nullcontext
    s = speech.Stream(tmp_path / "test", False)
    s.tiny = speech.Choice("tiny", "c")
    monkeypatch.setattr(speech, "fits", lambda model: model.name != "base")

    def decoder(choice, *_):
        def work(*args):
            if choice.name == "small":
                raise EOFError
            return choice.name
        return nullcontext(work)

    def run(decode, check):
        assert decode(b"ab", True) == "tiny"
        assert s.model == "tiny"

    monkeypatch.setattr(s, "_decoder", decoder)
    monkeypatch.setattr(s, "run", run)
    s.worker(speech.Choice("small", "a"), speech.Choice("base", "b"))
