"""One private, bounded speech stream per running HTTP server."""
from __future__ import annotations

import base64
from collections import deque
from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterator, NamedTuple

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


class Choice(NamedTuple):
    name: str
    folder: str = ""
    device: str = "cpu"


def preferred(cfg: dict[str, Any], language: str | None) -> Choice | None:
    from .. import language_models as lm, live_model, model_download, model_manager
    from ..hardware_probe import query

    device = "cpu"
    if cfg.get("device") != "cpu":
        request = {key: cfg.get(key) for key in ("device", "compute_type")}
        if query("device", request=request).get("device") == "cuda":
            device = "cuda"
    slug = live_model.resolve_live_slug(cfg, language, device)
    engine = cfg.get("transcribe_backend", "faster_whisper")
    if slug is None and engine != lm.ENGINE_WHISPER:
        rows = {lm.ENGINE_TINY: lm.TINY_MODELS, lm.ENGINE_KIRINKI: lm.KIRINKI_MODELS}
        row = rows.get(engine, {}).get(language or "")
        return Choice(row.model) if row and lm.installed_here(row, cfg) else None

    from ..language_prior import WHISPER_LANGUAGE_CODES
    if language and language not in WHISPER_LANGUAGE_CODES:
        return None
    name = live_model.effective_live_slug(cfg, language, device)
    target = live_model.live_model_config(cfg, name)
    if not target or model_manager.english_only_mismatch(cfg, name, language):
        return None
    if not slug and cfg.get("model_path"):
        target["model_path"] = cfg["model_path"]
    folder = Path(target["model_path"])
    row = lm.running_row(name)
    if row and language and row.language != language:
        return None
    entry = model_download.load_manifest().get(target["model"]["hf_repo"])
    if (folder.is_absolute() and (folder / "tokenizer.json").is_file()
            and live_model.is_downloaded(target) and model_download.weights_match(folder, entry)):
        return Choice(name, str(folder), device)
    return None


def fits(choice: Choice) -> bool:
    from .. import hardware

    need = hardware.estimate_model_ram_mb(choice.name, choice.device) or 1024
    if (hardware.available_ram_mb() or 0) < 2048 + need:
        return False
    if choice.device == "cuda":
        size = (Path(choice.folder) / "model.bin").stat().st_size // 1048576
        return (hardware.cuda_free_memory_mb() or 0) >= size + 1024
    return True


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
        self.language: str | None = None
        self.model = ""
        self.waiting = False
        self.tiny: Choice | None = None
        self.busy: Callable[[], bool] = lambda: False
        self.vad: dict[str, Any] | None = None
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
                if self.waiting or self.state == "starting" or self.accepted + len(block) - self.processed > WINDOW:
                    # A sender retrying the next frame during backpressure is active.
                    self.last = time.monotonic()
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
            if self.state == "finishing":
                self.last = time.monotonic()  # No more frames come: a reader is the sign of life.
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
                self.finals.append(dict(text=text, model=self.model, turn=event.turn, revision=event.revision,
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

    def run(self, decode: Decode, check: Callable[[], None] = lambda: None) -> None:
        try:
            self.folder.mkdir(parents=True, exist_ok=False)
            self.last = time.monotonic()
            with self.lock:
                if not self.closing:
                    self.state = "open"
            while not self.cancel.is_set():
                check()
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

    def worker(self, choice: Choice | None, backup: Choice | None) -> None:
        # Retry the same uncommitted PCM before journal publication.
        with ExitStack() as selected, ExitStack() as fallback:
            primary: Decode | None = None
            small: Decode | None = None

            if choice:
                try:
                    if self.busy() or not fits(choice):
                        raise InterruptedError
                    primary = selected.enter_context(self._decoder(choice, True))
                except Exception:
                    if self.cancel.is_set() or not backup:
                        raise

            def load_backup(model: Choice, preview: bool = False) -> Decode:
                nonlocal backup
                if not fits(model):
                    if self.tiny is None or not fits(self.tiny):
                        raise MemoryError
                    backup = model = self.tiny
                return fallback.enter_context(self._decoder(model, False, preview))

            if not primary and backup:
                small = load_backup(backup)

            def release() -> None:
                nonlocal primary
                selected.close()
                primary = None

            def check() -> None:
                if primary and self.busy():
                    release()
                if not backup and not primary:
                    self.waiting = self.busy()

            def wait_ready(model: Choice, interrupted: bool) -> None:
                # A file job interrupted the only installed decoder. Keep the
                # accepted utterance and apply backpressure until it can resume.
                self.waiting = True
                while interrupted or self.busy() or not fits(model):
                    if self.cancel.wait(.25):
                        raise InterruptedError
                    now = time.monotonic()
                    if now - self.last >= IDLE or now - self.started >= 7200:
                        raise InterruptedError
                    interrupted = False

            def decode(pcm: bytes, final: bool) -> str:
                nonlocal primary, small
                if not final and (not backup or self.busy() or not live_draft.spare_capacity()):
                    return ""
                retried = interrupted = False
                while not self.cancel.is_set():
                    preferred = final and (primary is not None or not backup)
                    model = choice if preferred else backup
                    if not model:
                        break
                    if interrupted or (preferred and primary is None):
                        wait_ready(model, interrupted)
                    try:
                        if preferred:
                            if primary is None:
                                primary = selected.enter_context(self._decoder(model, True))
                            decoder = primary
                        else:
                            if small is None:
                                small = load_backup(model, preview=not final)
                            model = backup or model  # Base may have yielded to Tiny.
                            decoder = small
                        self.waiting = False
                        self.model = model.name
                        return decoder(pcm, final)
                    except Exception as exc:
                        if preferred:
                            release()
                        else:
                            fallback.close()
                            small = None
                        if not final:
                            return ""
                        if self.cancel.is_set():
                            raise InterruptedError from exc
                        if preferred and backup:
                            retried = isinstance(exc, TimeoutError)
                            continue
                        interrupted = isinstance(exc, InterruptedError)
                        if interrupted:
                            continue
                        if isinstance(exc, TimeoutError):
                            if retried:
                                # Preserve the gap in the final warning and drain later audio.
                                self.waiting = False
                                self.session._failed_chunks += 1
                                return ""
                        elif preferred or retried:
                            raise
                        retried = True
                if final:
                    raise InterruptedError
                return ""

            self.run(decode, check)

    @contextmanager
    def _decoder(self, choice: Choice, preferred_model: bool, preview: bool = False) -> Iterator[Decode]:
        if not choice.folder:
            from ..backends.kirinki_be import Kirinki
            from ..backends.tinyasr import TinyASR

            engine = Kirinki if choice.name.startswith("kirinki-") else TinyASR
            yield lambda pcm, _: engine(self.language or "").live_text(
                pcm, lambda: self.cancel.is_set() or self.busy())
            return

        command = ([sys.executable, "--live-draft"] if getattr(sys, "frozen", False)
                   else [*python_command(), "-m", "core.live_draft"])
        env = dict(os.environ, HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                   OMP_NUM_THREADS="3", OPENBLAS_NUM_THREADS="1")

        def active() -> bool:
            return not self.cancel.is_set() and (not preferred_model or not self.busy())

        if not active():
            raise InterruptedError
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, encoding="ascii",
                              env=env, cwd=Path(__file__).resolve().parents[2],
                              **new_session_kwargs()) as child:
            try:
                setup = dict(model=choice.folder, parent=os.getpid(), device=choice.device,
                             live_slug=choice.name if preferred_model else None, vad=self.vad)
                load_timeout = 2 if preview else 15 if preferred_model else 45
                if live_draft._request(child, setup, active, load_timeout) != "ready":
                    raise RuntimeError

                def decode(pcm: bytes, final: bool) -> str:
                    if not active():
                        raise InterruptedError
                    timeout = max(5., len(pcm) / 32000) if preferred_model else 90
                    if not final:
                        timeout = 2
                    return live_draft._request(child, dict(pcm=base64.b64encode(pcm).decode(),
                                                          language=self.language, final=final), active, timeout)
                yield decode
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
    from ..keep_awake import keep_awake
    from ..language_prior import WHISPER_LANGUAGE_CODES

    try:
        cfg = load_config(fetch_online=False)
        whisper = not stream.language or stream.language in WHISPER_LANGUAGE_CODES
        model = live_draft.installed_model(cfg) if whisper else None
        backup = None
        if model:
            base = live_draft.draft_config(cfg, "base")
            is_base = base and (model == base["model_path"] or (
                cfg.get("whisper_model") == "base" and model == cfg.get("model_path")))
            backup = Choice("base" if is_base else "tiny", model)
            if is_base and (tiny := live_draft.installed_model(cfg, tiny_only=True)):
                stream.tiny = Choice("tiny", tiny)
        choice = None
        try:
            if not stream.busy():
                choice = preferred(cfg, stream.language)
        except Exception:
            choice = None
        if not choice and not backup:
            stream.end("Install faster-whisper Base or Tiny in Models" if whisper else "TinyASR unavailable")
            return
        stream.folder.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(stream.folder.parent).free < (LIMIT if stream.keep else 0) + 64 * 1024**2:
            stream.end("Not enough disk space")
            return
        if cfg.get("vad_enabled", True):
            stream.vad = dict(min_silence_duration_ms=cfg.get("vad_min_silence_ms", 500),
                              threshold=cfg.get("vad_threshold", .5), speech_pad_ms=cfg.get("vad_speech_pad_ms", 400))
        with keep_awake():
            stream.worker(choice, backup)
    except Exception:
        stream.end("" if stream.cancel.is_set() else "Speech worker unavailable")


class Receiver:
    """One decoder lease. Slow readers keep only a bounded final history."""

    def __init__(self, manager: Any = None) -> None:
        self.manager = manager
        self.desktop_busy: Callable[[], bool] = lambda: False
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

    def open_for_more(self) -> bool:
        """May a connection wait for its next speech request?"""
        from ..offline import is_offline

        return self.enabled and not is_offline()

    def busy(self) -> bool:
        from . import _ENGINE_LOCK

        counts = self.manager.queue_counts() if self.manager else {}
        return bool(self.desktop_busy() or _ENGINE_LOCK.locked() or counts.get("queued") or counts.get("running"))

    def start(self, record: bool, language: str | None = None) -> Reply:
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
            stream.language = language
            stream.busy = self.busy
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
