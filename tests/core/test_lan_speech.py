"""The queue only trusts an explicitly paired, pinned private endpoint."""
from contextlib import ExitStack
from email.message import Message
import hashlib
import io
import ssl
from types import SimpleNamespace
from unittest.mock import patch

import pytest

with ExitStack() as guards:
    for target in ("socket.socket.connect", "socket.create_connection", "urllib.request.urlopen",
                   "subprocess.Popen", "secrets.token_urlsafe", "secrets.token_hex"):
        guards.enter_context(patch(target, side_effect=AssertionError("unexpected external access")))
    from core.backends import lan_speech as lan
    from core.server import lan_queue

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
    with pytest.raises(ValueError):
        lan.validate(data, OPTIONS, 1)


class Socket:
    def __init__(self, response=b""):
        self.response = response
        self.writes = []

    def makefile(self, *args):
        return io.BytesIO(self.response)

    def getpeercert(self, binary_form):
        return b"cert"

    def sendall(self, block):
        self.writes.append(block)

    def __enter__(self):
        return self

    def __exit__(self, *args):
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
    assert len(sock.writes) == at // 10 + 1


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


def test_cold_preflight(monkeypatch):
    sock = http()
    delays = []
    sock.settimeout = delays.append
    peer = lan.parse_code(connection(monkeypatch, sock))
    lan._request(peer, OPTIONS, io.BytesIO(), 50, "", lambda: False, lambda n: None)
    assert delays == [6, 15]
    delays.clear()
    lan._request(peer, {"action": "preview"}, io.BytesIO(), 0, "", lambda: False, lambda n: None)
    assert delays == [6]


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
