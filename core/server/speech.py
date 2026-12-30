"""One private, bounded speech stream per running HTTP server."""
from __future__ import annotations

import base64
from collections import deque
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable

from .. import live, live_draft
from .._checkpoint import _strict_sync
from .._proc import new_session_kwargs, python_command

Reply = tuple[int, dict[str, Any]]
Decode = Callable[[bytes, bool], str]
WINDOW = 24 * 32000
LIMIT = 2 * 3600 * 32000
IDLE = 60
PAGE = 64
TERMINAL = ("done", "cancelled", "failed")


def error(status: int, message: str) -> Reply:
    return status, {"error": message}


class _Input(live.LiveSession):
    """The stream thread owns segmentation and decoding. No recorder or eviction."""

    def _submit(self, pcm: bytes) -> None:
        self.ready.append((self._elapsed_bytes, pcm))
        self._elapsed_bytes += len(pcm)

    def accept(self, block: bytes) -> list[tuple[int, bytes]]:
        self.ready: list[tuple[int, bytes]] = []
        if block:
            self._on_frames(block, 16000)
        else:
            tail = self._segmenter.flush(min_seconds=0.)
            if tail:
                self._submit(tail)
        return self.ready


class Stream:
    def __init__(self, folder: Path, keep: bool):
        self.folder = folder
        self.keep = keep
        self.secret = secrets.token_hex(32)
        self.state = "starting"
        self.reason = ""
        self.started = self.last = time.monotonic()
        self.lock = threading.Condition()
        self.writer = threading.Lock()
        self.pending: deque[bytes] = deque()
        self.receipts: list[bytes] = []
        self.accepted = self.processed = 0
        self.digest = hashlib.sha256()
        self.recording: os.stat_result | None = None
        self.writing = False
        self.draft: dict[str, Any] | None = None
        self.finals: list[dict[str, Any]] = []
        self.cancel = threading.Event()
        self.closing = False
        self.session = _Input(lambda _: "", str(folder))

    @property
    def sequence(self) -> int:
        return len(self.receipts)

    def feed(self, number: int, block: bytes) -> Reply:
        if not block or len(block) > 8000 or len(block) % 2:
            return error(400, "Expected up to 250 ms of PCM16")
        digest = hashlib.sha256(block).digest()
        with self.writer:
            with self.lock:
                if 0 <= number < self.sequence and self.receipts[number] == digest:
                    return 200, {"next": self.sequence}
                if time.monotonic() - self.started >= 7200:
                    self.stop(False)
                if number != self.sequence or self.closing or self.cancel.is_set():
                    return error(409, "Unexpected sequence or closed input")
                if self.accepted + len(block) > LIMIT or number >= 72000:
                    return error(413, "Finish this session")
                if self.state == "starting" or self.accepted + len(block) - self.processed > WINDOW:
                    return error(429, "Retry this frame")
                if self.state != "open":
                    return error(409, "Stream unavailable")
                self.writing = True
            if self.keep:
                try:
                    self._record(block)
                except OSError:
                    with self.lock:
                        self.reason = "Recording write failed"
                        self.writing = False
                        self.stop(False)
                    return error(507, self.reason)
            with self.lock:
                self.writing = False
                self.receipts.append(digest)
                self.digest.update(block)
                self.accepted += len(block)
                self.pending.append(block)
                self.last = time.monotonic()
                self.lock.notify()
                return 200, {"next": self.sequence}

    def _record(self, block: bytes) -> None:
        path = self.folder / "audio.pcm"
        previous = self.recording
        with path.open("r+b" if previous else "x+b") as out:
            identity = os.fstat(out.fileno())
            if previous and not live._same_version(previous, identity):
                raise OSError
            if out.seek(0, 2) != self.accepted or out.write(block) != len(block):
                raise OSError
            _strict_sync(out)
            out.seek(self.accepted)
            if out.read(len(block) + 1) != block:
                raise OSError
        self.recording = path.lstat()
        if not os.path.samestat(identity, self.recording):
            raise OSError

    def stop(self, cancel: bool) -> None:
        with self.lock:
            if self.state not in TERMINAL:
                if cancel:
                    self.cancel.set()
                self.closing = True
                self.state = "finishing"
                self.draft = None
                self.lock.notify()

    def read(self, cursor: int) -> Reply:
        with self.lock:
            if not 0 <= cursor <= len(self.finals):
                return 410, {"gap": True, "cursor": 0}
            page = self.finals[cursor:cursor + PAGE]
            end = cursor + len(page)
            more = end < len(self.finals)
            return 200, dict(state=self.state, error=self.reason, next=self.sequence,
                             id=self.folder.name, journal=Path(self.session.journal_path).name,
                             warning=self.session.incomplete_reason if self.state == "done" else "",
                             samples=self.accepted // 2, cursor=end, more=more, finals=page,
                             draft=None if more or self.cancel.is_set() else self.draft)

    def _decode(self, block: bytes, decode: Decode) -> None:
        s = self.session
        for start, pcm in s.accept(block):
            with self.lock:
                self.draft = None
            text = decode(pcm.ljust(12800, b"\0"), True).strip()
            if not text:
                continue
            text = " ".join(text.splitlines())
            s._publish_text(None, text, "", start / 32000, len(pcm))
            event = s.drain_events()[0]
            if not event.durable and not s.retry_journal():
                raise OSError
            if not s.journal_durable(event.journal_line):
                raise OSError
            with self.lock:
                self.finals.append(dict(text=text, turn=event.turn, revision=event.revision,
                                        start=event.start_sample, end=event.end_sample))
        if self.closing or self.cancel.is_set() or self.accepted - self.processed > 16000:
            return
        work = s.take_draft()
        if work:
            ticket, audio = work
            text = decode(audio, False)
            with self.lock:
                if text and not self.closing and not self.cancel.is_set():
                    self.draft = dict(text=text, turn=ticket.turn, revision=ticket.revision,
                                      start=ticket.start_sample, end=ticket.end_sample)

    def _verify(self) -> None:
        if self.keep and self.accepted:
            with (self.folder / "audio.pcm").open("rb") as fp:
                if hashlib.file_digest(fp, "sha256").digest() != self.digest.digest():
                    raise OSError
        if self.finals:
            expected = "".join(row["text"] + "\n" for row in self.finals).encode()
            with open(self.session.journal_path, "rb") as fp:
                if fp.read(len(expected) + 1) != expected:
                    raise OSError

    def run(self, decode: Decode) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=False)
            self.last = time.monotonic()
            with self.lock:
                if not self.closing:
                    self.state = "open"
            while not self.cancel.is_set():
                with self.lock:
                    now = time.monotonic()
                    if now - self.last >= IDLE or now - self.started >= 7200:
                        self.stop(False)
                    if not self.pending and (not self.closing or self.writing):
                        self.lock.wait(.25)
                        continue
                    block = self.pending.popleft() if self.pending else b""
                self._decode(block, decode)
                self.processed += len(block)
                if not block:
                    break
            with self.writer:
                self._verify()
            self.end()
        except InterruptedError:
            self.end("" if self.cancel.is_set() else "Speech worker interrupted")
        except Exception:
            self.end("Could not decode or verify speech")

    def end(self, reason: str = "") -> None:
        with self.writer, self.lock:
            self.closing = True
            self.pending.clear()
            self.draft = None
            self.last = time.monotonic()
            self.reason = self.reason or reason
            self.state = "failed" if self.reason else "cancelled" if self.cancel.is_set() else "done"

    def worker(self, model: str, language: str | None = None) -> None:
        command = ([sys.executable, "--live-draft"] if getattr(sys, "frozen", False)
                   else [*python_command(), "-m", "core.live_draft"])
        env = dict(os.environ, HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                   OMP_NUM_THREADS="3", OPENBLAS_NUM_THREADS="1")

        def active() -> bool:
            return not self.cancel.is_set()

        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, encoding="ascii",
                              env=env, cwd=Path(__file__).resolve().parents[2],
                              **new_session_kwargs()) as child:
            try:
                if live_draft._request(child, {"model": model, "parent": os.getpid()},
                                       active, 45) != "ready":
                    raise RuntimeError

                def decode(pcm: bytes, final: bool) -> str:
                    return live_draft._request(child, dict(pcm=base64.b64encode(pcm).decode(),
                                                          language=language, final=final), active, 90)
                self.run(decode)
            finally:
                if child.poll() is None:
                    child.kill()


def allowed_peer(address: str, shared: bool, tls: bool, starting: bool) -> bool:
    import ipaddress
    from ..offline import is_offline

    peer = ipaddress.ip_address(address)
    if peer.is_loopback:
        return True
    networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
    return (shared and tls and any(peer in ipaddress.ip_network(n) for n in networks)
            and not (starting and is_offline()))


def launch(stream: Stream) -> None:
    from ..config import load_config

    try:
        model = live_draft.installed_model(load_config(fetch_online=False))
        if not model:
            stream.end("Install faster-whisper Base or Tiny in Models")
            return
        stream.folder.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(stream.folder.parent).free < (LIMIT if stream.keep else 0) + 64 * 1024**2:
            stream.end("Not enough disk space")
            return
        stream.worker(model)
    except Exception:
        stream.end("" if stream.cancel.is_set() else "Speech worker unavailable")


class Receiver:
    """One decoder lease. Slow readers keep only a bounded final history."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.enabled = self.keep = False
        self.paused = False
        self.current: Stream | None = None
        self.history: deque[Stream] = deque(maxlen=4)
        self.slots = threading.BoundedSemaphore(2)
        self.thread: threading.Thread | None = None

    def shutdown(self) -> None:
        """A confirmed web shutdown cancels pending work, like ordinary jobs."""
        with self.lock:
            self.enabled = self.keep = False
            if self.current:
                self.current.stop(True)
            thread = self.thread
        if thread and thread.is_alive():
            thread.join(timeout=3)

    def configure(self, enabled: bool, keep: bool) -> None:
        with self.lock:
            self.enabled, self.keep = enabled, keep
            if not enabled and self.current:
                self.current.stop(False)

    def active(self) -> bool:
        return self.current is not None and self.current.state not in TERMINAL

    def start(self, record: bool) -> Reply:
        from ..config import user_data_dir

        folder = user_data_dir() / "speech" / secrets.token_hex(16)
        with self.lock:
            if not self.enabled or self.paused:
                return error(403, "Live audio is off")
            if self.active():
                return error(409, "Busy")
            if self.current:
                self.history.append(self.current)
            stream = Stream(folder, record and self.keep)
            self.current = stream
            try:
                self.thread = threading.Thread(target=launch, args=(stream,), daemon=True)
                self.thread.start()
            except RuntimeError:
                stream.end("Speech worker unavailable")
                return error(503, stream.reason)
            return 202, {"key": stream.secret, "keep": stream.keep, "id": folder.name}

    def request(self, action: str, key: str, number: int, block: bytes) -> Reply:
        if not key or not key.isascii():
            return error(403, "Session key required")
        with self.lock:
            streams = [self.current, *self.history]
            stream = next((s for s in streams if s and secrets.compare_digest(s.secret, key)), None)
        if not stream or (stream.state in TERMINAL and time.monotonic() - stream.last > 900):
            return 410, {"gap": True}
        if action == "read":
            return stream.read(number)
        if action == "audio":
            return stream.feed(number, block)
        with stream.writer:
            if action == "finish" and number != stream.sequence:
                return error(409, "Unexpected sequence")
            stream.stop(action == "cancel")
            return 200, {"state": stream.state}
