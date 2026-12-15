"""Human-readable and already quoted LAN names should identify the same file."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from core.server import lanfetch


@pytest.mark.parametrize("name", ["caf\u00e9.wav", "caf%C3%A9.wav"])
def test_direct_media_name_uses_utf8_escapes_once(tmp_path, monkeypatch, name):
    sent = []
    response = Mock(status=200)
    response.getheader.side_effect = lambda key, default="": {
        "Content-Type": "audio/wav", "Content-Length": "4",
    }.get(key, default)
    response.read.side_effect = [b"RIFF", b""]
    conn = lanfetch._LanHTTPConnection
    monkeypatch.setattr(conn, "connect", lambda self: None)
    monkeypatch.setattr(conn, "send", lambda self, data: sent.append(data))
    monkeypatch.setattr(conn, "getresponse", lambda self: response)
    monkeypatch.setattr(lanfetch, "_wait_readable", lambda *_: None)
    monkeypatch.setattr(lanfetch.offline, "require_online", lambda *_: None)
    result = lanfetch.fetch("http://media.example/" + name, str(tmp_path))
    assert b"".join(sent).splitlines()[0] == b"GET /caf%C3%A9.wav HTTP/1.1"
    assert Path(result).read_bytes() == b"RIFF"
