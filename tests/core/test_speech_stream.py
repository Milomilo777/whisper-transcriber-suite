"""Local PCM ingress. Loopback only, no device or provider."""
import json
import threading
import time

import pytest

from core import config, offline
from core.server import ServerHandle, speech
from tests.core.test_server_security import _RunningServer, _request, _SHARED, _wait_terminal


def wait_for(predicate):
    deadline = time.monotonic() + 5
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
                assert gates[len(heard) - 1].wait(5)
        return "می‌روم"

    stream = speech.Stream(tmp_path / "صدا", True)
    thread = threading.Thread(target=stream.run, args=(decode,))
    thread.start()
    wait_for(lambda: stream.state == "open")
    block = b"\x23\x40" * 4000
    for index, gate in enumerate(gates):
        for _ in range(200):
            if stream.feed(stream.sequence, block)[0] != 200:
                break
        wait_for(lambda: len(heard) > index)
        assert 0 < stream.accepted - stream.processed <= speech.WINDOW
        assert stream.feed(stream.sequence, block)[0] == 429
        gate.set()
        if not index:
            wait_for(lambda: stream.processed >= 32000 * 12)
    stream.stop(False)
    thread.join(5)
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
