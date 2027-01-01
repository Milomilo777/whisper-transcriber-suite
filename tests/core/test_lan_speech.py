"""The queue only trusts an explicitly paired, pinned private endpoint."""
from contextlib import ExitStack, contextmanager, nullcontext
from email.message import Message
import hashlib
import io
import ssl
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

with ExitStack() as guards:
    for target in ("socket.socket.connect", "socket.create_connection", "urllib.request.urlopen",
                   "subprocess.Popen", "secrets.token_urlsafe", "secrets.token_hex"):
        guards.enter_context(patch(target, side_effect=AssertionError("unexpected external access")))
    from core.backends import lan_speech as lan
    from core.server import httpd, lan_queue, tls

CODE = "wts1:192.168.1.2:8765:" + "a" * 64 + ":" + "b" * 64
OPTIONS = dict(model="tiny", words=True, language="fa", translate=False)


@pytest.mark.parametrize("old, new", [("wts1","http"),("192.168.1.2","8.8.8.8"),
    ("192.168.1.2","127.0.0.1"),("8765","0"),("8765","443/path"),("bbbb","\r\nX:1")])
def test_pair(old, new):
    assert lan.parse_code(CODE).host == "192.168.1.2"
    with pytest.raises(ValueError):
        lan.parse_code(CODE.replace(old, new))


def result(text="می‌روم"):
    word = dict(word=text, start=0, end=1, probability=.5)
    return dict(model="tiny", duration=1, language="fa",
                segments=[dict(start=0, end=1, text=text, words=[word])])


@pytest.mark.parametrize("text", ["می‌روم", "عَرَبي٢", "中文", "ไทย", "Tiếng Việt"])
@pytest.mark.parametrize("fault", ["script", "clock", "words", "type", "model", "duration", "extra"])
def test_reply(text, fault):
    data = result(text)
    assert lan.validate(data, OPTIONS, 1) == data
    row = data["segments"][0]
    if fault == "script":
        row["text"] = row["words"][0]["word"] = "<script>" + text
    if fault == "clock":
        row["end"] = float("inf")
    if fault == "words":
        row["words"] = []
    if fault == "type":
        row["words"][0]["probability"] = True
    if fault == "model":
        data["model"] = "base"
    if fault == "duration":
        data["duration"] = 2
    if fault == "extra":
        row["path"] = "../" + text
    if fault == "script":
        from core.writers import srt, vtt
        rows = lan.validate(data, OPTIONS, 1)["segments"]
        assert rows[0]["text"] == "<script>" + text
        assert "<script>" not in srt.write(rows) and "<script>" not in vtt.write(rows)
    elif fault in ("words", "type"):
        assert lan.validate(data, OPTIONS, 1)["segments"] == [dict(start=0, end=1, text=text, words=[])]
    else:
        with pytest.raises(ValueError):
            lan.validate(data, OPTIONS, 1)


class Socket:
    def __init__(self, response=b""):
        self.response = response
        self.writes = []

    def makefile(self, *args, **kwargs):
        if kwargs.get("buffering") == 0:
            return io.BytesIO(self.interim)
        return io.BytesIO(self.response)

    def getpeercert(self, binary_form):
        return b"cert"

    def send(self, block):
        self.writes.append(bytes(block))
        return len(block)

    def sendall(self, block):
        self.writes.append(block)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def setsockopt(self, *args):
        pass

    def ioctl(self, *args):
        pass

    def settimeout(self, value):
        pass

    def connect(self, address):
        pass


def http(headers=b"", data=b"{}", status=200):
    return Socket(b"HTTP/1.1 %d reply\r\nContent-Type: application/json\r\n" % status
                  + headers + b"Content-Length: %d\r\n\r\n" % len(data) + data)


@pytest.mark.parametrize("response", [
    http(b"Content-Length: 2\r\n"), http(b"Transfer-Encoding: chunked\r\n"),
    http(status=302), http(status=401), http(status=404), http(status=409),
    http(data=b'{"a":1,"a":2}'), http(data=b"[]"), http(data=b" "*1025),
    Socket(http().response[:-1])])
def test_response_framing(response):
    assert lan._reply(http(), 1024) == {}
    with pytest.raises((lan.Refused, ValueError)):
        lan._reply(response, 1024)


def test_long_decode_sends_many_pulses():
    """A pulse every 10 s for about forty minutes."""
    pulse = b"HTTP/1.1 100 Continue\r\n\r\n"
    assert lan._reply(Socket(pulse * 250 + http().response), 1024) == {}
    with pytest.raises(lan.http.client.HTTPException):
        lan._reply(Socket(pulse * 250), 1024)


def connection(monkeypatch, sock):
    monkeypatch.setattr(lan.socket, "socket", lambda *a: sock)
    monkeypatch.setattr(lan.ssl.SSLContext, "wrap_socket", lambda *a: sock)
    monkeypatch.setattr(lan.offline, "is_offline", lambda *a: False)
    return CODE.replace("a" * 64, hashlib.sha256(b"cert").hexdigest())


def test_pin_before_headers(monkeypatch):
    sock = http()
    valid = connection(monkeypatch, sock)
    with pytest.raises(lan.Refused, match="certificate"):
        lan.send(CODE, OPTIONS, io.BytesIO(), 50, lambda: False, lambda n: None)
    assert not sock.writes
    assert lan._request(lan.parse_code(valid), OPTIONS, io.BytesIO(), 50, "", lambda: False, lambda n: None) == {}
    assert len(sock.writes) == 1


@pytest.mark.parametrize("at", [10, 50, 90])
def test_stream_cancel(monkeypatch, at):
    sock = http()
    peer = lan.parse_code(connection(monkeypatch, sock))
    ticks = []
    audio = io.BytesIO(bytes(131072 * 10))
    with pytest.raises(ValueError):
        lan._request(peer, OPTIONS, audio, 131072 * 10, "a"*64, lambda: at in ticks, ticks.append)
    assert ticks[-1] == at
    assert len(sock.writes) == at // 5 + 1
    assert sum(map(len, sock.writes[1:])) == len(audio.getvalue()) * at // 100


def test_offline(monkeypatch):
    monkeypatch.setattr(lan.offline, "is_offline", lambda *a: True)
    monkeypatch.setattr(lan.socket, "socket", lambda *a: pytest.fail("connected"))
    with pytest.raises(lan.offline.OfflineModeError):
        lan.send(CODE, OPTIONS, io.BytesIO(), 100, lambda: False, lambda n: None)


@pytest.mark.parametrize("fault", ["lost", "late", "digest", "revision", "ok"])
def test_only_one_send(monkeypatch, fault):
    data = bytes(32044)
    calls = []
    rev = "a"*64

    def request(*args):
        calls.append(args[4])
        if not args[4]:
            return dict(revision=rev)
        if fault == "lost":
            raise ConnectionError
        return dict(result(), revision="b"*64 if fault == "revision" else rev,
                    sha256="bad" if fault == "digest" else hashlib.sha256(data).hexdigest())

    monkeypatch.setattr(lan, "_request", request)

    def send():
        return lan.send(CODE, OPTIONS, io.BytesIO(data), len(data),
                        lambda: fault == "late" and len(calls) == 2, lambda n: None)

    if fault == "ok":
        assert send() == result()
    else:
        with pytest.raises(lan.Refused):
            send()
    assert calls == ["", rev]


@pytest.mark.parametrize("fault", ["no_password", "no_tls", "wrong_key", "duplicate", "path",
                                   "size", "origin", "duplicate_option", "bad_size", "alias"])
def test_private_check(monkeypatch, fault):
    srv = SimpleNamespace(token="configured", ssl_context=True, lan_key="b"*64, manager=None,
                          server_port=8765, lan_pin="a"*64, max_upload_bytes=9999)
    def check(key):
        if key != srv.lan_key:
            raise PermissionError

    srv.speech_access = SimpleNamespace(check=check)
    monkeypatch.setattr(lan_queue.lan_decoder, "prepare", lambda *a: None)
    monkeypatch.setattr(lan_queue.lan_decoder, "capabilities", lambda *a: "rev")
    headers = Message()
    for key, value in {"X-WTS-Key": srv.lan_key, "X-WTS-Options": "{}", "X-WTS-Size": "500",
                       "X-WTS-Revision": "-", "Content-Length": "0"}.items():
        headers[key] = value
    h = SimpleNamespace(_srv=srv, connection=Socket(), headers=headers, path=lan.CHECK, requestline="POST " + lan.CHECK + " HTTP/1.1")
    monkeypatch.setattr(ssl, "SSLSocket", Socket)
    with ExitStack() as stack:
        assert lan_queue._process(h, stack) == {"revision": "rev"}
    if fault == "no_password":
        srv.token = ""
    if fault == "no_tls":
        srv.ssl_context = None
    if fault == "wrong_key":
        srv.lan_key = "other"
    if fault == "duplicate":
        headers["X-WTS-Key"] = "other"
    if fault == "path":
        h.path += "?query"
    if fault == "size":
        srv.max_upload_bytes = 499
    if fault == "duplicate_option":
        headers.replace_header("X-WTS-Options", '{"words":true,"words":false}')
    if fault == "bad_size":
        headers.replace_header("X-WTS-Size", "+500")
    if fault == "alias":
        h.requestline = "POST /other HTTP/1.1"
    if fault == "origin":
        headers["Origin"] = "null"
    with ExitStack() as stack, pytest.raises((ValueError, PermissionError)):
        lan_queue._process(h, stack)


def test_web_listener_keeps_normal_routing_and_logs(monkeypatch):
    handler = SimpleNamespace(_srv=SimpleNamespace(speech_access=None), path=lan.CHECK,
                              _route=Mock(side_effect=RuntimeError("normal route")),
                              address_string=lambda: "127.0.0.1")
    log = Mock()
    monkeypatch.setattr(httpd.logger, "info", log)
    httpd.JobRequestHandler.log_message(handler, "request")
    log.assert_called_once()
    with pytest.raises(RuntimeError, match="normal route"):
        httpd.JobRequestHandler.do_POST(handler)


def test_auto_language_and_timeline():
    data = result()
    opts = dict(OPTIONS, language="")
    data["language"] = "zzz"
    with pytest.raises(ValueError):
        lan.validate(data, opts, 1)
    data["language"] = "fa"
    data["segments"].append(result()["segments"][0])
    with pytest.raises(ValueError):
        lan.validate(data, opts, 1)


def test_frame_roundoff():
    data = result()
    data["segments"][0]["end"] = 0.1 + 0.2
    data["segments"][0]["words"][0]["end"] = .3
    second = result()["segments"][0]
    second["start"] = second["words"][0]["start"] = .3
    data["segments"].append(second)
    assert lan.validate(data, OPTIONS, 1) == data


def test_store_route_unavailable(monkeypatch):
    from core import distribution

    monkeypatch.setattr(distribution, "is_store_build", lambda: True)
    monkeypatch.setattr(lan, "_request", lambda *a: pytest.fail("network attempted"))
    with pytest.raises(lan.Refused):
        lan.send(CODE, OPTIONS, io.BytesIO(), 100, lambda: False, lambda n: None)


@pytest.mark.parametrize("text", ["می‌روم", "عَرَبي٢", "中文", "ไทย", "Tiếng Việt"])
def test_preserve_line_without_words(text):
    data = result(text)
    data["segments"][0]["words"] = None
    assert lan.validate(data, OPTIONS, 1)["segments"] == [dict(start=0, end=1, text=text, words=[])]


@pytest.mark.parametrize("case", ["slow", "cancel", "stall"])
def test_upload_slices(monkeypatch, case):
    sock = http()
    peer = lan.parse_code(connection(monkeypatch, sock))
    clock, sent = [0.], bytearray()
    monkeypatch.setattr(lan, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    sock.settimeout = Mock()
    def send(block):
        if sent and (clock[0] < 9 or case != "slow"):
            delay = sock.settimeout.call_args.args[0]
            assert 0 < delay <= .5 and clock[0] <= 60
            clock[0] += delay
            raise TimeoutError
        n = len(block) if sent else 7
        sent.extend(block[:n])
        return n
    sock.send = send
    data = bytes(range(256)) * 512
    with (pytest.raises(TimeoutError) if case == "stall" else
          pytest.raises(lan.Refused) if case == "cancel" else nullcontext()):
        lan._request(peer, OPTIONS, io.BytesIO(data), len(data), "a"*64,
                     lambda: case == "cancel" and clock[0] >= 1, lambda _: None)
    assert sent == (data if case == "slow" else data[:7])
    assert clock[0] == {"slow": 9, "cancel": 1, "stall": httpd._UPLOAD_STALL_S}[case]


def test_slow_upload_renews_per_server_block(monkeypatch):
    sock = http()
    peer = lan.parse_code(connection(monkeypatch, sock))
    clock = [0.]
    monkeypatch.setattr(lan, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    def send(block):
        if clock[0] % 40 != 39.5:
            clock[0] += .5
            raise TimeoutError
        clock[0] += .5
        return min(len(block), httpd._UPLOAD_BLOCK)
    sock.send = send
    size = 3 * httpd._UPLOAD_BLOCK
    lan._request(peer, OPTIONS, io.BytesIO(bytes(size)), size, "a"*64, lambda: False, lambda _: None)
    assert clock[0] == 120


def test_cold_preflight(monkeypatch):
    sock = http()
    delays = []
    sock.settimeout = delays.append
    peer = lan.parse_code(connection(monkeypatch, sock))
    lan._request(peer, OPTIONS, io.BytesIO(), 50, "", lambda: False, lambda n: None)
    assert delays == [6, .5] and sock.silence == 15
    delays.clear()
    lan._request(peer, {"action": "preview"}, io.BytesIO(), 0, "", lambda: False, lambda n: None)
    assert delays == [6, .5] and sock.silence == 6


@pytest.mark.parametrize("lang", ["fa", "ar", "zh-Hans,zh-CN", "th", "vi", None])
def test_english_only_warning(lang, monkeypatch):
    from core.task import TranscriptionTask
    monkeypatch.setattr(lan.offline, "is_offline", lambda: False)
    task = TranscriptionTask("sample.wav")
    task.source_identity = (1, 2, 3)
    task.lan_model = "tiny.en"
    task.language = lang
    assert "English" in lan.refusal(task, {})
    task.language = "en"
    assert not lan.refusal(task, {})
    task.lan_model = "tiny"
    task.language = lang
    assert not lan.refusal(task, {})
    assert "speaker" in lan.refusal(task, {"diarization_enabled": True})


@pytest.mark.parametrize("state", ["busy", "loading"])
@pytest.mark.parametrize("stop", ["cancel", "offline", "ready", "timeout"])
def test_wait_for_peer(monkeypatch, state, stop):
    elapsed, calls, ticks = [0.], [], []
    data = bytes(32044)
    rev = "a"*64

    def request(peer, opts, stream, size, revision, *args, **kwargs):
        calls.append((elapsed[0], revision))
        if revision:
            assert opts["model"] == "base"
            return dict(result(), model="base", revision=rev, sha256=hashlib.sha256(data).hexdigest())
        if elapsed[0] >= 60 and stop != "timeout":
            return dict(model="base", revision=rev)
        if state == "busy":
            return lan._reply(http(status=409), 1024)
        return dict(model="base", loading=True)

    monkeypatch.setattr(lan, "_request", request)
    monkeypatch.setattr(lan, "time", SimpleNamespace(monotonic=lambda: elapsed[0],
                        sleep=lambda n: elapsed.__setitem__(0, elapsed[0]+n)))
    monkeypatch.setattr(lan.offline, "is_offline", lambda: stop == "offline" and elapsed[0] >= .3)
    def send():
        return lan.send(CODE, OPTIONS, io.BytesIO(data), len(data),
                        lambda: stop == "cancel" and elapsed[0] >= .3, ticks.append, name="Office")

    if stop == "ready":
        assert send()["model"] == "base"
        assert 60 <= elapsed[0] <= 80 and calls[-1][1] == rev
        assert calls[2][0]-calls[1][0] > calls[1][0]
        assert all(not revision for _, revision in calls[:-1])
    else:
        with pytest.raises(lan.offline.OfflineModeError if stop == "offline" else lan.Refused):
            send()
        assert all(not revision for _, revision in calls)
        assert 240 <= elapsed[0] <= 43201 if stop == "timeout" else elapsed[0] <= .6
    assert -1 in ticks


@pytest.mark.parametrize("case", ["right", "wrong", "public", "offline", "cancel"])
def test_moved_peer(monkeypatch, case):
    old, new, upload = http(), http(), http()
    code = connection(monkeypatch, old)
    old.getpeercert = lambda **kw: b"other"
    if case == "wrong":
        new.getpeercert = old.getpeercert
    data, rev = bytes(32044), "a"*64
    new.response = http(data=lan.json.dumps(dict(revision=rev, model="base")).encode()).response
    upload.response = http(data=lan.json.dumps(dict(result(), model="base", revision=rev,
                           sha256=hashlib.sha256(data).hexdigest())).encode()).response
    upload.interim = b"HTTP/1.1 100 Continue\r\n\r\n"
    sockets = iter([old, new, upload])
    names, connections, updates = [], [], []
    for sock in (old, new, upload):
        sock.connect = connections.append
    monkeypatch.setattr(lan.socket, "socket", lambda *a: next(sockets))
    monkeypatch.setattr(lan.ssl.SSLContext, "wrap_socket", lambda ctx, raw: raw)
    def resolve(name, *args):
        names.append(name)
        ip = "8.8.8.8" if case == "public" or name == "Office" else "10.1.2.3"
        return [(2, 1, 6, "", (ip, 123))]
    monkeypatch.setattr(lan.socket, "getaddrinfo", resolve)
    monkeypatch.setattr(lan.offline, "is_offline", lambda: bool(names) and case == "offline")
    def send():
        return lan.send(code, OPTIONS, io.BytesIO(data), len(data), lambda: bool(names) and case == "cancel",
                        lambda n: None, name="Office", notify=lambda *a: updates.append(a))
    if case == "right":
        assert send()["model"] == "base" and updates[-1] == ("10.1.2.3", "base")
        assert upload.writes[1:] == [data]
    else:
        with pytest.raises(lan.offline.OfflineModeError if case == "offline" else lan.Refused):
            send()
        assert not new.writes and not upload.writes and not updates
    assert not old.writes
    assert connections == [("192.168.1.2", 8765)] + [("10.1.2.3", 8765)] * {"right": 2, "wrong": 1}.get(case, 0)
    assert names == (["Office"] if case in ("offline", "cancel") else ["Office", "Office.local"])


@pytest.mark.parametrize("bad", [dict(model="tiny", loading=1), dict(model="base", revision="bad"),
    dict(model="base", revision="a"*64, extra=True), dict(model=["tiny"]), dict(model="全角"),
    dict(model="tiny", unsupported=True), dict(model="tiny", loading=True, revision="a"*64)])
def test_bad_check_cannot_change_pair(monkeypatch, bad):
    calls, changes = [], []
    def request(*args, **kwargs):
        calls.append(args[4])
        return bad.copy()
    monkeypatch.setattr(lan, "_request", request)
    with pytest.raises(lan.Refused):
        lan.send(CODE, OPTIONS, io.BytesIO(), 100, lambda: False, lambda _: None, name="Office",
                 notify=lambda *a: changes.append(a))
    assert calls == [""] and not changes


@pytest.mark.parametrize("end", ["changed", "busy_after", "lost", "cancel", "offline"])
def test_switch_before_body(monkeypatch, end):
    rev, data = "a"*64, bytes(32044)
    def response(**fields):
        return http(data=lan.json.dumps(fields).encode())
    first = response(model="tiny", revision=rev)
    declined = http()
    declined.interim = b"HTTP/1.1 409 Conflict\r\n"
    again = response(model="base", revision=rev)
    upload = response(**dict(result(), model="base"), revision=rev, sha256=hashlib.sha256(data).hexdigest())
    upload.interim = b"HTTP/1.1 100 Continue\r\n\r\n"
    if end == "busy_after":
        upload.response = http(status=409).response
    if end == "lost":
        upload.response = b""
    attempts, clock = [], [0.]
    code = connection(monkeypatch, first)
    def connect(*args):
        attempts.append(1)
        return [first, declined, again, upload][len(attempts)-1]
    monkeypatch.setattr(lan.socket, "socket", connect)
    monkeypatch.setattr(lan.ssl.SSLContext, "wrap_socket", lambda ctx, raw: raw)
    monkeypatch.setattr(lan, "time", SimpleNamespace(monotonic=lambda: clock[0],
                        sleep=lambda n: clock.__setitem__(0, clock[0]+n)))
    monkeypatch.setattr(lan.offline, "is_offline", lambda: end == "offline" and clock[0] > 0)
    def run():
        return lan.send(code, OPTIONS, io.BytesIO(data), len(data),
                        lambda: end == "cancel" and clock[0] > 0, lambda _: None, name="Office")
    if end == "changed":
        assert run()["model"] == "base"
    else:
        with pytest.raises(lan.offline.OfflineModeError if end == "offline" else lan.Refused):
            run()
    assert len(declined.writes) == 1 and b"X-WTS-Ready: 1" in declined.writes[0]
    if end in ("cancel", "offline"):
        assert len(attempts) == 2 and not upload.writes
    else:
        assert len(attempts) == 4 and upload.writes[1:] == [data]
        assert b'"model":"base"' in upload.writes[0]


@pytest.mark.parametrize("language", ["fa", "ar", "zh", "th", "vi", "en"])
def test_server_selection_before_continue(monkeypatch, language):
    from contextlib import nullcontext
    from core import lan_pair
    options = dict(OPTIONS, language=language, model="tiny")
    manager = SimpleNamespace(lan_job=lambda: nullcontext(lambda: False))
    srv = SimpleNamespace(token="configured", ssl_context=True, manager=manager, max_upload_bytes=9999,
                          speech_access=SimpleNamespace(check=lambda k: None))
    h = SimpleNamespace(_srv=srv, connection=Socket(), headers=Message(), path=lan.CHECK,
                        requestline="POST " + lan.CHECK + " HTTP/1.1")
    monkeypatch.setattr(ssl, "SSLSocket", Socket)
    monkeypatch.setattr(lan_pair, "selected_model", lambda: "tiny.en")
    monkeypatch.setattr(lan_queue.lan_decoder, "prepare", lambda *a: True)
    monkeypatch.setattr(lan_queue.lan_decoder, "capabilities", lambda m, opts: opts["model"]*2)
    for key, value in {"X-WTS-Key": "test", "X-WTS-Options": lan.json.dumps(options), "X-WTS-Size": "500",
                       "X-WTS-Revision": "-", "X-WTS-Ready": "1", "Content-Length": "0"}.items():
        h.headers[key] = value
    with ExitStack() as stack:
        checked = lan_queue._process(h, stack)
        assert checked == (dict(model="tiny.en", revision="tiny.entiny.en") if language == "en"
                           else dict(model="tiny.en", unsupported=True))
        monkeypatch.setattr(lan_pair, "selected_model", lambda: "base")
        assert lan_queue._process(h, stack) == dict(model="base", revision="basebase")
        h.path, h.requestline = lan.SEND, "POST " + lan.SEND + " HTTP/1.1"
        h.headers.replace_header("Content-Length", "500")
        h.headers.replace_header("X-WTS-Revision", "tinytiny")
        h.send_response_only = lambda status: pytest.fail("Accepted changed model")
        with pytest.raises(RuntimeError):
            lan_queue._process(h, stack)


@pytest.mark.parametrize("text", [" Int -> string", "，再见", "?", " He said “", "می‌روم\t<۳", "عربي\n\n--> ب", "ไทย\x00>", "Việt\r\n<3"])
def test_finished_text(text):
    from core.writers import srt
    from core.writers.base import normalize_text
    data = result(text)
    data["segments"][0]["words"][0]["word"] = "misaligned"
    rows = lan.validate(data, OPTIONS, 1)["segments"]
    assert rows[0]["text"] == normalize_text("|" + text + "|")[1:-1]
    assert not rows[0]["words"]
    output = srt.write(rows)
    assert output.count("-->") == 1 and "\x00" not in output and "\n\n" not in output.strip()


@pytest.mark.parametrize("text", ["می‌روم", "中文", "ไทย", "Việt", "عَرَبي"])
def test_overlapping_lines(text):
    data = result(text)
    data["segments"].append(dict(text="好", start=.6, end=1))
    for end in (1, .5):
        data["segments"][0]["words"][0]["end"] = end
        a, b = lan.validate(data, OPTIONS, 1)["segments"]
        assert a["end"] == b["start"] == .6 and a["text"] == text and b["text"] == "好"
        assert bool(a["words"]) == (end == .5)


def test_trailing_mark_does_not_shorten_speech():
    data = result()
    data["segments"].append(dict(text="?", start=0, end=0))
    row, = lan.validate(data, OPTIONS, 1)["segments"]
    assert row["end"] == 1 and row["text"] == "می‌روم?"


def test_mark_exposing_reversed_starts():
    data = result()
    data.update(duration=10, segments=[dict(text=t, start=a, end=b) for t, a, b in
                [("A", 8, 10), (".", 0, 1), ("B", 2, 3)]])
    rows = lan.validate(data, OPTIONS, 10)["segments"]
    assert "".join(r["text"] for r in rows) == "A.B"
    assert all(0 <= r["start"] <= r["end"] <= 10 for r in rows)


def test_displaced_mark():
    from core.writers import srt
    data = result("Hello")
    line = data["segments"][0]
    line["words"][0]["word"] += "?"
    data["duration"] = 8
    data["segments"] += [dict(text="?", start=6.6, end=8, words=None),
                         dict(text=" good", start=4, end=8, words=None)]
    rows = lan.validate(data, OPTIONS, 8)["segments"]
    assert "".join(r["text"] for r in rows) == "Hello? good"
    assert all(a["end"] <= b["start"] for a, b in zip(rows, rows[1:]))
    assert srt.write(rows).count("?") == 1


@pytest.mark.parametrize("fault", ["bad_time", "wrong_hash", "cancel", "valid", "bad_word"])
def test_verified_recovery(fault, tmp_path, monkeypatch):
    from core import config, convert, _checkpoint
    monkeypatch.setattr(_checkpoint, "user_data_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "user_data_dir", lambda: tmp_path)
    data, rev = bytes(32044), "a"*64
    calls = []
    def request(*args):
        calls.append(args[4])
        if not args[4]:
            return dict(revision=rev)
        reply = result("می‌روم -> 中文")
        if fault == "bad_time":
            reply["segments"][0]["end"] = -1
        if fault == "bad_word":
            reply["segments"][0]["words"][0]["start"] = -1
        return dict(reply, revision=rev,
                    sha256="bad" if fault == "wrong_hash" else hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(lan, "_request", request)
    with pytest.raises(lan.Refused) if fault not in ("valid", "bad_word") else nullcontext() as error:
        rows = lan.send(CODE, OPTIONS, io.BytesIO(data), len(data),
                        lambda: fault == "cancel" and len(calls) == 2, lambda _: None)["segments"]
        assert rows[0]["text"] == "می‌روم -> 中文"
        assert bool(rows[0]["words"]) == (fault == "valid")
    files = list((tmp_path / "transcript-recovery").glob("*"))
    if fault in ("bad_time", "cancel"):
        assert "recovery copy was saved" in lan.safe_reason(str(error.value))
        assert len(files) == 1 and files[0].suffix == ".json"
        row, = convert.parse_to_segments(str(files[0]))
        assert row["text"] == "می‌روم -> 中文" and row["start"] == 0
        if fault == "cancel":
            assert row["end"] == 1
    else:
        assert not files


def test_upload_budget_and_awake(monkeypatch):
    from core import keep_awake
    active, seen = [], []
    @contextmanager
    def awake():
        active.append(True)
        yield
        active.pop()
    monkeypatch.setattr(keep_awake, "keep_awake", awake)
    clock = [0.]
    monkeypatch.setattr(lan_queue, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    size = 20 << 20
    manager = SimpleNamespace(lan_job=lambda: nullcontext(lambda: False))
    access = SimpleNamespace(check=lambda k: None, busy=lambda: False)
    srv = SimpleNamespace(token="ok", ssl_context=True, speech_access=access,
                          manager=manager, max_upload_bytes=size)
    headers = Message()
    for k, v in {"X-WTS-Key": "ok", "X-WTS-Revision": "rev", "Content-Length": str(size),
                 "X-WTS-Options": "{}", "X-WTS-Size": str(size)}.items():
        headers[k] = v
    h = SimpleNamespace(_srv=srv, headers=headers, path=lan.SEND, connection=Socket(),
                        requestline="POST " + lan.SEND + " HTTP/1.1", _reader=SimpleNamespace())
    monkeypatch.setattr(ssl, "SSLSocket", Socket)
    h._set_deadline = lambda t: setattr(h._reader, "deadline", t)
    def read(n):
        seen.append((clock[0], h._reader.deadline, bool(active)))
        clock[0] += 3
        return bytes(n)
    h.rfile = SimpleNamespace(read=read)
    monkeypatch.setattr(lan_queue.select, "select", lambda *a: ([],[],[]))
    monkeypatch.setattr(lan_queue.lan_decoder, "capabilities", lambda *a: "rev")
    def decode(*args):
        seen.append((clock[0], None, bool(active)))
        return dict(duration=(size-44)/32000)
    monkeypatch.setattr(lan_queue.lan_decoder, "decode", decode)
    with ExitStack() as stack:
        lan_queue._process(h, stack)
    assert all(x[2] for x in seen) and not active
    assert clock[0] > 900 and all(deadline == t + httpd._UPLOAD_STALL_S for t, deadline, _ in seen[:-1])
    clock[0] = 0
    monkeypatch.setattr(httpd, "_UPLOAD_MAX_TOTAL_S", 75)
    with ExitStack() as stack, pytest.raises(TimeoutError):
        lan_queue._process(h, stack)


@pytest.mark.parametrize("kind", ["handshake", "disconnect"])
def test_web_diagnostics(kind, caplog):
    import logging
    caplog.set_level(logging.INFO, logger=httpd.logger.name)
    for speech in (None, object()):
        caplog.clear()
        srv = SimpleNamespace(ssl_context=Mock(), speech_access=speech)
        addr = ("192.168.1.22", 12)
        error = ConnectionResetError("test reason")
        srv.ssl_context.wrap_socket.side_effect = error
        if kind == "handshake":
            httpd.JobHTTPServer.finish_request(srv, Mock(), addr)
        else:
            try:
                raise error
            except ConnectionError:
                httpd.JobHTTPServer.handle_error(srv, None, addr)
        assert ("test reason" in caplog.text) == (speech is None)
        assert (addr[0] in caplog.text) == (speech is None)


def test_actual_leaf_only_on_speech(tmp_path):
    cert, key = tmp_path/"cert.pem", tmp_path/"key.pem"
    tls.generate_self_signed_cert(cert, key, hosts=["localhost"])
    pem = cert.read_bytes()
    cert.write_bytes("# خانه\nBag Attributes\n".encode() + pem + pem)
    assert not hasattr(tls.build_server_ssl_context(cert, key), "lan_pin")
    ctx = tls.build_server_ssl_context(cert, key, speech=True)
    assert ctx.lan_pin == hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.decode())).hexdigest()


def test_sliced_reply(monkeypatch):
    import socket
    sock = http()
    sock.interim = b"HTTP/1.1 100 Continue\r\nX-WTS-Pulse: 1\r\n\r\n"
    sock.settimeout = Mock()
    sock.setsockopt = Mock()
    sock.ioctl = Mock()
    peer = lan.parse_code(connection(monkeypatch, sock))
    assert lan._request(peer, OPTIONS, io.BytesIO(bytes(50)), 50, "a"*64,
                        lambda: False, lambda p: None, ready=True) == {}
    sock.setsockopt.assert_any_call(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    assert 0 < sock.settimeout.call_args.args[0] <= 1 and sock.silence == 180
    assert b"X-WTS-Pulse: 1" in sock.writes[0]


@pytest.mark.parametrize("case", ["answer", "silent", "cancel"])
def test_wait_for_answer_over_tls(tmp_path, monkeypatch, case):
    """One pulse, then a silent link: two minutes pass, for ever does not."""
    import socket
    import threading
    import time
    cert, key = tmp_path/"cert.pem", tmp_path/"key.pem"
    tls.generate_self_signed_cert(cert, key, hosts=["localhost"])
    ctx = tls.build_server_ssl_context(cert, key, speech=True)
    began = time.monotonic()
    # A hundred seconds of the sender's clock for each real one.
    monkeypatch.setattr(lan, "time", SimpleNamespace(
        monotonic=lambda: (time.monotonic() - began) * 100, sleep=time.sleep))
    monkeypatch.setattr(lan.offline, "is_offline", lambda: False)
    over, waiting = threading.Event(), threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))

    def host():
        with listener.accept()[0] as raw, ctx.wrap_socket(raw, server_side=True) as sock:
            with sock.makefile("rb") as sent:
                while sent.readline() != b"\r\n":
                    pass
                sock.sendall(b"HTTP/1.1 100 Continue\r\nX-WTS-Pulse: 1\r\n\r\n")
                sent.read(50)
                sock.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
                waiting.set()
                over.wait(1.2 if case == "answer" else 20)
                if case == "answer":
                    sock.sendall(http().response)

    thread = threading.Thread(target=host, daemon=True)
    with listener:
        thread.start()
        peer = lan.Peer("127.0.0.1", listener.getsockname()[1], ctx.lan_pin, "b" * 64)
        with (nullcontext() if case == "answer" else
              pytest.raises(lan.Refused if case == "cancel" else TimeoutError)):
            assert lan._request(peer, OPTIONS, io.BytesIO(bytes(50)), 50, "a"*64,
                                lambda: case == "cancel" and waiting.is_set(),
                                lambda p: None, ready=True) == {}
        took = time.monotonic() - began
        over.set()
        thread.join(5)
    assert took < dict(answer=10, silent=10, cancel=2)[case]


@pytest.mark.parametrize("action", ["cancel", "offline", "deadline", "silent", "success"])
def test_slices_check_stop_and_timeout(monkeypatch, action):
    import socket
    clock = [0.]
    monkeypatch.setattr(lan, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(lan.offline, "is_offline", lambda: action == "offline" and clock[0] >= .5)
    raw = socket.socket()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.sslsocket_class = lan._SpeechSocket
    with raw, ctx.wrap_socket(raw) as sock:
        def check():
            lan._online(lambda: action == "cancel" and clock[0] >= .5)
            if action == "deadline" and clock[0] >= 1:
                raise TimeoutError
        def read(*args):
            clock[0] += .5
            if clock[0] >= 45:
                pytest.fail("never stopped")
            if action == "success" and clock[0] >= 15:
                return 1
            raise TimeoutError
        sock.check = check
        sock.last_read, sock.silence = 0., 40.
        monkeypatch.setattr(ssl.SSLSocket, "recv_into", read)
        if action == "success":
            assert sock.recv_into(bytearray(4)) == 1 and sock.last_read == 15.
        else:
            with pytest.raises((TimeoutError, lan.Refused, lan.offline.OfflineModeError)):
                sock.recv_into(bytearray(4))
            assert clock[0] == dict(silent=40, deadline=1, offline=.5, cancel=.5)[action]

@pytest.mark.parametrize("start", [False, .1, .25])
def test_word_bounds_independent_of_line(start):
    data = result("می‌روم")
    data["segments"][0]["start"] = .2 if type(start) is float else 0
    data["segments"][0]["words"][0]["start"] = start
    row, = lan.validate(data, OPTIONS, 1)["segments"]
    assert row["text"] == "می‌روم"
    assert bool(row["words"]) == (start == .25)


def test_missing_word_list_is_local_to_line():
    data = result("سلام")
    first = data["segments"][0]
    first["end"] = .5
    first.pop("words")
    second = result("，再见")["segments"][0]
    second["start"] = second["words"][0]["start"] = .5
    data["segments"].append(second)
    assert lan.validate(data, OPTIONS, 1)["segments"] == [dict(first, words=[]), second]


@pytest.mark.parametrize("changed, decoded", [(True, False), (False, False), (True, True)])
def test_changed_source_after_preparation(monkeypatch, changed, decoded):
    from core import task

    monkeypatch.setattr(lan.offline, "require_online", lambda *args: None)
    monkeypatch.setattr(lan, "bundled_binary", lambda name: name)
    monkeypatch.setattr(task, "source_unchanged", lambda row: not changed)
    monkeypatch.setattr(lan, "send", lambda *a, **kw: pytest.fail("Sent invalid audio"))
    row = SimpleNamespace(audio_track=0, file_path="recording.wav")
    with patch.object(lan.subprocess, "Popen") as start:
        process = start.return_value.__enter__.return_value
        if decoded:
            def emit_pcm():
                start.call_args.kwargs["stdout"].write(bytes(32000))
                return 0

            process.poll.side_effect = emit_pcm
        else:
            process.poll.return_value = 1
        process.returncode = 0 if decoded else 1
        with pytest.raises(lan.Refused) as exc:
            lan.run(row, OPTIONS, lambda n: None)
    assert str(exc.value) == ("The selected file changed. Choose it again." if changed else
                              "Check the audio file. The limit is two hours.")
