"""One-take Live captions for an already-running local OBS stream."""
from __future__ import annotations

import base64
import hashlib
import json
import queue
import secrets
import socket
import textwrap
import threading
import time
import unicodedata
from typing import Any


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _hash(value: str) -> str:
    return _b64(hashlib.sha256(value.encode()).digest())


class StreamStopped(Exception):
    pass


class _OBS:
    """One outstanding request. No proxy, redirect, discovery or destination controls.

    Protocol: https://github.com/obsproject/obs-websocket/blob/master/docs/generated/protocol.md
    Only small, unfragmented JSON responses are needed here. Fail closed otherwise.
    """

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.sequence = 0
        self.deadline = time.monotonic() + 3

    def _read(self, size: int) -> bytes:
        buf = bytearray()
        while len(buf) < size:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(size - len(buf))
            if not chunk:
                raise ConnectionError
            buf.extend(chunk)
        return bytes(buf)

    def _send(self, payload: bytes, opcode: int = 1) -> None:
        mask = secrets.token_bytes(4)
        n = len(payload)
        length = bytes([128 + n]) if n < 126 else b"\xfe" + n.to_bytes(2, "big")
        self.sock.sendall(bytes([128 + opcode]) + length + mask +
                          bytes(c ^ mask[i % 4] for i, c in enumerate(payload)))

    def _receive(self, expected: int) -> dict[str, Any]:
        while True:
            frame, size = self._read(2)
            if size > 126:
                raise ConnectionError
            if size == 126:
                size = int.from_bytes(self._read(2), "big")
            data = self._read(size)
            if frame == 0x89:
                self._send(data, 10)
                continue
            if frame == 0x88 and int.from_bytes(data[:2], "big") == 4009:
                raise PermissionError
            if frame != 0x81:
                raise ConnectionError
            msg = json.loads(data)
            if msg["op"] == 5:
                if msg["d"]["eventType"] == "StreamStateChanged":
                    raise StreamStopped
                continue
            if msg["op"] != expected:
                raise ConnectionError
            return msg["d"]

    def identify(self, password: str) -> None:
        key = _b64(secrets.token_bytes(16))
        self.sock.sendall((
            "GET / HTTP/1.1\r\nHost: 127.0.0.1:4455\r\nConnection: Upgrade\r\n"
            f"Upgrade: websocket\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii"))
        header = bytearray()
        while not header.endswith(b"\r\n\r\n"):
            if len(header) >= 8192:
                raise ConnectionError
            header.extend(self._read(1))
        accept = _b64(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        if not header.startswith(b"HTTP/1.1 101 ") or not any(
            k.lower() == b"sec-websocket-accept" and v.strip() == accept.encode()
            for k, _, v in (line.partition(b":") for line in bytes(header).splitlines())
        ):
            raise ConnectionError
        hello = self._receive(0)
        identify: dict[str, Any] = {"rpcVersion": 1, "eventSubscriptions": 64}
        if password and "authentication" not in hello:
            raise PermissionError
        if "authentication" in hello:
            if not password:
                raise PermissionError
            auth = hello["authentication"]
            identify["authentication"] = _hash(_hash(password + auth["salt"]) + auth["challenge"])
        self._send(json.dumps({"op": 1, "d": identify}).encode())
        self._receive(2)

    def request(self, name: str, **data: Any) -> dict[str, Any]:
        self.deadline = time.monotonic() + 2
        self.sequence += 1
        rid = str(self.sequence)
        self._send(json.dumps({"op": 6, "d": {
            "requestType": name, "requestId": rid, "requestData": data,
        }}).encode())
        reply = self._receive(7)
        if reply["requestId"] != rid or reply["requestType"] != name or not reply["requestStatus"]["result"]:
            raise ConnectionError
        return reply.get("responseData", {})

    def check(self) -> None:
        status = self.request("GetStreamStatus")
        if not status["outputActive"] or status["outputReconnecting"]:
            raise StreamStopped

    def delay(self) -> float:
        def setting(key: str) -> str:
            value = self.request("GetProfileParameter", parameterCategory="Output", parameterName=key)
            return str(value.get("parameterValue") or value.get("defaultParameterValue"))
        if setting("DelayEnable").lower() == "true":
            return max(0, int(setting("DelaySec")))
        return 0


# OBS libcaption maps ’ to basic 0x27, but ASCII apostrophe needs an extended pair.
# https://github.com/obsproject/obs-studio/blob/master/deps/libcaption/src/eia608_from_utf8.c
_FOLD = str.maketrans({"“": '"', "”": '"', "„": '"', "«": '"', "»": '"', "'": "’", "‘": "’",
                       "¼": " 1/4", "½": " 1/2", "¾": " 3/4", "¹": "1", "²": "2", "³": "3",
                       "º": " ", "ª": "a",
                       "—": "-", "–": "-", "…": "...", "ß": "ss", "ẞ": "SS", "œ": "oe", "Œ": "OE",
                       "æ": "ae", "Æ": "AE", "ø": "o", "Ø": "O", "Ł": "L", "ł": "l"})


def capture_time(session: Any) -> float:
    """Include mic frames waiting for the recording writer, as Live marks do."""
    clock = getattr(getattr(session, "_recorder", None), "input_seconds", None)
    return max(session.elapsed(), clock() if clock else 0.)


def pages(text: str, overlay: bool = False) -> list[str]:
    text = " ".join(text.split())
    if not overlay:
        basic = []
        for c in unicodedata.normalize("NFC", text).translate(_FOLD):
            if ord(c) <= 255 or c in "ŠšŽž":
                c = unicodedata.normalize("NFD", c)[0]
            if c == "’" or (" " <= c <= "~" and c not in "*\\^_`{|}~"):
                basic.append(c)
            elif unicodedata.category(c)[0] in "PS" or c in "\ufe0e\ufe0f\u200d":
                basic.append(" ")
            else:
                return []
        text = " ".join("".join(basic).split())
    # Keep two rows and their controls within one GA94 packet (31 pairs).
    wide = overlay and any(unicodedata.east_asian_width(c) in "WF" for c in text)
    width = 14 if wide else 30 if overlay else 24
    lines = textwrap.wrap(text, width=width, break_on_hyphens=False)
    if overlay:
        for i in range(1, len(lines)):
            while lines[i] and (unicodedata.category(lines[i][0])[0] == "M"
                                or lines[i][0] in "\u200c\u200d" or lines[i-1].endswith("\u200d")):
                lines[i-1] += lines[i][0]
                lines[i] = lines[i][1:]
        lines = list(filter(None, lines))
    rows = 3 if wide else 2
    return ["\n".join(lines[i:i+rows]) for i in range(0, len(lines), rows)]


class Sender:
    """One worker per explicit start. Never carry a queue across a stream change."""

    def __init__(self) -> None:
        self.state = "connecting"
        self.closed = threading.Event()
        self.pending: queue.Queue[tuple[float, str, str, float]] = queue.Queue(24)
        self.delay = 0.
        self.missed = False
        self.unsupported = False
        self.verified = False
        self.url = ""
        self.overlay = False
        self._generation = ""
        self._since = 0.
        self._last: dict[str, int] = {}
        self._socket: socket.socket | None = None

    def arm(self, generation: str, since: float) -> None:
        self._generation, self._since = generation, since

    def offer(self, event: Any, elapsed: float) -> None:
        source = getattr(event, "source", "")
        if (self.closed.is_set() or self.state != "sending" or event.kind != "text"
                or not self._generation or event.generation != self._generation
                or event.start < self._since or event.journal_line <= self._last.get(source, 0)):
            return
        if not event.durable or len(event.text) > 1024:
            self.missed = True
            return
        self._last[source] = event.journal_line
        parts = pages(event.text, self.overlay)
        if not parts:
            self.unsupported = True
            return
        now = time.monotonic()
        start = now + event.start + self.delay - elapsed
        # OBS displays each page for two seconds. Browser sources have no OBS queue.
        remaining = event.end + self.delay - elapsed
        span = min(remaining, event.end - event.start)
        step = max(1.6 if self.overlay else 2.05, span / len(parts))
        expires = now + self.delay + event.end - elapsed + 10
        if len(parts) + self.pending.qsize() > self.pending.maxsize or elapsed - event.end > 10:
            self.missed = True
            return
        for i, page in enumerate(parts):
            due = max(now, start) + i * step
            if due > expires:
                self.missed = True
                break
            self.pending.put_nowait((due, page, event.language, expires))

    def stop(self) -> None:
        self.closed.set()
        if self._socket:
            try:
                self._socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def run(self, password: str, test: bool = False, overlay_key: str = "") -> None:
        try:
            if overlay_key:
                from .live_share import CaptionShare
                self.overlay = True
                share = CaptionShare()
                # An immediate restart can overlap the old server's shutdown.
                for attempt in range(8):
                    try:
                        share.start_overlay(overlay_key)
                        break
                    except OSError:
                        if attempt == 7 or self.closed.wait(.1):
                            raise
                try:
                    self.url = share.url
                    self.state = "waiting"
                    while not share.last_read:
                        if self.closed.wait(.05):
                            return
                    self._deliver(None, share)
                finally:
                    share.stop()
                return
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                self._socket = sock
                sock.settimeout(2)
                sock.connect(("127.0.0.1", 4455))
                client = _OBS(sock)
                client.identify(password)
                self.verified = True
                client.check()
                self.delay = client.delay()
                if test:
                    if not self.closed.is_set():
                        client.request("SendStreamCaption", captionText="CC 1 2 3")
                        self.state = "tested"
                else:
                    self._deliver(client, None)
        except PermissionError:
            self.state = "password"
        except StreamStopped:
            self.state = "reader_lost" if self.overlay else "stream"
        except Exception:
            self.state = "lost"
        finally:
            self.closed.set()

    def _deliver(self, client: _OBS | None, share: Any) -> None:
        def check() -> None:
            if client:
                client.check()
            elif share.disconnected.is_set() or time.monotonic() - share.last_read > 2:
                raise StreamStopped

        self.state = "sending"
        next_page = 0.
        while not self.closed.is_set():
            try:
                due, page, language, expires = self.pending.get(timeout=.5)
            except queue.Empty:
                check()
                continue
            while (wait := max(due, next_page) - time.monotonic()) > 0:
                if self.closed.wait(min(wait, .5)):
                    return
                check()
            check()
            if self.closed.is_set():
                return
            if time.monotonic() > expires:
                self.missed = True
                continue
            if client:
                client.request("SendStreamCaption", captionText=page)
            else:
                share.publish(page, language)
            next_page = time.monotonic() + (1.6 if self.overlay else 2.05)
