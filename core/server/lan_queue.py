"""Private, synchronous queue requests on the existing Web/LAN listener."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import select
import ssl
import tempfile
from contextlib import ExitStack
from typing import Any, BinaryIO, cast
from urllib.parse import urlsplit

from core.backends.lan_speech import CHECK, MAX_AUDIO, MAX_RESULT, SEND, parse_code, unique_fields
from core.server import lan_decoder


def pairing_code(server: Any, network_url: str) -> str:
    """Explicitly enable queue access until Web/LAN stops. Never export the web password."""
    url = urlsplit(network_url)
    if not server or not server.token or not server.ssl_context or url.scheme != "https":
        raise ValueError
    key = server.lan_key or secrets.token_hex(32)
    code = f"wts1:{url.hostname}:{server.server_port}:{server.lan_pin}:{key}"
    parse_code(code)
    server.lan_key = key
    return code


def _header(handler: Any, name: str) -> str:
    values = handler.headers.get_all(name, [])
    if len(values) != 1 or len(values[0]) > 512 or not re.fullmatch("[ -~]+", values[0]):
        raise ValueError
    return values[0]


def _process(h: Any, stack: ExitStack) -> dict[str, Any]:
    server = h._srv
    if (not server.token or not server.ssl_context or not isinstance(h.connection, ssl.SSLSocket)
            or not server.lan_key or not hmac.compare_digest(_header(h, "X-WTS-Key"), server.lan_key)
            or h.headers.defects or any(name in h.headers for name in (
                "Origin", "Transfer-Encoding", "Content-Encoding", "Expect", "Cookie"))):
        raise PermissionError
    raw_size = _header(h, "X-WTS-Size")
    if not re.fullmatch("[1-9][0-9]{0,8}", raw_size):
        raise ValueError
    size = int(raw_size)
    upload = h.path == SEND
    if (getattr(h, "requestline", "").split()[1:2] != [h.path] or h.path not in (CHECK, SEND)
            or not 44 < size <= min(server.max_upload_bytes, MAX_AUDIO)
            or _header(h, "Content-Length") != str(size if upload else 0)):
        raise ValueError
    options = json.loads(_header(h, "X-WTS-Options"), object_pairs_hook=unique_fields)
    revision = _header(h, "X-WTS-Revision")
    manager = server.manager
    if not upload:
        return {"revision": lan_decoder.capabilities(manager, options)}
    stopped = stack.enter_context(manager.lan_job())
    with tempfile.TemporaryFile() as audio:
        if revision != lan_decoder.capabilities(manager, options):
            raise ValueError
        h._set_deadline(900)
        digest = hashlib.sha256()
        left = size
        while left:
            if stopped():
                raise RuntimeError
            block = h.rfile.read(min(131072, left))
            if not block:
                raise ValueError
            audio.write(block)
            digest.update(block)
            left -= len(block)

        def cancelled() -> bool:
            # This protocol never pipelines or half-closes.
            return stopped() or bool(select.select([h.connection], [], [], 0)[0])

        result = lan_decoder.decode(manager, cast(BinaryIO, audio), options, revision, cancelled)
        if cancelled() or result["duration"] != (size - 44) / 32000:
            raise ValueError
        return dict(result, revision=revision, sha256=digest.hexdigest())


def handle(handler: Any) -> None:
    with ExitStack() as stack:
        _respond(handler, stack)


def _respond(handler: Any, stack: ExitStack) -> None:
    handler.close_connection = True
    status, body = 200, b"{}"
    try:
        result = _process(handler, stack)
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        if len(encoded) > MAX_RESULT:
            raise ValueError
        if handler.path == SEND and handler._srv.manager.lan_stopped():
            raise RuntimeError
        body = encoded
    except PermissionError:
        status = 403
    except RuntimeError:
        status = 409
    except Exception:
        status = 422
    try:
        handler.send_response_only(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(body)
    except OSError:
        pass
