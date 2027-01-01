"""Single-send private desktop speech transport. No URL opener or system proxy."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from dataclasses import dataclass, replace
from typing import Any, BinaryIO, Callable, cast

from core import distribution, offline
from core.paths import bundled_binary
from core.language_prior import WHISPER_LANGUAGE_CODES

MAX_AUDIO = 7200 * 32000 + 44
MAX_RESULT = 16 << 20
CHECK = "/api/speech/v1/check"
SEND = "/api/speech/v1/audio"


@dataclass(frozen=True, repr=False)
class Peer:
    host: str
    port: int
    pin: str
    key: str


def parse_code(code: str) -> Peer:
    match = re.fullmatch(r"wts1:([0-9.]{7,15}):([1-9][0-9]{0,4}):([a-f0-9]{64}):([a-f0-9]{64})", code)
    if not match:
        raise ValueError
    host, port, pin, key = match.groups()
    if int(port) > 65535 or not any(ipaddress.IPv4Address(host) in ipaddress.IPv4Network(net)
                                    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError
    return Peer(host, int(port), pin, key)


class Refused(RuntimeError):
    """Only locally defined messages may reach the queue."""


class _Busy(Refused):
    pass


class _WrongPeer(Refused):
    pass


class _BeforeAudio(Exception):
    """The server declined the upload headers before accepting a body."""


def model_problem(options: dict[str, Any]) -> str:
    from app.i18n import _
    from core.model_manager import MODEL_REGISTRY
    english = MODEL_REGISTRY[options["model"]].get("english_only")
    if english and options["language"] != "en":
        return _("This model needs English selected. Choose English or run locally.")
    if options["translate"] and (english or "turbo" in options["model"]):
        return _("This model cannot translate. Choose another model or run locally.")
    return ""


def _require(ok: Any) -> None:
    if not ok:
        raise ValueError


def _number(value: Any, limit: float) -> bool:
    return type(value) in (int, float) and 0 <= value <= limit


def _text(value: Any) -> str:
    from core.writers.base import normalize_text
    _require(type(value) is str and len(value) <= 16384)
    # Keep boundary spaces. Whisper joins neighbouring pieces verbatim.
    return normalize_text("|" + value + "|")[1:-1]


def _mapping(value: Any) -> dict[str, Any]:
    _require(type(value) is dict)
    return value


def validate(data: dict[str, Any], options: dict[str, Any], seconds: float) -> dict[str, Any]:
    _require(set(data) == {"model", "language", "duration", "segments"})
    _require(data["model"] == options["model"] and _number(data["duration"], 7200)
             and data["duration"] == seconds and data["language"] in WHISPER_LANGUAGE_CODES
             and (not options["language"] or data["language"] == options["language"]))
    rows = data["segments"]
    _require(type(rows) is list and len(rows) <= 30000)
    count = 0
    clean: list[dict[str, Any]] = []
    for entry in rows:
        row = _mapping(entry).copy()
        fields = {"text", "start", "end"}
        if options["words"]:
            fields.add("words")
            row.setdefault("words", None)
        _require(set(row) == fields)
        _require(_number(row["start"], seconds) and _number(row["end"], seconds)
                 and row["start"] <= row["end"])
        row["text"] = _text(row["text"])
        if options["words"]:
            if isinstance(row["words"], list):
                count += len(row["words"])
                _require(count <= 150000)
            row["words"] = _alignment(row)
        clean.append(row)

    # A punctuation-only cue can borrow the following line's entire clock.
    # Join displaced marks in transcript order without inventing times.
    def mark(line: dict[str, Any]) -> bool:
        return all(c.isspace() or unicodedata.category(c).startswith("P") for c in line["text"])

    for i in range(len(clean) - 1, 0, -1):
        prev, cur = clean[i-1:i+1]
        if prev["end"] <= cur["start"] + 1e-9:
            continue
        if not mark(prev) and not mark(cur):
            if prev["start"] < cur["start"]:
                continue
            _require(prev != cur)
        # A reversed cue has no room of its own. Keep the earlier start.
        kept = cur if mark(prev) else prev
        if not mark(prev) and prev["start"] >= cur["start"]:
            kept["start"] = cur["start"]
            kept["end"] = max(prev["end"], cur["end"])
        _require(len(prev["text"]) + len(cur["text"]) <= 16384)
        kept["text"] = prev["text"] + cur["text"]
        if options["words"]:
            kept["words"] = []
        clean[i-1:i+1] = [kept]
    # A displaced mark can expose an overlap with the line to its right.
    for prev, cur in zip(clean, clean[1:]):
        if prev["end"] > cur["start"] + 1e-9:
            prev["end"] = cur["start"]
            if prev.get("words") and prev["words"][-1]["end"] > prev["end"]:
                prev["words"] = []
    return dict(data, segments=clean)


def _alignment(row: dict[str, Any]) -> list[dict[str, Any]]:
    """An unusable alignment cannot invalidate a finished line or its neighbours."""
    words = row["words"]
    if not isinstance(words, list):
        return []
    previous = row["start"]
    result = []
    for word in words:
        if (not isinstance(word, dict) or set(word) != {"word", "probability", "start", "end"}
                or not isinstance(word["word"], str) or len(word["word"]) > 16384
                or not _number(word["probability"], 1)
                or not _number(word["start"], row["end"] + 1e-9)
                or not _number(word["end"], row["end"] + 1e-9)
                or not previous - 1e-9 <= word["start"] <= word["end"]):
            return []
        previous = word["end"]
        result.append(dict(word, word=_text(word["word"])))
    if "".join(row["text"].split()) != "".join("".join(w["word"] for w in result).split()):
        return []
    return result


def _keep_reply(data: dict[str, Any], kept: Callable[[str], None] | None) -> None:
    """Keep verified text even when no usable cue sheet can be built."""
    from core.transcriber import _keep_output_recovery
    from core.writers.base import replace_lone_surrogates

    rows = data.get("segments")
    if not rows:
        raise ValueError
    segments = []
    for row in rows if isinstance(rows, list) else [rows]:
        cue = row if isinstance(row, dict) else {}
        text = cue.get("text", row)
        if not isinstance(text, str):
            text = json.dumps(row, ensure_ascii=False)
        start = cue.get("start", 0)
        start = start if _number(start, 7200) else 0
        end = cue.get("end", start)
        end = max(start, end) if _number(end, 7200) else start
        segments.append(dict(start=start, end=end, text=replace_lone_surrogates(text).replace("\0", "\ufffd")))
    language = data.get("language")
    if not isinstance(language, str) or language not in WHISPER_LANGUAGE_CODES:
        language = ""
    path = _keep_output_recovery("", segments, language, None, "Speech server result could not be used.")
    if kept:
        kept(path)


def unique_fields(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    _require(len(result) == len(items))
    return result


def _reply(sock: ssl.SSLSocket, limit: int) -> dict[str, Any]:
    from app.i18n import _
    with http.client.HTTPResponse(sock) as response:
        while True:
            try:
                response.begin()
                break
            except http.client.HTTPException as error:
                # Python 3.12.16 gives up after 100 interim replies. With a pulse
                # every 10 s that is a decode of 17 minutes, so go on reading.
                # Any other bad framing is a subclass. check() still stops us.
                if type(error) is not http.client.HTTPException:
                    raise
        if response.status == 409:
            raise _Busy(_("Speech server busy. Try later."))
        if response.status == 422:
            raise Refused(_("Check the model on the faster computer and try again."))
        if response.status == 403:
            raise Refused(_("Pair again with a new code from Phone access."))
        _require(response.status == 200 and not response.headers.defects
                 and response.headers.get_all("Transfer-Encoding") is None
                 and response.headers.get_all("Content-Encoding") is None
                 and response.headers.get_all("Content-Type") == ["application/json"])
        lengths = response.headers.get_all("Content-Length", [])
        _require(len(lengths) == 1 and re.fullmatch("[0-9]{1,8}", lengths[0]) and int(lengths[0]) <= limit)
        raw = response.read(int(lengths[0]))
        _require(len(raw) == int(lengths[0]))
        result = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
        _require(type(result) is dict)
        return result


def _check_pin(sock: ssl.SSLSocket, peer: Peer) -> None:
    from app.i18n import _
    cert = sock.getpeercert(binary_form=True)
    if not cert or hashlib.sha256(cert).hexdigest() != peer.pin:
        raise _WrongPeer(_("The certificate changed. Pair again on both computers."))


class _SpeechSocket(ssl.SSLSocket):
    """Retry below the buffered reader so a slice never loses partial headers."""
    check: Callable[[], None]
    silence: float
    last_read: float

    def recv_into(self, buffer: Any, nbytes: int | None = None, flags: int = 0) -> int:
        while True:
            self.check()
            if time.monotonic() - self.last_read >= self.silence:
                raise TimeoutError
            try:
                n = super().recv_into(buffer, nbytes, flags)
            except TimeoutError:
                continue
            self.last_read = time.monotonic()
            return n


def _keepalive(sock: socket.socket) -> None:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    if sys.platform == "win32":
        sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 10000, 20000))  # 10 s + 10 probes: 210 s, over sock.silence
    else:
        for name, value in (("TCP_KEEPIDLE", 10), ("TCP_KEEPALIVE", 10),
                            ("TCP_KEEPINTVL", 20), ("TCP_KEEPCNT", 10)):
            if hasattr(socket, name):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, name), value)


def _request(peer: Peer, options: dict[str, Any], stream: BinaryIO, size: int,
             revision: str, cancelled: Callable[[], bool], progress: Callable[[int], None],
             *, ready: bool = False) -> dict[str, Any]:
    upload = bool(revision)
    route = SEND if upload else CHECK
    deadline = time.monotonic() + (12 * 3600 if upload else 15)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.sslsocket_class = _SpeechSocket
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # Exact DER pin below, before even the first header.
    offline.require_online("Speech server")
    _require(not cancelled())
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        raw.settimeout(6)
        if upload:
            _keepalive(raw)

        def check() -> None:
            _online(cancelled)
            if time.monotonic() >= deadline:
                raise TimeoutError

        with cast(_SpeechSocket, ctx.wrap_socket(raw)) as sock:
            sock.check = check
            sock.connect((peer.host, peer.port))
            _check_pin(sock, peer)
            settings = json.dumps(options, ensure_ascii=True, separators=(",", ":"))
            offline.require_online("Speech server")
            _require(not cancelled())
            negotiate = "X-WTS-Ready: 1\r\n" if size and (not upload or ready) else ""
            pulse = False
            if ready:
                negotiate += "X-WTS-Pulse: 1\r\n"
            sock.sendall((f"POST {route} HTTP/1.1\r\nHost: {peer.host}:{peer.port}\r\n"
                          f"{negotiate}X-WTS-Key: {peer.key}\r\nX-WTS-Options: {settings}\r\n"
                          f"X-WTS-Size: {size}\r\nX-WTS-Revision: {revision or '-'}\r\n"
                          f"Content-Length: {size if upload else 0}\r\nConnection: close\r\n\r\n").encode("ascii"))
            if ready:
                sock.silence = 6
                sock.last_read = time.monotonic()
                sock.settimeout(.5)
                # Only a refusal *here* is retryable. Never retry an
                # ambiguous write, a lost reply or a final busy status.
                with sock.makefile("rb", buffering=0) as interim:
                    status = interim.readline(64)
                    if status.startswith(b"HTTP/1.1 409 "):
                        raise _BeforeAudio
                    _require(status == b"HTTP/1.1 100 Continue\r\n")
                    line = interim.readline(64)
                    pulse = line == b"X-WTS-Pulse: 1\r\n"
                    _require((interim.readline(3) if pulse else line) == b"\r\n")
            if upload:
                from core.server.httpd import _UPLOAD_BLOCK, _UPLOAD_STALL_S
                sock.settimeout(.5)
                sent = last = 0
                while sent < size:
                    block = stream.read(min(_UPLOAD_BLOCK, size - sent))
                    _require(block and not cancelled())
                    # sendall cannot tell us which prefix a timed-out write sent.
                    until = time.monotonic() + _UPLOAD_STALL_S
                    pending = memoryview(block)
                    while pending:
                        check()
                        if time.monotonic() >= until:
                            raise TimeoutError
                        try:
                            n = sock.send(pending)
                        except TimeoutError:
                            continue
                        _require(n > 0)
                        pending = pending[n:]
                    sent += len(block)
                    percent = sent * 100 // size
                    if percent > last:
                        progress(percent)
                        last = percent
            # A weak Wi-Fi link can hold a finished answer for a minute or two.
            sock.silence = (180 if pulse else 12 * 3600) if upload else (15 if size else 6)
            sock.last_read = time.monotonic()
            sock.settimeout(.5)
            result = _reply(sock, MAX_RESULT if upload else 1024)
            if not upload:
                check()
            return result


def _online(cancelled: Callable[[], bool]) -> None:
    from app.i18n import _
    if cancelled():
        raise Refused(_("Cancelled"))
    offline.require_online("Speech server")


def _resolve(name: str, cancelled: Callable[[], bool]) -> list[str]:
    from core.lan_pair import private
    # Some system resolvers block through several DNS timeouts. No thread
    # performing a lookup ever owns the audio stream or connects to a peer.
    done = threading.Event()
    hosts: list[str] = []

    def lookup() -> None:
        try:
            _online(cancelled)
            for _, _, _, _, addr in socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_STREAM):
                host = str(addr[0])
                if private(host) and host not in hosts:
                    hosts.append(host)
        except (OSError, UnicodeError, Refused, offline.OfflineModeError):
            pass
        finally:
            done.set()

    threading.Thread(target=lookup, daemon=True).start()
    for _ in range(100):
        _online(cancelled)
        if done.wait(.1):
            _online(cancelled)
            return hosts
    return []


def _check(peer: Peer, name: str, options: dict[str, Any], stream: BinaryIO, size: int,
           cancelled: Callable[[], bool], progress: Callable[[int], None]) -> tuple[Peer, dict[str, Any]]:
    from app.i18n import _
    from core.lan_pair import _name
    tried = {peer.host}
    wrong = False
    try:
        return peer, _request(peer, options, stream, size, "", cancelled, progress)
    except (OSError, http.client.RemoteDisconnected, _WrongPeer) as error:
        if not name:
            raise
        wrong = isinstance(error, _WrongPeer)
    plain = re.sub(r"(?i)\.local$", "", _name(name))
    for label in (plain, plain + ".local"):
        _online(cancelled)
        for host in _resolve(label, cancelled):
            if host in tried:
                continue
            tried.add(host)
            candidate = replace(peer, host=host)
            _online(cancelled)
            try:
                return candidate, _request(candidate, options, stream, size, "", cancelled, progress)
            except (OSError, http.client.RemoteDisconnected, _WrongPeer) as error:
                wrong = wrong or isinstance(error, _WrongPeer)
                continue
    if not wrong:  # Nobody answered: switched off, asleep or another network.
        raise Refused(_("Check the connection or pair again with a new code."))
    raise Refused(_("Pair again with a new code from Phone access."))


def send(code: str, options: dict[str, Any], stream: BinaryIO, size: int,
         cancelled: Callable[[], bool], progress: Callable[[int], None], *,
         name: str = "", notify: Callable[[str, str], None] | None = None,
         kept: Callable[[str], None] | None = None) -> dict[str, Any]:
    from app.i18n import _
    from core.lan_pair import _model
    try:
        _require(not distribution.is_store_build())
        peer = parse_code(code)
        _require(44 < size <= MAX_AUDIO)
        options = options.copy()
        deadline, delay = time.monotonic() + 12 * 3600, 1.
        revision = ""
        loading_until = None
        if name:
            progress(-1)
        while True:
            _online(cancelled)
            if time.monotonic() >= deadline:
                raise Refused(_("Speech server busy. Try later."))
            try:
                peer, check = _check(peer, name, options, stream, size, cancelled, progress)
            except _Busy:
                check = None
            if check is not None:
                ready = "model" in check
                if ready:
                    options["model"] = _model(check.pop("model"))
                problem = model_problem(options)
                loading = ready and set(check) == {"loading"} and check["loading"] is True
                if ready and set(check) == {"unsupported"} and check["unsupported"] is True:
                    _require(problem)
                elif not loading:
                    revision = check["revision"]
                    _require(set(check) == {"revision"} and re.fullmatch("[a-f0-9]{64}", revision))
                _online(cancelled)
                if notify:
                    notify(peer.host, options["model"])
                if problem:
                    raise Refused(problem)
                if loading:
                    if loading_until is None:
                        loading_until = time.monotonic() + 600
                    if time.monotonic() >= loading_until:
                        raise Refused(_("Check the model on the faster computer and try again."))
                else:
                    _online(cancelled)
                    try:
                        args = (peer, options, stream, size, revision, cancelled, progress)
                        reply = _request(*args, ready=True) if ready else _request(*args)
                        break
                    except _BeforeAudio:
                        pass
            end = time.monotonic() + delay
            while (left := end - time.monotonic()) > 0:
                _online(cancelled)
                time.sleep(min(.2, left))
            delay = min(15., delay * 2)
        stream.seek(0)
        _require(reply.pop("revision") == revision and
                 reply.pop("sha256") == hashlib.file_digest(cast(Any, stream), "sha256").hexdigest())
        try:
            _online(cancelled)
            _require(time.monotonic() < deadline)
            return validate(reply, options, (size - 44) / 32000)
        except Exception:
            _keep_reply(reply, kept)
            raise Refused(_("The speech server result could not be used. A recovery copy was saved.")) from None
    except (offline.OfflineModeError, Refused):
        raise
    except Exception:
        _online(cancelled)
        raise Refused(_("Check the connection or pair again with a new code.")) from None


def run(task: Any, options: dict[str, Any], progress: Callable[[int], None]) -> dict[str, Any]:
    """Produce metadata-free PCM on disk. The temporary handle dies with the worker."""
    from app.i18n import _
    from core.task import source_unchanged
    offline.require_online("Speech server")
    with tempfile.TemporaryFile() as audio:
        audio.write(bytes(44))
        audio.flush()
        track = task.audio_track or 0
        cmd = [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-xerror",
               "-protocol_whitelist", "file", "-i", os.path.abspath(task.file_path),
               "-map", f"0:a:{track}", "-t", "7201", "-af", "aresample=16000:async=1:first_pts=0",
               "-ac", "1", "-f", "s16le", "pipe:1"]
        with subprocess.Popen(cmd, stdout=audio, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
            try:
                while process.poll() is None:
                    if task.cancelled:
                        raise Refused(_("Cancelled"))
                    time.sleep(.1)
            finally:
                if process.poll() is None:
                    process.kill()
            size = audio.seek(0, os.SEEK_END)
            if not source_unchanged(task):
                raise Refused(_("The selected file changed. Choose it again."))
            if not 44 < size <= MAX_AUDIO or process.returncode:
                raise Refused(_("Check the audio file. The limit is two hours."))
        audio.seek(0)
        audio.write(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", size-8, b"WAVE", b"fmt ", 16,
                                1, 1, 16000, 32000, 2, 16, b"data", size-44))
        audio.seek(0)
        def update(host: str, model: str) -> None:
            if (host, model) != (task.lan_address, task.lan_model):
                task.lan_address, task.lan_model = host, model
                progress(-1)

        task.lan_address = parse_code(task.lan_code).host
        return send(task.lan_code, options, cast(BinaryIO, audio), size, lambda: task.cancelled, progress,
                    name=task.lan_host, notify=update, kept=getattr(task, "kept_text_cb", None))


def refusal(task: Any, config: dict[str, Any]) -> str:
    """Only a complete, explicitly selected file and the server's decoder options."""
    from app.i18n import _
    from core.config import DEFAULT_CONFIG

    if offline.is_offline() or offline.flag_from(config):
        return _("Offline mode is on")
    from core.model_manager import MODEL_REGISTRY
    from core.language_prior import normalize_whisper_language

    model = MODEL_REGISTRY.get(getattr(task, "lan_model", ""), {})
    if not task.lan_host and model.get("english_only") and normalize_whisper_language(task.language) != "en":
        return _("This model needs English selected. Choose English or run locally.")
    if config.get("diarization_enabled"):
        return _("Turn off speaker identification or run on this computer.")
    if (not task.source_identity or task.resume or task.repair_name or task.sample_model
            or task.languages or task.separate_channels or task.retry_model or task.live_marks
            or task.clip_start is not None or task.clip_end is not None):
        return _("Choose a whole file and one language.")
    if (config.get("alignment") not in (None, "", "none")
            or any(key in config and config[key] != DEFAULT_CONFIG.get(key) for key in (
                "demucs_enabled", "denoise_enabled", "initial_prompt", "hotwords",
                "vad_enabled", "vad_min_silence_ms", "vad_threshold", "vad_speech_pad_ms", "vad_window_s",
                "loop_guard_repeats", "batch_size"))):
        return _("Use the default speech settings or retry locally.")
    return ""


def safe_reason(reason: str) -> str:
    """Share only closed, local messages between a failed row and its log."""
    from app.i18n import _
    if reason == offline.message("Speech server"):
        return _("Offline mode is on")
    if reason in (
        _("The speech server result could not be used. A recovery copy was saved."),
        _("Check the private code."), _("Offline mode is on"), _("Speech server busy. Try later."),
        _("This model needs English selected. Choose English or run locally."),
        _("This model cannot translate. Choose another model or run locally."),
        _("Check the model on the faster computer and try again."),
        _("Pair again with a new code from Phone access."),
        _("The certificate changed. Pair again on both computers."),
        _("Check the connection or pair again with a new code."),
        _("Check the audio file. The limit is two hours."),
        _("Turn off speaker identification or run on this computer."),
        _("Choose a whole file and one language."),
        _("Use the default speech settings or retry locally."),
        _("Not enough free disk space for this text."),
        _("The selected file changed. Choose it again."),
    ):
        return reason
    return _("Check your network and free disk space.")
