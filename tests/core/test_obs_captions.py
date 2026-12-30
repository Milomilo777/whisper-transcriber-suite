"""OBS output is a one-take, local, best-effort subscriber."""
from types import SimpleNamespace
import json
import time
from unittest.mock import Mock

import pytest

from core import obs_captions as obs


@pytest.mark.parametrize("text", ["می‌روم", "قَلَم ٢", "日本語", "ภาษาไทย", "Việt Nam", "Hi 你好"])
def test_script(text):
    assert not obs.pages(text)
    assert obs.pages("Simple Latin text.") == ["Simple Latin text."]


@pytest.mark.parametrize("text, expected", [
    ("¿Qué tal? ¡Sí!", "Que tal? Si!"),
    ("«Ça va?»", '"Ca va?"'),
    ("„Grüße“ 20° £5", '"Grusse" 20 5'),
    ("L'e\u0301te\u0301 *ici* ☀️", "L’ete ici"),
    ("A_B|C~D", "A B C D"),
    ("Œuvre et cœur", "OEuvre et coeur"),
    ("Mix ½ cup", "Mix 1/2 cup"),
    ("Mix 1½ cups", "Mix 1 1/2 cups"),
    ("La 1ª edición", "La 1a edicion"),
    ("Area 30 m²", "Area 30 m2"),
    ("20º C", "20 C"),
])
def test_basic_symbols(text, expected):
    assert obs.pages(text) == [expected]
    assert obs.pages(text, overlay=True) == [text]


@pytest.mark.parametrize("text", ["£Я", "Hi! 文", "«می‌روم»", "¡عربي!", "°ไทย", "£Việt"])
def test_symbols_never_hide_unsupported_letters(text):
    assert not obs.pages(text)


def test_pages():
    text = "This is a caption. " * 16 + "x"*65
    parts = obs.pages(text)
    assert "".join("".join(parts).split()) == "".join(text.split())
    assert all(len(p.splitlines()) <= 2 and max(map(len, p.splitlines())) <= 24 for p in parts)
    assert obs.pages("Ça va? “Yes!”") == ['Ca va? "Yes!"']


def final(**changes):
    return SimpleNamespace(**dict(dict(kind="text", durable=True, text="Hello", generation="take",
                                       journal_line=1, start=2., end=6., language="en"), **changes))


def armed():
    out = obs.Sender()
    out.arm("take", 2.)
    out.state = "sending"
    return out


def test_authorization():
    out = armed()
    for change in [dict(kind="draft"), dict(durable=False), dict(journal_line=0),
                   dict(generation="old"), dict(start=1.99)]:
        out.offer(final(**change), 6.5)
    assert out.pending.empty()
    out.offer(final(), 6.5)
    out.offer(final(), 6.5)
    assert out.pending.qsize() == 1
    out.stop()
    out.offer(final(journal_line=2), 6.5)
    assert out.pending.qsize() <= 1


def test_schedule(monkeypatch):
    monkeypatch.setattr(obs.time, "monotonic", lambda: 100.)
    out = armed()
    out.delay = 14
    out.offer(final(text="Hello " * 16), 6.5)
    a, b = out.pending.get_nowait(), out.pending.get_nowait()
    assert a[0] == 109.5 and b[0] >= a[0] + 2
    out.offer(final(journal_line=2, start=7, end=19), 19.5)
    assert out.pending.get_nowait()[0] == 101.5


def test_bound():
    out = armed()
    for i in range(1, 5000):
        out.offer(final(journal_line=i), 6.)
    assert 0 < out.pending.qsize() <= 24
    assert out.missed
    out = armed()
    out.offer(final(text="x"*50000), 6.)
    out.offer(final(text=" " * 1024 + "a", journal_line=2), 6.)
    assert out.pending.empty() and out.missed


def test_overlay():
    from core.live_share import CaptionShare, _OVERLAY
    share = CaptionShare()
    share.overlay = True
    share.publish("first")
    share.publish("می‌روم", "fa")
    assert json.loads(share.read(0))["lines"] == [["می‌روم", "fa", "rtl"]]
    assert "transparent" in _OVERLAY and "textContent" in _OVERLAY and "innerHTML" not in _OVERLAY


def test_overlap_and_expiry():
    out = armed()
    out.offer(final(source="mic", journal_line=2), 6)
    out.offer(final(source="loopback", journal_line=1), 6)
    assert out.pending.qsize() == 2
    out.offer(final(journal_line=3), 17.)
    assert out.missed and out.pending.qsize() == 2
    out.offer(final(journal_line=4, text="日本"), 6)
    assert out.unsupported
    out.stop()
    out.offer(final(journal_line=5), 6)
    assert out.pending.qsize() == 2


def test_overlay_auth_and_clear(monkeypatch):
    from core import live_share as share
    s = share.CaptionShare()
    with pytest.raises(ValueError):
        s.start_overlay("bad")
    monkeypatch.setattr(share, "_addresses", lambda: pytest.fail("LAN lookup"))
    bind = Mock()
    monkeypatch.setattr(s, "start", bind)
    s.start_overlay("a"*32)
    bind.assert_called_once_with("127.0.0.1", overlay_key="a"*32)
    s.publish("hi")
    assert json.loads(s.read(0))["lines"]
    s._expires = 0
    assert not json.loads(s.read(0))["lines"]


@pytest.mark.parametrize("status", [dict(outputActive=False, outputReconnecting=False),
                                    dict(outputActive=True, outputReconnecting=True)])
def test_disconnect(status):
    c = obs._OBS(Mock())
    c.request = Mock(return_value=status)
    with pytest.raises(obs.StreamStopped):
        c.check()
    c.request.return_value = dict(outputActive=True, outputReconnecting=False)
    c.check()


def test_synthetic_request():
    c = obs._OBS(Mock())
    c._send = Mock()
    reply = dict(requestId="1", requestType="SendStreamCaption", requestStatus=dict(result=True))
    c._receive = Mock(return_value=reply)
    c.request("SendStreamCaption", captionText="CC 1 2 3")
    assert json.loads(c._send.call_args.args[0]) == {"op": 6, "d": {
        "requestType": "SendStreamCaption", "requestId": "1", "requestData": {"captionText": "CC 1 2 3"}}}
    with pytest.raises(ConnectionError):
        c.request("SendStreamCaption", captionText="CC 1 2 3")


def test_local_only_and_wrong_password(monkeypatch):
    from unittest.mock import MagicMock
    mock = MagicMock()
    sock = mock.return_value.__enter__.return_value
    monkeypatch.setattr(obs.socket, "socket", mock)
    for error, state in [(PermissionError, "password"), (ConnectionError, "lost")]:
        monkeypatch.setattr(obs._OBS, "identify", Mock(side_effect=error))
        out = obs.Sender()
        out.run("fixture")
        assert out.closed.is_set() and out.state == state
        sock.connect.assert_called_with(("127.0.0.1", 4455))
        assert not out.verified
    assert sock.connect.call_count == 2


def test_stop_during_stream_check():
    out = armed()
    out.offer(final(), 6)
    client = Mock()
    client.check.side_effect = out.stop
    out._deliver(client, None)
    client.request.assert_not_called()


def test_stale_delivery():
    out = armed()
    out.pending.put((time.monotonic()-12, "expired", "en", time.monotonic()-2))
    out.offer(final(), 6)
    client = Mock()
    client.request.side_effect = lambda *a, **kw: out.stop()
    out._deliver(client, None)
    assert out.missed
    client.request.assert_called_once_with("SendStreamCaption", captionText="Hello")


def test_stream_transition_and_refusal():
    client = obs._OBS(Mock())
    for raw, err in [(b"\x88\x02\x0f\xa9", PermissionError), (b"\x81\x7f", ConnectionError),
                     (b'\x81\x2b{"op":5,"d":{"eventType":"StreamStateChanged"}}', obs.StreamStopped)]:
        client._read = Mock(side_effect=[raw[:2], raw[2:]])
        with pytest.raises(err):
            client._receive(7)


def test_overlay_wrapping():
    for sample in ("قَ" * 80, "می‌روم " * 12, "中文" * 60, "ไทย" * 36):
        parts = obs.pages(sample, True)
        assert "".join("".join(parts).split()) == "".join(sample.split())
        assert all(not line.startswith(("َ", "\u200c")) for p in parts for line in p.splitlines())
        if sample.startswith("中"):
            assert max(len(line) for p in parts for line in p.splitlines()) <= 14


def test_no_auth_downgrade(monkeypatch):
    c = obs._OBS(Mock())
    monkeypatch.setattr(obs.secrets, "token_bytes", lambda n: b"the sample nonce")
    c._read = Mock(return_value=b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n\r\n")
    c._receive = Mock(return_value={})
    c._send = Mock()
    with pytest.raises(PermissionError):
        c.identify("fixture")
    c._send.assert_not_called()
    c.identify("")
    c._send.assert_called_once()


def test_overlay_disconnect():
    from core.live_share import CaptionShare
    s = CaptionShare()
    s.overlay = True
    s._base = 12
    cursor = json.loads(s.read(0))["next"]
    s.publish("old")
    s.last_read -= 3
    assert json.loads(s.read(cursor))["lines"] == []
    assert s.disconnected.is_set()


def test_long_cut_expires():
    out = armed()
    out.offer(final(text="a"*900), 6)
    assert out.missed and out.pending.qsize() <= 6


def test_input_clock():
    session = SimpleNamespace(elapsed=lambda: 2., _recorder=SimpleNamespace(input_seconds=lambda: 6.))
    assert obs.capture_time(session) == 6.
    session._recorder = None
    assert obs.capture_time(session) == 2.


def test_reload_clears_only_that_page():
    from core.live_share import CaptionShare
    share = CaptionShare()
    share.overlay = True
    share.publish("first")
    cursor = json.loads(share.read(0))["next"]
    share.publish("second")
    assert json.loads(share.read(cursor))["lines"]
    reload = json.loads(share.read(0))
    assert reload["reset"] and not reload["lines"]
    assert not share.disconnected.is_set()
    share.publish("third")
    assert json.loads(share.read(reload["next"]))["lines"][0][0] == "third"


def test_late_speech_expires():
    out = armed()
    out.offer(final(text="x"*240), 15.)
    assert out.pending.qsize() == 1 and out.missed
