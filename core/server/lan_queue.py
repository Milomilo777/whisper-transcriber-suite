"""Private, synchronous queue requests on a dedicated HTTPS listener."""
from __future__ import annotations

import hashlib
import json
import re
import select
import ssl
import tempfile
import threading
import time
from contextlib import ExitStack
from typing import Any, BinaryIO, cast

from core.backends.lan_speech import CHECK, MAX_AUDIO, MAX_RESULT, SEND, model_problem, unique_fields
from core.server import lan_decoder


def _header(handler: Any, name: str) -> str:
    values = handler.headers.get_all(name, [])
    if len(values) != 1 or len(values[0]) > 512 or not re.fullmatch("[ -~]+", values[0]):
        raise ValueError
    return values[0]


def _process(h: Any, stack: ExitStack) -> dict[str, Any]:
    server = h._srv
    if (not server.token or not server.ssl_context or not isinstance(h.connection, ssl.SSLSocket)
            or server.speech_access is None
            or h.headers.defects or any(name in h.headers for name in (
                "Origin", "Transfer-Encoding", "Content-Encoding", "Expect", "Cookie"))):
        raise PermissionError
    access = server.speech_access
    key = _header(h, "X-WTS-Key")
    raw_size = _header(h, "X-WTS-Size")
    if not re.fullmatch("0|[1-9][0-9]{0,8}", raw_size):
        raise ValueError
    size = int(raw_size)
    upload = h.path == SEND
    if (getattr(h, "requestline", "").split()[1:2] != [h.path] or h.path not in (CHECK, SEND)
            or _header(h, "Content-Length") != str(size if upload else 0)):
        raise ValueError
    options = json.loads(_header(h, "X-WTS-Options"), object_pairs_hook=unique_fields)
    revision = _header(h, "X-WTS-Revision")
    if not upload and not size and revision == "-":
        return access.exchange(key, options)
    access.check(key)
    if not 44 < size <= min(server.max_upload_bytes, MAX_AUDIO):
        raise ValueError
    from core.keep_awake import keep_awake
    stack.enter_context(keep_awake())
    manager = server.manager
    from core.lan_pair import selected_model
    negotiated = "X-WTS-Ready" in h.headers
    if negotiated and _header(h, "X-WTS-Ready") != "1":
        raise ValueError
    if not upload:
        info = {}
        if negotiated:
            options["model"] = selected_model()
            info["model"] = options["model"]
            if model_problem(options):
                return dict(info, unsupported=True)
        if lan_decoder.prepare(manager, options, negotiated) is False:
            return dict(info, loading=True)
        access.check(key)
        return dict(info, revision=lan_decoder.capabilities(manager, options))
    stopped = stack.enter_context(manager.lan_job())
    access.check(key)
    with tempfile.TemporaryFile() as audio:
        if negotiated and selected_model() != options["model"]:
            raise RuntimeError  # Recheck before accepting any audio.
        if revision != lan_decoder.capabilities(manager, options):
            raise ValueError
        pulse = negotiated and "X-WTS-Pulse" in h.headers and _header(h, "X-WTS-Pulse") == "1"
        if negotiated:
            h.send_response_only(100)
            if pulse:
                h.send_header("X-WTS-Pulse", "1")
            h.end_headers()
        from core.server import httpd
        total = time.monotonic() + min(httpd._UPLOAD_MAX_TOTAL_S,
                                       max(httpd._UPLOAD_MIN_TOTAL_S, size / httpd._UPLOAD_SANITY_RATE_BPS))
        digest = hashlib.sha256()
        left = size
        while left:
            if stopped() or access.busy():
                raise RuntimeError
            h._reader.deadline = min(total, time.monotonic() + httpd._UPLOAD_STALL_S)
            block = h.rfile.read(min(httpd._UPLOAD_BLOCK, left))
            if time.monotonic() >= h._reader.deadline:
                raise TimeoutError
            if not block:
                raise ValueError
            audio.write(block)
            digest.update(block)
            left -= len(block)
        h._set_deadline(None)
        done = threading.Event()

        def heartbeat() -> None:
            while not done.wait(10):
                try:
                    h.wfile.write(b"HTTP/1.1 100 Continue\r\n\r\n")
                except OSError:
                    done.set()
                    return

        def cancelled() -> bool:
            # This protocol never pipelines or half-closes.
            return done.is_set() or stopped() or access.busy() or bool(select.select([h.connection], [], [], 0)[0])

        sender = threading.Thread(target=heartbeat, daemon=True) if pulse else None
        if sender:
            sender.start()
        try:
            result = lan_decoder.decode(manager, cast(BinaryIO, audio), options, revision, cancelled)
            if cancelled() or result["duration"] != (size - 44) / 32000:
                raise ValueError
        finally:
            done.set()
            if sender:
                sender.join()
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
        # The client waits this long through a pause in the network.
        handler.connection.settimeout(180)
        handler.send_response_only(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Connection", "close")
        handler.end_headers()
        handler.wfile.write(body)
    except OSError:
        pass
