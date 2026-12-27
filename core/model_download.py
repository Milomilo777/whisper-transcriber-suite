"""Sequential, pinned model downloads. Only verified bytes acquire a final name."""
from __future__ import annotations

import codecs
import contextlib
import email.utils
import hashlib
import http.client
import io
import ipaddress
import itertools
import json
import logging
import os
import re
import socket
import ssl
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import Future, wait
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator

from core import model_manager as mm
from core import hub, language_models, offline, verified_download as verified
from core.paths import publish_new_file as _publish_model_file

logger = logging.getLogger(__name__)
MANIFEST_PATH = Path(__file__).with_name("model_manifest.json")
DEFAULT_HOSTS = ("https://huggingface.co", "https://hf-mirror.com")
_SHA256 = re.compile(r"[a-fA-F0-9]{64}\Z")
_COMMIT = re.compile(r"[a-fA-F0-9]{40}\Z")
_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)\Z")
_RETRY_DELAYS = (1, 2, 4, 8, 16, 32)
_RATE_WINDOW = 120
_MINIMUM_RATE = 10 * 1024
_FILE_RETRY_TIMEOUT = 30
_DOWNLOAD_LOCK_NAME = ".model-download.lock"
_FRESH_PARTS: dict[Path, Path] = {}  # Active private transfers, read by the progress thread.


@dataclass(frozen=True)
class FileInfo:
    size: int
    sha256: str


@dataclass(frozen=True)
class ManifestEntry:
    commit: str
    files: dict[str, FileInfo]
    hosts: tuple[str, ...] = ()
    pinned: bool = False


def _host(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value)
        # urlsplit defers checking non-numeric and out-of-range ports until .port.
        _ = parsed.port
    except ValueError:
        raise ValueError("invalid model host") from None
    if not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError("invalid model host")
    # Plain HTTP is solely for hermetic loopback tests, never a public mirror.
    if (parsed.scheme != "https" and not (
            parsed.scheme == "http" and parsed.hostname == "127.0.0.1")):
        raise ValueError("invalid model host scheme")
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query
            or parsed.fragment or parsed.path.rstrip("/")):
        raise ValueError("invalid model host")
    return value.rstrip("/")


def parse_entry(raw: Any) -> ManifestEntry:
    """Reject the entire entry if any file lacks a pinned size or SHA-256."""
    if not isinstance(raw, dict) or not isinstance(raw.get("commit"), str):
        raise ValueError("missing model commit")
    if not _COMMIT.fullmatch(raw["commit"]):
        raise ValueError("invalid model commit")
    files = raw.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("missing model files")
    parsed: dict[str, FileInfo] = {}
    for name, info in files.items():
        # Runtime model files are flat. Block Windows devices, ADS and traversal too.
        if (not isinstance(name, str) or not re.fullmatch(r"[\w.-]+", name, re.ASCII)
                or name.startswith(".") or name.endswith((".", ".part", ".lock"))
                or name.split(".")[0].upper() in {
                    "CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(10)],
                    *[f"LPT{i}" for i in range(10)]}
                or name.casefold() in {n.casefold() for n in parsed}):
            raise ValueError("invalid model filename")
        if (not isinstance(info, dict) or type(info.get("size")) is not int
                or info["size"] < 0 or not isinstance(info.get("sha256"), str)
                or not _SHA256.fullmatch(info["sha256"])):
            raise ValueError("missing or invalid model file hash/size")
        parsed[name] = FileInfo(info["size"], info["sha256"].lower())
    hosts = raw.get("hosts", [])
    if not isinstance(hosts, list) or any(not isinstance(h, str) for h in hosts):
        raise ValueError("invalid model hosts")
    return ManifestEntry(raw["commit"].lower(), parsed, tuple(_host(h) for h in hosts))


def load_manifest(path: Path | None = None) -> dict[str, ManifestEntry]:
    """Missing/bad manifests fall back to the primary-only legacy downloader."""
    try:
        raw = json.loads((path or MANIFEST_PATH).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("manifest must map repositories to entries")
    except (OSError, ValueError) as exc:
        logger.warning("Model manifest unavailable (%s); using the legacy downloader", type(exc).__name__)
        return {}
    result = {}
    for repo, value in raw.items():
        try:
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo, re.ASCII):
                raise ValueError("invalid model repository")
            result[repo] = replace(parse_entry(value), pinned=True)
        except ValueError as exc:
            logger.warning("Invalid model manifest entry (%s); using the legacy downloader", exc)
    if path is None:
        # An explicit path lets the evaluation read all pins without enabling
        # any candidate in the running app.
        for row in language_models.CANDIDATES:
            result.pop(row.hf_repo, None)
        for row in language_models.pinned_models():
            if row.files:  # published after this version, validated by core.language_model_feed
                result.setdefault(row.hf_repo, ManifestEntry(
                    row.revision, {name: FileInfo(size, digest) for name, size, digest in row.files}, pinned=True))
    return result


@lru_cache(maxsize=128)
def _weights_complete(path: Path, size: int, mtime_ns: int, inode: int) -> bool:
    return _scan_weights(path, size)


def _text_weights(prefix: bytes) -> bool:
    # A text response can look like a very large version number. The
    # bounded sample may end in the middle of a UTF-8 character.
    try:
        sample = codecs.getincrementaldecoder("utf-8")().decode(prefix)
    except UnicodeDecodeError:
        return False
    return all(c >= " " or c in "\t\r\n" for c in sample)


def _scan_weights(path: Path, size: int) -> bool:
    # Adapted from CTranslate2 (https://github.com/OpenNMT/CTranslate2/blob/master/src/models/model.cc) — binary table layout.
    # Scan only on download/load paths. Tk installation hints stay on hub.model_weights_present.
    with path.open("rb", buffering=512) as stream:
        def number(width: int = 4) -> int:
            data = stream.read(width)
            if len(data) != width:
                raise EOFError
            return int.from_bytes(data, "little")

        def skip(length: int) -> None:
            if stream.seek(length, os.SEEK_CUR) > size:
                raise EOFError

        try:
            version = number()
            if version == 0:
                return False
            if version > 6:
                stream.seek(0)
                return not _text_weights(stream.read(512))
            if version >= 2:
                skip(number(2))  # spec
                number()  # revision
            for _ in range(number()):
                skip(number(2))  # variable name
                skip(4 * number(1))  # dimensions
                kind = number(1)
                skip(number() * (kind if version < 4 else 1))
            if version >= 3:
                for _ in range(2 * number()):  # alias and target
                    skip(number(2))
            return True
        except EOFError:
            return False


def damaged_weights(folder: Path) -> str:
    return (f"The model in {folder} is damaged (model.bin cannot be read). Download the model "
            "again (start a transcription, or pick the model in Advanced settings).")


@lru_cache(maxsize=32)
def _stock_digest(path: Path, stamp: tuple[int, ...], changed: int) -> str:
    # Multiple installation checks can refer to the same multi-GB weights.
    return verified.file_sha256(path)


def weights_match(folder: Path, entry: ManifestEntry | None = None) -> bool:
    path = (folder / "model.bin").absolute()
    if not _intact(path):
        return False
    expected = entry.files.get("model.bin") if entry else None
    if expected is None:
        return True
    try:
        from core.paths import change_time, input_stamp

        stat_info = path.stat()
        # Custom revisions can have any size. Even two stock models can
        # share a size, so only a digest unique to a different model rules it out.
        others = {info.sha256 for other in load_manifest().values()
                  if (info := other.files.get("model.bin")) and info.size == stat_info.st_size
                  and info.sha256 != expected.sha256}
        if others:
            changed = change_time(path, stat_info)
            digest = (_stock_digest(path, input_stamp(stat_info), changed)
                      if changed else verified.file_sha256(path))
            return digest not in others
    except OSError:
        pass  # A sharing violation is not evidence of a different model.
    return True


def _intact(path: Path, *, strict: bool = False) -> bool:
    try:
        info = path.stat()
        # Rapid in-place Windows writes can share a timestamp, size and inode.
        if time.time_ns() - info.st_mtime_ns < 2_000_000_000:
            return _scan_weights(path, info.st_size)
        return _weights_complete(path, info.st_size, info.st_mtime_ns, info.st_ino)
    except FileNotFoundError:
        return False
    except OSError:
        if strict:
            raise
        # A sharing violation cannot prove truncation. Leave the original in place.
        return True


def model_complete(folder: Path, entry: ManifestEntry) -> bool:
    """Weights install last; older installs need not match today's file list."""
    if any((folder / (name + ".part")).exists() for name in entry.files):
        return False
    if "model.bin" in entry.files:
        return mm.model_weights_present(folder) and weights_match(folder, entry)
    return all(_installed_file(folder / name) for name in entry.files)


def _damaged(path: Path, name: str) -> bool:
    if name in hub.SMALL_MODEL_FILES:
        return hub.model_file_damaged(path, name)
    return path.stat().st_size == 0


def _installed_file(path: Path, entry: ManifestEntry | None = None) -> bool:
    return (path.is_file() and not _damaged(path, path.name)
            and (path.name != "model.bin" or entry is None or _intact(path.absolute(), strict=True)))


@contextlib.contextmanager
def _repair_backup(backup: Path, final: Path) -> Iterator[None]:
    """Restore on interruption so a retry can still account for the old weights."""
    from core.paths import change_time

    def changed() -> int:
        try:
            return change_time(backup, backup.stat())
        except OSError:
            return 0

    saved = verified.partial_fingerprint(backup)
    stamp = changed()

    def unchanged() -> bool:
        return bool(stamp and changed() == stamp and saved is not None
                    and verified.partial_fingerprint(backup) == saved)

    try:
        with backup.open("rb") as stream:
            binary = backup.stat().st_size < 4 or not _text_weights(stream.read(512))
        yield
    except BaseException:
        if unchanged():
            with contextlib.suppress(OSError):
                _publish_model_file(backup, final)  # Never overwrite a concurrent restore.
        raise
    # Keep unrelated text and any file that replaced the backup during transfer.
    if binary and unchanged():
        with contextlib.suppress(OSError, verified.DownloadError):
            with verified.retire_part(backup, saved):
                pass


def _retire_damaged(path: Path) -> None:
    # Move the placeholder before downloading. A restore that wins the
    # race to this name must survive both this step and final publication.
    def move_empty(source: Path, saved: Path) -> None:
        os.rename(source, saved)
        info = saved.lstat()
        if not stat.S_ISREG(info.st_mode) or not _damaged(saved, source.name):
            _publish_model_file(saved, source)
            raise FileExistsError(source)

    with verified.retire_part(path, verified.partial_fingerprint(path), rename=move_empty):
        pass


def downloaded_bytes(folder: Path, entry: ManifestEntry) -> int:
    """Measure the pinned download's saved progress in manifest bytes."""
    total = 0
    for name, info in entry.files.items():
        final = folder / name
        try:
            if _installed_file(final, entry):
                total += info.size
                continue
            part = verified.part_path(final)
            partial = verified.part_stat(_FRESH_PARTS.get(part.absolute(), part))
            if partial is None:
                # A concurrent promotion can move the part after the first check.
                if _installed_file(final, entry):
                    total += info.size
            elif partial.st_size <= info.size:
                total += partial.st_size
        except (OSError, verified.DownloadError):
            continue
    return total


def _plain_directory(path: Path) -> bool:
    info = path.lstat()
    return (stat.S_ISDIR(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _discard_hub_partials(folder: Path, entry: ManifestEntry, cancel: threading.Event | None) -> None:
    """Reclaim legacy Hub partials after a successful pinned transfer."""
    try:
        if not _plain_directory(folder):
            return
        cache = folder.resolve(strict=True)
        for component in (".cache", "huggingface", "download"):
            cache /= component
            if not _plain_directory(cache):
                return
    except (OSError, RuntimeError):
        return

    # Walk real directories only, including on Windows where junctions can
    # look like directories. The pinned lock covers the whole cleanup.
    pending = [cache]
    while pending:
        _check_cancel(cancel)
        directory = pending.pop()
        try:
            if directory.resolve(strict=True) != directory:
                continue
            children = list(directory.iterdir())
            # The legacy Hub uses per-file locks with names unrelated to the
            # blob names. Take the manifest files' locks even if the legacy
            # writer has only just started and its lock was absent at listing.
            with contextlib.ExitStack() as locks:
                if any(child.suffix == ".incomplete" for child in children):
                    from huggingface_hub.utils import WeakFileLock

                    lock_paths = {child for child in children if child.suffix == ".lock"}
                    if directory == cache:
                        lock_paths.update(directory / (name + ".lock") for name in entry.files)
                    for path in sorted(lock_paths):
                        _check_cancel(cancel)
                        if directory.resolve(strict=True) != directory:
                            raise OSError("Legacy model cache moved during cleanup")
                        verified.part_stat(path)
                        locks.enter_context(WeakFileLock(path, timeout=0.01))
                for child in children:
                    _check_cancel(cancel)
                    try:
                        if _plain_directory(child):
                            pending.append(child)
                        elif (child.suffix == ".incomplete"
                                and verified.part_stat(child) is not None
                                and directory.resolve(strict=True) == directory):
                            child.unlink()
                    except (OSError, RuntimeError) as exc:
                        logger.debug("Could not remove legacy model partial %s: %s", child, exc)
        except (ImportError, OSError, RuntimeError) as exc:
            logger.debug("Could not clean legacy model cache %s: %s", directory, exc)


class _Cancelled(Exception):
    pass


class _Stalled(TimeoutError):
    pass


class _Retryable(Exception):
    pass


class _HostUnavailable(Exception):
    def __init__(self, message: str, *, reject_bytes: bool = False):
        super().__init__(message)
        self.reject_bytes = reject_bytes


class _TryMirror(_HostUnavailable):
    """Keep the current host as a last resort if its mirror fails."""


class _RenameBlocked(PermissionError):
    pass


def _local_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


def _through_proxy(target: urllib.parse.SplitResult) -> bool:
    """The choice urllib's ProxyHandler makes for the same address."""
    return bool(urllib.request.getproxies().get(target.scheme)) and not urllib.request.proxy_bypass(target.netloc)


def _check_proxied_name(host: str) -> None:
    try:
        local = _local_address(ipaddress.ip_address(host))
    except ValueError:
        # A name of the outside world: not "localhost", nor another spelling of an address.
        name, _dot, last = host.rstrip(".").rpartition(".")
        local = not name or last == "localhost" or last[0].isdigit()
    if local:
        raise ValueError("invalid model host")


class _ModelRedirects(verified._HttpsOnlyRedirects):
    """Retain urllib's redirect limits without draining an untrusted body."""

    def __init__(self, allow_loopback: bool = False):
        self.allow_loopback = allow_loopback

    def http_error_302(self, req, fp, code, msg, headers):
        fp.close()
        # urllib reads this empty substitute while handling relative URLs,
        # redirect counts and method/header rules. It never reads the socket body.
        return super().http_error_302(req, io.BytesIO(), code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            target = urllib.parse.urlsplit(newurl)
            _host(f"{target.scheme}://{target.netloc}")
            if _through_proxy(target):
                # The proxy looks the name up; this computer may not be able to.
                _check_proxied_name(target.hostname or "")
            elif not (self.allow_loopback and target.hostname == "127.0.0.1"):
                addresses = socket.getaddrinfo(target.hostname, target.port or 443,
                                               type=socket.SOCK_STREAM)
                ips = [ipaddress.ip_address(a[4][0]) for a in addresses]
                if not ips or any(map(_local_address, ips)):
                    raise ValueError("invalid model host")
        except socket.gaierror as exc:
            raise urllib.error.URLError(exc) from exc
        except (ValueError, OSError):
            raise _HostUnavailable("invalid model host") from None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_cancel(event: threading.Event | None) -> None:
    if event is not None and event.is_set():
        raise _Cancelled


def _retry_after(error: urllib.error.HTTPError) -> float:
    value = (error.headers or {}).get("Retry-After", "").strip()
    try:
        seconds = int(value) if value.isdecimal() else email.utils.parsedate_to_datetime(value).timestamp() - time.time()
        return max(0, min(60, seconds))
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


class _MinimumRate:
    """Measure payload across reconnects; allow two minutes to establish a rate."""

    def __init__(self, clock: Callable[[], float]):
        self.observe: Callable[[float, int], None] | None = None
        self.clock = clock
        self.started = clock()
        self.received = 0

    def check(self) -> None:
        now = self.clock()
        elapsed = now - self.started
        if self.observe:
            self.observe(elapsed, self.received)
        if elapsed >= _RATE_WINDOW:
            if self.received < _MINIMUM_RATE * elapsed:
                raise _HostUnavailable("repeated download stalls")
            self.started = now
            self.received = 0


class _SocketReader(io.RawIOBase):
    """Poll recv directly: unlike SocketIO, a timeout does not poison this reader.

    The makefile reference retains the socket after urllib closes its connection.
    HTTPResponse still parses headers, chunk framing and redirects normally.
    """

    def __init__(self, sock: Any, cancel: threading.Event | None,
                 idle_timeout: float, deadline: float | None, rate: _MinimumRate | None = None):
        self.sock = sock
        self._socket_timeout = sock.gettimeout()
        self.holder = sock.makefile("rb", buffering=0)
        self.cancel = cancel
        self.idle_timeout = idle_timeout
        self.deadline = deadline
        self.rate = rate
        self.last_byte = time.monotonic()
        self.poll: Callable[[float], None] = lambda limit: None
        self.body_started = False
        sock.settimeout(min(0.1, idle_timeout))

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        while True:
            _check_cancel(self.cancel)
            self.poll(5)
            if self.rate is not None:
                self.rate.check()
            now = time.monotonic()
            if now - self.last_byte >= self.idle_timeout or (
                    self.deadline is not None and now >= self.deadline):
                raise _Stalled("no bytes received before the download timeout")
            try:
                count = self.sock.recv_into(buffer)
            except socket.timeout:
                continue
            finally:
                # One blocking socket call can legitimately consume 30 seconds.
                self.poll(30)
            if count and not self.body_started:
                self.last_byte = time.monotonic()
            return count

    def close(self) -> None:
        if self.closed:
            return
        try:
            # CONNECT closes its response before the connection begins TLS.
            self.sock.settimeout(self._socket_timeout)
        finally:
            try:
                self.holder.close()
            finally:
                super().close()


class ModelDownloader:
    """One download's host preferences and probes; no persistent host state."""

    def __init__(self, *, hosts: list[str] | None = None,
                 retry_delays: tuple[float, ...] = _RETRY_DELAYS,
                 stall_timeout: float = 30, probe_timeout: float = 5,
                 max_stalls: int = 3, chunk_size: int = 256 * 1024,
                 allow_loopback_redirects: bool = False):
        self.hosts = [_host(h) for h in (hosts if hosts is not None else DEFAULT_HOSTS)]
        self.retry_delays = retry_delays
        self.stall_timeout = stall_timeout
        self.probe_timeout = min(5, probe_timeout)
        self.max_stalls = max_stalls
        self.chunk_size = chunk_size
        self.allow_loopback_redirects = allow_loopback_redirects
        self._rate_clock: Callable[[], float] = time.monotonic
        self._rate: _MinimumRate | None = None
        self._prepared_parts: dict[Path, tuple[int, int]] = {}
        self.probed: dict[str, bool] = {}
        self.unavailable: set[str] = set()
        self.tried: list[str] = []
        self.preferred: str | None = None
        self.retrying = threading.Event()
        self.on_retry: Callable[[bool], None] | None = None
        self.last_host = "-"
        self.http_status: int | None = None
        self._resume_at: dict[str, tuple[float, int | None]] = {}
        self._idle_until = float("inf")
        self._mirror_at = float("inf")

    def _notice(self, slow: bool = True) -> None:
        if self.retrying.is_set() != slow:
            if slow:
                self.retrying.set()
            else:
                self.retrying.clear()
            if self.on_retry:
                self.on_retry(slow)

    def _shift_budget(self, gap: float) -> None:
        self._idle_until += gap
        self._mirror_at += gap
        if self._rate is not None:
            self._rate.started += gap

    def _retry_wait(self, delay: float, cancel: threading.Event | None) -> None:
        due = time.monotonic() + delay
        self._wait(delay, cancel)
        excess = time.monotonic() - due
        if excess > 5:
            self._shift_budget(excess)

    def _observe(self, elapsed: float, received: int) -> None:
        left = self._idle_until - time.monotonic()
        if left <= 0:
            raise _HostUnavailable("repeated download stalls")
        if time.monotonic() >= self._mirror_at and (
                left <= 30 or (elapsed >= 30 and received < elapsed * _MINIMUM_RATE)):
            raise _TryMirror("repeated download stalls")
        if left <= 48 or (elapsed >= 12 and received < elapsed * _MINIMUM_RATE):
            self._notice()
        elif received >= _MINIMUM_RATE and received >= elapsed * _MINIMUM_RATE:
            self._notice(False)

    def _open(self, url: str, headers: dict[str, str], cancel: threading.Event | None,
              *, probe: bool = False) -> Any:
        timeout = self.probe_timeout if probe else self.stall_timeout
        deadline = time.monotonic() + timeout if probe else None
        rate = None if probe else self._rate

        # The connect worker and its caller can both wake on the same poll.
        # Account for a suspension once, before either checks a deadline.
        abandoned = False
        lock = threading.Lock()
        last = time.monotonic()
        reader: _SocketReader | None = None

        def poll(limit: float) -> None:
            nonlocal last
            with lock:
                now = time.monotonic()
                gap = now - last
                last = now
                if not abandoned and gap > limit:
                    self._shift_budget(gap)
                    if reader is not None:
                        reader.last_byte = min(now, reader.last_byte + gap)

        class Response(http.client.HTTPResponse):
            def __init__(self, sock, *args, **kwargs):
                super().__init__(sock, *args, **kwargs)
                if self.fp is not None:
                    self.fp.close()
                self.download_reader = _SocketReader(sock, cancel, timeout, deadline, rate)
                nonlocal reader
                reader = self.download_reader
                reader.poll = poll
                self.fp = io.BufferedReader(self.download_reader)

        def connection(cls, host, **kwargs):
            conn = cls(host, **kwargs)
            connect = conn.connect

            def connect_or_unavailable():
                try:
                    try:
                        connect()
                    finally:
                        poll(30)
                    _check_cancel(cancel)
                    if (deadline is not None and time.monotonic() >= deadline) or time.monotonic() >= self._idle_until:
                        raise _HostUnavailable("repeated download stalls")
                except (OSError, http.client.HTTPException) as exc:
                    # Only connection/TLS setup failures discard this host at once.
                    raise _HostUnavailable(self._cause(exc)) from None

            conn.connect = connect_or_unavailable
            conn.response_class = Response
            return conn

        class HTTP(urllib.request.HTTPHandler):
            def http_open(self, req):
                return self.do_open(lambda host, **kw: connection(http.client.HTTPConnection, host, **kw), req)

        class HTTPS(urllib.request.HTTPSHandler):
            def https_open(self, req):
                return self.do_open(lambda host, **kw: connection(http.client.HTTPSConnection, host, **kw), req)

        opener = urllib.request.build_opener(HTTP(), HTTPS(), _ModelRedirects(self.allow_loopback_redirects))
        req = urllib.request.Request(url, headers={
            "User-Agent": "WhisperTranscriberSuite", "Accept-Encoding": "identity", **headers,
        }, method="HEAD" if probe else "GET")
        # DNS and TLS setup can block beyond a socket timeout. Only this
        # helper owns a late response, never the partial or its write lock.
        pending: Future[Any] = Future()

        def request() -> None:
            try:
                pending.set_result(opener.open(req, timeout=timeout if probe else min(30, self.stall_timeout)))
            except BaseException as exc:
                pending.set_exception(exc)

        def discard(future: Future[Any]) -> None:
            response = future.exception() or future.result()
            if close := getattr(response, "close", None):
                close()

        threading.Thread(target=request, daemon=True, name="model-connect").start()
        try:
            while not wait([pending], timeout=0.1).done:
                poll(5)
                _check_cancel(cancel)
                if deadline is not None and time.monotonic() >= deadline:
                    raise _Stalled("model probe timed out")
                self._observe(0, 0)
        except BaseException:
            with lock:
                abandoned = True
            pending.add_done_callback(discard)
            raise
        return pending.result()

    @staticmethod
    def _url(host: str, repo: str, commit: str, name: str) -> str:
        return f"{host}/{urllib.parse.quote(repo, safe='/')}/resolve/{commit}/{urllib.parse.quote(name)}"

    def _probe(self, host: str, url: str, cancel: threading.Event | None) -> bool:
        if host in self.probed:
            return self.probed[host]
        self.probed[host] = False
        try:
            with self._open(url, {}, cancel, probe=True):
                pass
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (429, 503) and (delay := _retry_after(exc)):
                self._resume_at[host] = (time.monotonic() + delay, exc.code)
                self._notice()
            # A failed HEAD only changes priority; GET remains authoritative.
            self.probed[host] = exc.code in (405, 501)
        except (urllib.error.URLError, OSError, http.client.HTTPException, _HostUnavailable):
            pass
        else:
            self.probed[host] = True
        return self.probed[host]

    def _ordered_hosts(self, hosts: list[str], repo: str, commit: str, name: str,
                       cancel: threading.Event | None) -> Iterator[str]:
        deferred = []
        ordered = ([self.preferred] if self.preferred else []) + hosts
        for host in dict.fromkeys(ordered):
            if time.monotonic() >= self._idle_until:
                return
            if host in self.unavailable:
                continue
            if self._probe(host, self._url(host, repo, commit, name), cancel):
                yield host
            else:
                deferred.append(host)
        yield from deferred

    @staticmethod
    def _cause(exc: BaseException) -> str:
        if isinstance(exc, urllib.error.URLError):
            exc = exc.reason if isinstance(exc.reason, BaseException) else exc
        return mm.redact_urls(str(exc))[:300] or type(exc).__name__

    @staticmethod
    def _wait(delay: float, cancel: threading.Event | None) -> None:
        if cancel is None:
            time.sleep(delay)
        elif cancel.wait(delay):
            raise _Cancelled

    def _prepare_partial(self, part: Path, size: int,
                         cancel: threading.Event | None) -> tuple[int, tuple[int, int] | None]:
        part_info = verified.part_stat(part, recover=True)
        offset = part_info.st_size if part_info is not None else 0
        if offset > size:
            self._file_op(part.unlink, cancel)
            offset = 0
            part_info = None
        if offset == size and part_info is not None:
            return offset, None
        identity = verified._part_identity(part_info) if part_info is not None else None
        prepared = self._prepared_parts.get(part)
        started = self._rate_clock()
        idle_started = time.monotonic()
        try:
            if prepared is not None and prepared == identity:
                # SMB directory metadata can still describe a replaced path.
                # Validate reuse against a read-only handle before trusting it.
                with self._file_op(lambda: part.open("rb"), cancel) as saved:
                    opened_identity = verified._part_identity(os.fstat(saved.fileno()))
                if opened_identity != prepared:
                    prepared = None
                    self._prepared_parts.pop(part, None)
                    part_info = verified.part_stat(part, recover=True)
                    offset = part_info.st_size if part_info is not None else 0
                    if offset > size:
                        self._file_op(part.unlink, cancel)
                        offset, part_info = 0, None
                    if offset == size and part_info is not None:
                        return offset, None
                    identity = (verified._part_identity(part_info)
                                if part_info is not None else None)
            if identity is None or prepared != identity:
                prepared = self._file_op(
                    lambda: verified.prepare_part(part, offset, check_cancel=lambda: _check_cancel(cancel)), cancel)
                if prepared is not None:
                    self._prepared_parts[part] = prepared
                else:
                    self._prepared_parts.pop(part, None)
        finally:
            if self._rate is not None:
                # Local copying and file-lock waits are not network stalls.
                self._idle_until += max(0.0, time.monotonic() - idle_started)
                self._rate.started += max(0.0, self._rate_clock() - started)
        return offset, prepared

    def _fetch(self, url: str, part: Path, info: FileInfo,
               cancel: threading.Event | None, *, fresh: bool = False,
               restart: bool = False) -> str | None:
        if fresh:
            # Only attempts in our private directory use this path. A short
            # response is retried from byte zero without trusting file IDs.
            self._file_op(lambda: part.unlink(missing_ok=True), cancel)
            offset, prepared = 0, None
        else:
            offset, prepared = self._prepare_partial(part, info.size, cancel)
            if offset == info.size and part.exists():
                return None
        # Preparation checks its temporary prefix space separately. Recheck
        # after it finishes, including when an aliased original retained bytes.
        mm._require_free_space(part.parent, info.size - offset, "the model download")
        # After a rejected Range, request the full body but retain the
        # offset so it gets the same private staging as an ignored Range.
        headers = {"Range": f"bytes={offset}-"} if offset and not restart else {}
        target = part
        try:
            with self._open(url, headers, cancel) as response:
                self.http_status = status = response.status
                if response.headers.get("Content-Type", "").partition(";")[0].strip().lower() == "text/html":
                    raise _HostUnavailable("received an HTML page instead of model data")
                if status == 206:
                    match = _RANGE.fullmatch(response.headers.get("Content-Range", ""))
                    if not match or tuple(map(int, match.groups())) != (offset, info.size - 1, info.size):
                        raise _HostUnavailable("server returned an incorrect Content-Range", reject_bytes=True)
                elif status == 200:
                    if offset:
                        # A host ignoring Range must earn the saved prefix's replacement.
                        target = part.with_name("." + part.name + ".restart")
                        if target.is_symlink():
                            raise mm.ModelDestinationNotWritable(part.parent)
                        mm._require_free_space(part.parent, info.size, "the model download")
                    offset = 0
                else:
                    raise _HostUnavailable(f"HTTP {status}")
                length = response.headers.get("Content-Length")
                if length is not None and (not length.isdecimal() or int(length) != info.size - offset):
                    raise _HostUnavailable("server returned an incorrect Content-Length", reject_bytes=True)
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise _HostUnavailable("server returned an encoded model file", reject_bytes=True)
                if target != part:
                    self._prepared_parts.pop(target, None)
                digest = self._receive(response, target, offset, info, cancel,
                                       prepared=prepared if target == part else None, fresh=fresh)
                if target != part:
                    if digest != info.sha256:
                        raise _HostUnavailable("download does not match its pinned checksum", reject_bytes=True)
                    self._file_op(lambda: os.replace(target, part), cancel, rename=True)
                return digest
        finally:
            # Close the socket before local cleanup. One best-effort unlink
            # cannot delay or replace a cancellation/network error; the next
            # admitted download retries removal before reusing this name.
            if target != part:
                expected = self._prepared_parts.pop(target, None)
                with contextlib.suppress(OSError, verified.DownloadError):
                    if (expected is not None and not target.is_symlink()
                            and verified._part_identity(target.lstat()) == expected):
                        target.unlink()

    def _receive(self, response: Any, target: Path, offset: int, info: FileInfo,
                 cancel: threading.Event | None, *,
                 prepared: tuple[int, int] | None = None, fresh: bool = False) -> str | None:
        # Count payload progress, not trickled HTTP chunk headers/keepalives.
        response.download_reader.poll(5)
        response.download_reader.body_started = True
        response.download_reader.last_byte = time.monotonic()
        digest = hashlib.sha256() if offset == 0 else None
        done = offset

        @contextlib.contextmanager
        def local_work() -> Iterator[None]:
            idle_started = time.monotonic()
            rate_started = self._rate_clock()
            try:
                yield
            finally:
                # Storage/lock waits are not evidence of a stalled mirror.
                # Shift rather than reset: preserve time already spent reading.
                local = max(0.0, time.monotonic() - idle_started)
                response.download_reader.poll(float("inf"))
                response.download_reader.last_byte += local
                self._idle_until += local
                if self._rate is not None:
                    self._rate.started += max(0.0, self._rate_clock() - rate_started)

        stack = contextlib.ExitStack()
        try:
            with local_work():
                if fresh:
                    stream = self._file_op(lambda: stack.enter_context(target.open("xb")), cancel)
                else:
                    stream = self._file_op(
                        lambda: stack.enter_context(verified.open_part(target, offset, prepared=prepared)), cancel)
                    self._prepared_parts[target] = verified._part_identity(os.fstat(stream.fileno()))
            while True:
                _check_cancel(cancel)
                response.download_reader.poll(5)
                if self._rate is not None and done < info.size:
                    self._rate.check()
                chunk = response.read1(self.chunk_size)
                response.download_reader.poll(5)
                if not chunk:
                    break
                response.download_reader.last_byte = time.monotonic()
                self._idle_until = time.monotonic() + 60
                if done + len(chunk) > info.size:
                    raise _HostUnavailable("server sent more bytes than the pinned size", reject_bytes=True)
                if self._rate is not None:
                    self._rate.received += len(chunk)
                    if done + len(chunk) < info.size:
                        self._rate.check()
                with local_work():
                    stream.write(chunk)
                    if digest is not None:
                        digest.update(chunk)
                done += len(chunk)
                if done == info.size:
                    response.download_reader.rate = None
            with local_work():
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            with local_work():
                stack.close()
        if done != info.size:
            raise _Retryable(f"download stopped early ({done} of {info.size} bytes)")
        return digest.hexdigest() if digest is not None else None

    def _transfer(self, url: str, part: Path, info: FileInfo,
                  cancel: threading.Event | None, *, fresh: bool = False) -> str | None:
        # Retain this file's owned inode across mirror retries, never old jobs
        # or the completed restart scratch of a different file.
        self._prepared_parts = ({part: self._prepared_parts[part]}
                                if part in self._prepared_parts else {})
        retries = iter(self.retry_delays)
        stalls = restarts = failures = 0
        highest = part.stat().st_size if part.exists() else 0
        self._rate = _MinimumRate(self._rate_clock)
        self._rate.observe = self._observe
        # Adapted from Ollama (https://github.com/ollama/ollama/blob/main/server/download.go) —
        # retained partials, a 30-second idle watchdog, and stalls outside the backoff budget.
        while True:
            _check_cancel(cancel)
            self._rate.check()
            retry_after = 0
            self.http_status = None
            try:
                if fresh:
                    return self._fetch(url, part, info, cancel, fresh=True)
                if restarts:
                    return self._fetch(url, part, info, cancel, restart=True)
                return self._fetch(url, part, info, cancel)
            except _Stalled:
                self._notice()
                stalls += 1
                if stalls >= self.max_stalls:
                    raise _HostUnavailable("repeated download stalls") from None
                continue
            except urllib.error.HTTPError as exc:
                exc.close()
                self.http_status = exc.code
                retry_after = _retry_after(exc)
                if exc.code == 416 and restarts == 0:
                    restarts += 1
                    continue
                if exc.code < 500 and exc.code not in (408, 429):
                    raise _HostUnavailable(f"HTTP {exc.code}") from None
                cause = f"HTTP {exc.code}"
            except (urllib.error.URLError, ssl.SSLError, ConnectionError, TimeoutError,
                    http.client.HTTPException, _Retryable) as exc:
                cause = self._cause(exc)
            current = part.stat().st_size if part.exists() else 0
            if current > highest:
                highest = current
                failures = 0
                retries = iter(self.retry_delays)
            else:
                failures += 1
            delay = next(retries, None)
            if delay is None:
                raise _HostUnavailable(cause)
            self._notice()
            delay = max(delay, retry_after)
            left = self._idle_until - time.monotonic()
            if delay > left:
                raise _HostUnavailable(cause)
            if (retry_after or 0 < failures < 6) and time.monotonic() + delay > self._mirror_at:
                self._resume_at[self._current_host] = (time.monotonic() + delay, self.http_status)
                raise _TryMirror(cause)
            self._retry_wait(delay, cancel)
            if failures >= 6 or time.monotonic() >= self._idle_until:
                raise _HostUnavailable(cause)

    def _digest(self, path: Path, cancel: threading.Event | None) -> str:
        digest = hashlib.sha256()
        with self._file_op(lambda: path.open("rb"), cancel) as stream:
            while chunk := stream.read(1024 * 1024):
                _check_cancel(cancel)
                digest.update(chunk)
        return digest.hexdigest()

    def _file_op(self, operation: Callable[[], Any], cancel: threading.Event | None,
                 *, rename: bool = False) -> Any:
        deadline = time.monotonic() + _FILE_RETRY_TIMEOUT
        while True:
            _check_cancel(cancel)
            try:
                return operation()
            except PermissionError as exc:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if rename:
                        raise _RenameBlocked(str(exc)) from exc
                    raise
                self._wait(min(0.1, remaining), cancel)

    def _replace(self, part: Path, final: Path, cancel: threading.Event | None) -> None:
        self._file_op(lambda: _publish_model_file(part, final), cancel, rename=True)

    def _remove_restart(self, part: Path, cancel: threading.Event | None = None) -> None:
        side = part.with_name("." + part.name + ".restart")
        # Preflight/success cleanup remains cancellable during scanner waits.
        self._file_op(lambda: side.unlink(missing_ok=True), cancel)

    def download(self, repo: str, folder: Path, entry: ManifestEntry,
                 *, cancel_event: threading.Event | None = None) -> bool:
        """Return False on cancellation; retain saved prefixes, discard rejected bytes."""
        try:
            _check_cancel(cancel_event)
            if not entry.pinned:
                known = load_manifest().get(repo)
                if (known and known.pinned and known.commit == entry.commit
                        and known.files.get("model.bin") == entry.files.get("model.bin")):
                    entry = replace(entry, pinned=True)
            if model_complete(folder, entry):
                return True
            offline.require_online(f"downloading the model {repo}")
            from .storage import ensure_directory
            ensure_directory(folder)
            busy = ("This file is already being downloaded (another window of the app?); "
                    "wait for that download to finish.")
            with verified.exclusive_lock(folder / _DOWNLOAD_LOCK_NAME, busy, strict=True):
                with contextlib.ExitStack() as repairs:
                    ok = self._download(repo, folder, entry, cancel_event, repairs)
                if ok:
                    _check_cancel(cancel_event)
                    _discard_hub_partials(folder, entry, cancel_event)
                    _check_cancel(cancel_event)
                return ok
        except _Cancelled:
            return False
        except OSError as exc:
            if isinstance(exc, _RenameBlocked) or getattr(exc, "winerror", None) in mm._FILE_IN_USE_WINERRORS:
                raise mm.HuggingFaceDownloadError(
                    "a file in the model folder is in use by another program "
                    "(often an antivirus scan). Wait a moment, then try again. "
                    f"[{type(exc).__name__}: {exc}]") from exc
            if mm._is_permission_error(exc) and not mm._is_disk_full(exc):
                raise mm.ModelDestinationNotWritable(folder) from exc
            raise mm.HuggingFaceDownloadError(mm._describe_download_error(
                exc, folder, self._tried_names())) from exc
        except verified.DownloadError as exc:
            raise mm.HuggingFaceDownloadError(str(exc)) from exc

    def _tried_names(self) -> str:
        return ", ".join(dict.fromkeys(urllib.parse.urlsplit(h).hostname or "" for h in self.tried))

    def _download(self, repo: str, folder: Path, entry: ManifestEntry,
                  cancel: threading.Event | None, repairs: contextlib.ExitStack) -> bool:
        self._prepared_parts.clear()
        missing = []
        needed = 0
        for name, info in entry.files.items():
            final = folder / name
            part = verified.part_path(final)
            self._remove_restart(part, cancel)
            if final.exists():
                if not final.is_file():
                    raise mm.ModelDestinationNotWritable(folder)
                if _installed_file(final, entry):
                    if name == "model.bin" and not weights_match(folder, entry):
                        raise mm.HuggingFaceDownloadError(damaged_weights(folder))
                    # A restore can win publication after the transfer. Only
                    # retire a complete pinned download, never an unknown prefix.
                    saved = verified.partial_fingerprint(part)
                    if (saved is not None and saved[2] == info.size
                            and verified.is_verified(part, info.size, info.sha256,
                                                     check_cancel=lambda: _check_cancel(cancel))
                            and _installed_file(final, entry)
                            and verified.partial_fingerprint(part) == saved):
                        with verified.retire_part(part, saved):
                            pass
                    continue
                if _installed_file(final):
                    # Preserve a possible older revision. Never overwrite a concurrent restore.
                    import uuid

                    backup = folder / ("model.bin." + uuid.uuid4().hex + ".bak")
                    final.rename(backup)
                    repairs.enter_context(_repair_backup(backup, final))
                    if _intact(backup):
                        _publish_model_file(backup, final)
                        continue
                else:
                    _retire_damaged(final)
            verified.sweep_fresh_parts(part, lock_name=_DOWNLOAD_LOCK_NAME)
            part_info = verified.part_stat(part, recover=True)
            have = part_info.st_size if part_info is not None else 0
            needed += info.size - have if have <= info.size else info.size
            missing.append((name, info))
        if not missing:
            return True
        mm._require_free_space(folder, needed, "the model download")
        hosts = list(dict.fromkeys([*self.hosts, *entry.hosts]))
        # The weights go last: a folder holding model.bin counts as installed,
        # so a cut-off download must not leave it there without its small files.
        missing.sort(key=lambda item: (item[0] == "model.bin", item[1].size))
        for name, info in missing:
            _check_cancel(cancel)
            self._download_file(repo, folder / name, info, hosts, entry.commit, cancel)
        _check_cancel(cancel)
        return True

    def _download_file(self, repo: str, final: Path, info: FileInfo, hosts: list[str],
                       commit: str, cancel: threading.Event | None) -> None:
        with contextlib.ExitStack() as stack:
            shared_part = part = verified.part_path(final)
            fresh = False
            saved = None
            cause = "no download host is available"
            self._idle_until = time.monotonic() + 60
            postponed: list[str] = []
            moving = False
            remaining = set(hosts) - self.unavailable
            ordered = self._ordered_hosts(hosts, repo, commit, final.name, cancel)
            for host in itertools.chain(ordered, postponed):
                if time.monotonic() >= self._idle_until:
                    break
                self.last_host = urllib.parse.urlsplit(host).hostname or "-"
                self._current_host = host
                remaining.discard(host)
                # Include probes in the first half of the shared idle budget.
                if remaining and time.monotonic() < self._idle_until - 30:
                    self._mirror_at = self._idle_until - 30
                elif moving and host not in postponed:
                    self._mirror_at = time.monotonic() + 30
                if host not in self.tried:
                    self.tried.append(host)
                url = self._url(host, repo, commit, final.name)
                checkpoint = part.stat().st_size if part.exists() else 0
                if checkpoint > info.size:
                    checkpoint = 0
                if not fresh:
                    saved = verified.partial_fingerprint(shared_part)
                try:
                    resume, self.http_status = self._resume_at.pop(host, (0., None))
                    if resume >= self._idle_until:
                        raise _HostUnavailable(f"HTTP {self.http_status}")
                    if resume > self._mirror_at:
                        self._resume_at[host] = (resume, self.http_status)
                        raise _TryMirror(f"HTTP {self.http_status}")
                    delay = resume - time.monotonic()
                    if delay > 0:
                        self._retry_wait(delay, cancel)
                    try:
                        self._verified_transfer(url, part, info, cancel, fresh=fresh)
                    except verified.PartIdentityError as exc:
                        _check_cancel(cancel)
                        saved = exc.retirement_fingerprint(saved)
                        part = stack.enter_context(verified.fresh_part(part, exc, lock_name=_DOWNLOAD_LOCK_NAME))
                        progress_key = shared_part.absolute()
                        _FRESH_PARTS[progress_key] = part
                        stack.callback(_FRESH_PARTS.pop, progress_key, None)
                        fresh, checkpoint = True, 0
                        self._verified_transfer(url, part, info, cancel, fresh=True)
                    _check_cancel(cancel)

                    def publish() -> None:
                        try:
                            self._replace(part, final, cancel)
                        except FileExistsError:
                            if not verified.is_verified(
                                final, info.size, info.sha256,
                                check_cancel=lambda: _check_cancel(cancel),
                            ):
                                raise
                            if not fresh:
                                self._file_op(part.unlink, cancel)

                    if fresh:
                        def rename(source: Path, target: Path) -> None:
                            self._file_op(lambda: os.rename(source, target), cancel, rename=True)

                        with verified.retire_part(shared_part, saved, rename=rename):
                            publish()
                    else:
                        publish()
                        self._remove_restart(part, cancel)
                    self.preferred = host
                    return
                except _TryMirror as exc:
                    moving |= part.exists() and part.stat().st_size > checkpoint
                    postponed.append(host)
                    cause = str(exc)
                except _HostUnavailable as exc:
                    if exc.reject_bytes and part.exists():
                        if checkpoint and not fresh:
                            with contextlib.ExitStack() as rollback:
                                offset = min(checkpoint, part.stat().st_size)
                                self._file_op(lambda: rollback.enter_context(verified.open_part(part, offset)), cancel)
                        else:
                            self._file_op(part.unlink, cancel)
                    cause = str(exc)
                    self.unavailable.add(host)
                finally:
                    self._mirror_at = float("inf")
            raise mm.HuggingFaceDownloadError(f"{cause}. Tried: {self._tried_names()}.")

    def _verified_transfer(self, url: str, part: Path, info: FileInfo,
                           cancel: threading.Event | None, *, fresh: bool) -> None:
        for restart in range(2):
            digest = (self._transfer(url, part, info, cancel, fresh=True) if fresh
                      else self._transfer(url, part, info, cancel))
            checking = time.monotonic()
            if (part.stat().st_size == info.size
                    and (digest or self._digest(part, cancel)) == info.sha256):
                return
            self._file_op(part.unlink, cancel)
            self._idle_until += time.monotonic() - checking
            if digest is not None or restart:
                raise _HostUnavailable("download does not match its pinned checksum")
            # A resumed prefix may be stale or damaged. Give the host a clean transfer.
