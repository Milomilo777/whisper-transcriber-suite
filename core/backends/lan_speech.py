"""Single-send private desktop speech transport. No URL opener or system proxy."""
from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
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
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= limit


def _text(value: Any) -> str:
    _require(type(value) is str and len(value) <= 16384 and
             not re.search(r"[\x00-\x1f\x7f<>]|[\ud800-\udfff]", value))
    return value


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
    last = 0
    for entry in rows:
        row = _mapping(entry)
        fields = {"text", "start", "end"}
        if options["words"]:
            fields.add("words")
        _require(set(row) == fields)
        _require(_number(row["start"], seconds) and _number(row["end"], seconds)
                 # Adjacent frame endpoints can differ by a floating point rounding error.
                 and last - 1e-9 <= row["start"] <= row["end"])
        last = row["end"]
        text = _text(row["text"])
        if options["words"]:
            words = row["words"]
            if words is None:
                row["words"] = []
                continue
            _require(type(words) is list)
            count += len(words)
            _require(count <= 150000)
            previous = row["start"]
            for token in words:
                word = _mapping(token)
                _require(set(word) == {"word", "probability", "start", "end"})
                _require(_number(word["probability"], 1) and _number(word["start"], seconds)
                         and _number(word["end"], seconds) and previous - 1e-9 <= word["start"]
                         <= word["end"] <= row["end"] + 1e-9)
                previous = word["end"]
                _text(word["word"])
            _require("".join(text.split()) == "".join("".join(w["word"] for w in words).split()))
    return data


def unique_fields(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    _require(len(result) == len(items))
    return result


def _reply(sock: ssl.SSLSocket, limit: int) -> dict[str, Any]:
    from app.i18n import _
    with http.client.HTTPResponse(sock) as response:
        response.begin()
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


def _request(peer: Peer, options: dict[str, Any], stream: BinaryIO, size: int,
             revision: str, cancelled: Callable[[], bool], progress: Callable[[int], None],
             *, ready: bool = False) -> dict[str, Any]:
    upload = bool(revision)
    route = SEND if upload else CHECK
    deadline = time.monotonic() + (12 * 3600 if upload else 15)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # Exact DER pin below, before even the first header.
    offline.require_online("Speech server")
    _require(not cancelled())
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as raw:
        raw.settimeout(6)
        with ctx.wrap_socket(raw) as sock:
            done = threading.Event()

            def watch() -> None:
                while not done.wait(.2):
                    if cancelled() or offline.is_offline() or time.monotonic() >= deadline:
                        try:
                            sock.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
                        return

            threading.Thread(target=watch, daemon=True).start()
            try:
                sock.connect((peer.host, peer.port))
                _check_pin(sock, peer)
                settings = json.dumps(options, ensure_ascii=True, separators=(",", ":"))
                offline.require_online("Speech server")
                _require(not cancelled())
                negotiate = "X-WTS-Ready: 1\r\n" if size and (not upload or ready) else ""
                sock.sendall((f"POST {route} HTTP/1.1\r\nHost: {peer.host}:{peer.port}\r\n"
                              f"{negotiate}X-WTS-Key: {peer.key}\r\nX-WTS-Options: {settings}\r\n"
                              f"X-WTS-Size: {size}\r\nX-WTS-Revision: {revision or '-'}\r\n"
                              f"Content-Length: {size if upload else 0}\r\nConnection: close\r\n\r\n").encode("ascii"))
                if ready:
                    # Only a refusal *here* is retryable. Never retry an
                    # ambiguous write, a lost reply or a final busy status.
                    with sock.makefile("rb", buffering=0) as interim:
                        status = interim.readline(64)
                        if status.startswith(b"HTTP/1.1 409 "):
                            raise _BeforeAudio
                        _require(status == b"HTTP/1.1 100 Continue\r\n" and interim.readline(3) == b"\r\n")
                if upload:
                    sent = last = 0
                    while sent < size:
                        block = stream.read(min(131072, size - sent))
                        _require(block and not cancelled())
                        offline.require_online("Speech server")
                        sock.sendall(block)
                        sent += len(block)
                        percent = sent * 100 // size
                        if percent > last:
                            progress(percent)
                            last = percent
                    sock.settimeout(12 * 3600)
                elif size:
                    sock.settimeout(15)
                result = _reply(sock, MAX_RESULT if upload else 1024)
                _require(not cancelled() and time.monotonic() < deadline)
                return result
            finally:
                done.set()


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
    try:
        return peer, _request(peer, options, stream, size, "", cancelled, progress)
    except (OSError, http.client.RemoteDisconnected, _WrongPeer):
        if not name:
            raise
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
            except (OSError, http.client.RemoteDisconnected, _WrongPeer):
                continue
    raise Refused(_("Pair again with a new code from Phone access."))


def send(code: str, options: dict[str, Any], stream: BinaryIO, size: int,
         cancelled: Callable[[], bool], progress: Callable[[int], None], *,
         name: str = "", notify: Callable[[str, str], None] | None = None) -> dict[str, Any]:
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
        _require(not cancelled() and reply.pop("revision") == revision and
                 reply.pop("sha256") == hashlib.file_digest(cast(Any, stream), "sha256").hexdigest())
        return validate(reply, options, (size - 44) / 32000)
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
            if not 44 < size <= MAX_AUDIO or process.returncode or not source_unchanged(task):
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
                    name=task.lan_host, notify=update)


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
