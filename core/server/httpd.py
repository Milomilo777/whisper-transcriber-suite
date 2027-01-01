"""Stdlib-only HTTP job server for Whisper Transcriber Suite.

A ``ThreadingHTTPServer`` plus a typed ``BaseHTTPRequestHandler`` that
exposes a tiny JSON API and one static page so people on a trusted LAN
transcribe through a browser instead of each installing the desktop app.

Routes
------
  GET  /                          -> the bundled static index.html
  GET  /api/health                -> {status, version, formats}
  GET  /api/formats               -> {formats}
  GET  /api/options               -> {formats, languages, diarization_available,
                                     backend_switchable}
  GET  /api/jobs                  -> {jobs: [{id, status, progress, paused,
                                     source, formats, created_at}, ...]}
  POST /api/jobs                  -> create a job (multipart upload OR
                                     JSON {"url", "formats", "language", and
                                     the advanced options}) -> {job_id}
  GET  /api/jobs/<id>             -> {status, progress, paused, error, outputs}
  GET  /api/jobs/<id>/outputs     -> {outputs: [{fmt, name}, ...]}
  GET  /api/jobs/<id>/result?fmt= -> stream the written output as download
  POST /api/jobs/<id>/cancel      -> flag the job for cancellation
  POST /api/jobs/<id>/pause       -> pause the running/queued job
  POST /api/jobs/<id>/resume      -> resume a paused job
  GET  /v1/models                 -> OpenAI-compatible model list
  POST /v1/audio/transcriptions   -> OpenAI-compatible transcription
                                     (multipart upload, synchronous response)

The ``/v1/...`` routes mirror OpenAI's real audio API closely enough that
Open-WebUI / LM Studio and the ``openai`` SDKs can point at this server as a
drop-in STT backend: multipart ``file`` + ``model``, optional ``language`` /
``response_format`` (json / text / srt / verbose_json / vtt), and the same
``{"text": ...}`` / verbose-JSON response shapes and ``{"error": {...}}``
error envelope. The existing optional token also accepts an OpenAI-style
``Authorization: Bearer <token>`` header. The request blocks until its job
finishes (the manager still runs one transcription at a time).

Per-job advanced options (vad / diarization / word-timestamps / demucs /
hallucination / chapters) are validated by the pure ``normalize_options``
seam and written into a per-job ``.whisperproject.json`` so the engine's
per-folder override mechanism applies them to THAT job only. ``clip_start`` /
``clip_end`` map onto the task's clip attributes. ``transcribe_backend`` is
intentionally NOT per-job switchable over the web (cloud engines upload audio
+ need keys; an alt-backend switch is a heavy server-global reload).

Design constraints honoured here:
  * No third-party deps — only the standard library.
  * Tk-free; imports nothing from ``app/``.
  * Route / query / multipart parsing live in small PURE helpers below so
    they can be unit-tested without binding a socket (mirroring how
    ``app/services`` exposes pure ``build_*`` seams).
  * Optional shared-secret auth via ``X-Auth-Token`` header or ``?token=``.
  * A hard max-upload-size cap enforced before any bytes are buffered.
  * Browser guards: JSON POSTs must say ``application/json`` (a cross-site
    form cannot) and other sites' subresource loads are refused; without a
    token, requests from another web origin are refused and only a Host
    that names this machine directly is served (a DNS-rebinding page sends
    its own domain name); with a token, a foreign origin must send it in a
    header (see ``_browser_guard_problem``).
"""
from __future__ import annotations

import hmac
import contextlib
import io
import ipaddress
import itertools
import json
import logging
import math
import os
import re
import select
import socket
import ssl
import sys
import threading
import time
import urllib.parse
from contextvars import ContextVar
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterator, NamedTuple

from core import __version__
from core.config import _PROJECT_KEY_RANGES
from core.segment_ops import cue_separator
from core.writers.base import unwrapped_text
from core.server.jobs import (
    STATUS_CANCELLED,
    STATUS_ERROR,
    STATUS_FINISHED,
    STATUS_QUEUED,
    Job,
    JobManager,
    QueueFull,
    redact_paths,
    read_output,
)
from core.language_prior import normalize_whisper_language
from core.server import auth_session, mcp
from core.server.auth_throttle import AuthThrottle
from core.writers import get_writer, supported_formats


def content_disposition_attachment(filename: str) -> str:
    """Build a latin-1-safe ``Content-Disposition: attachment`` header value.

    ``http.server`` encodes header values as latin-1, so a filename containing
    any non-ASCII character — e.g. the en-dash in the SMTV ``.docx`` template
    name ``"… –Transcription in English – Translation…"`` — raised
    ``UnicodeEncodeError`` mid-response and dropped the connection (the client
    saw ``RemoteDisconnected``), making that output un-downloadable over the
    LAN server. Emit an ASCII-only ``filename="..."`` fallback PLUS the RFC 6266
    ``filename*=UTF-8''<pct-encoded>`` form, so modern clients still receive the
    exact Unicode name while the header bytes stay pure ASCII.
    """
    name = (filename or "download").replace("\r", "").replace("\n", "")
    ascii_fallback = "".join(
        ch if 32 <= ord(ch) < 127 and ch != '"' else "_" for ch in name
    ) or "download"
    quoted = urllib.parse.quote(name, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{quoted}"

logger = logging.getLogger(__name__)

# What a client is told when the job folder cannot be created (disk full,
# read-only drive); the reason goes to the local log only.
_JOB_STORAGE_FAILED = "the server could not store the job; try again later"
_DISK_FULL = "the server's disk is full; free some space there and try again"


def _storage_error(exc: OSError, status: int, message: str) -> tuple[int, str]:
    """Status and text for a failed write: a full disk is 507, never the client's fault."""
    from core.model_manager import _is_disk_full

    if _is_disk_full(exc):
        return HTTPStatus.INSUFFICIENT_STORAGE, _DISK_FULL
    return status, message

_STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

# Hard ceiling regardless of config, so a typo in config can't open the
# door to an unbounded upload. The configured cap is min()'d against this.
_ABSOLUTE_MAX_UPLOAD_MB = 4096

# The leading window of a multipart body we read into RAM to locate the file
# part's header + the small text fields. A real form's headers + text fields
# are a few hundred bytes; 1 MiB is a generous ceiling that still keeps RAM
# bounded regardless of the (possibly multi-GB) file payload that follows.
_MULTIPART_HEADER_WINDOW = 1024 * 1024

# A bounded window read from the END of the temp file to find the closing
# boundary, so the file part's end offset is located without buffering the
# payload. The trailing boundary + any text parts after the file are small.
# Give text fields the same budget on either side of the media part.
_MULTIPART_TAIL_WINDOW = _MULTIPART_HEADER_WINDOW

# A dedicated, small cap for the JSON / URL control POST body, applied
# independently of the (large) multipart upload cap. A control request is a
# few hundred bytes; 1 MiB stops a tiny intended JSON call from being inflated
# to the multimedia upload cap (a memory-amplification DoS distinct from the
# upload path).
_MAX_JSON_BODY_BYTES = 1024 * 1024

# OpenAI-compatible route: the response formats this server can render.
# ``diarized_json`` is deliberately absent (the engine's diarization output is
# not wired to that shape); an unknown value gets a 400, matching the real
# API's own validation.
OPENAI_RESPONSE_FORMATS: tuple[str, ...] = (
    "json", "text", "srt", "verbose_json", "vtt",
)

# The synchronous OpenAI route polls its job for a terminal state at this
# cadence while the HTTP handler thread waits.
_OPENAI_POLL_INTERVAL_S = 0.1

# Socket timeout for every read / write on a client connection. Without it an
# idle or stalled client pins its handler thread forever. Generous, because a
# slow LAN upload still sends something well within a minute.
_HANDLER_TIMEOUT_S = 60.0

# The HTTPS handshake runs on the connection's own thread with this timeout,
# so a client that connects and never speaks TLS cannot hold anything up.
_TLS_HANDSHAKE_TIMEOUT_S = 10.0

# An early reject (401 / 403 / 404) still reads the declared body before it
# answers: most clients send the whole body before they read a reply, and
# closing on unread bytes resets the connection, so they would see a network
# error instead of "auth required". The read is bounded so an unauthenticated
# client cannot make the server swallow a multi-GB upload: never past the
# upload cap, at most _EARLY_REJECT_DRAIN_S in total, and it stops as soon
# as the client pauses for _EARLY_REJECT_IDLE_S (a client that only declared
# a huge Content-Length gets its answer at once).
_EARLY_REJECT_DRAIN_S = 10.0
_EARLY_REJECT_IDLE_S = 2.0

# Discarding a body we are about to refuse (413 for an over-cap upload or JSON
# body) has the same two bounds: a total deadline and an idle limit, so a
# client that declares a huge length and trickles one byte a second cannot pin
# a handler thread.
_DISCARD_TOTAL_S = 30.0
_DISCARD_IDLE_S = 5.0

# One thread serves each connection, so the number of live connections is
# capped: beyond it a new client gets a quick 503 (or, over TLS, a closed
# socket) instead of one more thread.
_MAX_CONNECTIONS = 64
# Connections that have not finished sending their request line and headers
# are "pending": a client that drips bytes (slowloris) holds a thread without
# having proven anything, not even a password. They get a small budget of
# their own, so they cannot take every slot: at most this many per client
# address, and three quarters of the slots in all. Beyond the per-address
# limit a new connection is refused with the same fast 503 as a full server.
# Beyond the global limit it is still served while handler slots are free, but
# it has only _OVERFLOW_HEADER_S seconds to send its header (an honest client
# needs milliseconds): drippers that fill the normal pending budget cannot
# lock everybody else out, and a dripper in the overflow is cut after seconds.
# When every handler slot is taken, a new connection EVICTS the oldest pending
# one (overflow first) instead of being refused, so a flood of slow
# unauthenticated clients cannot starve prompt ones. Connections that have
# sent a whole header are never evicted. An evicted connection keeps holding
# its slot until its handler thread has really ended, so the number of living
# handlers never exceeds the cap plus a small fixed number of evicted ones
# (a quarter of the cap); when that allowance is used, a new connection is
# refused with the fast 503 as before.
_MAX_PENDING_PER_HOST = 4
_OVERFLOW_HEADER_S = 2.0

# Synchronous /v1 requests hold a handler thread (and a slot) until their job
# ends, which can be hours behind a long queue. At most this many may wait at
# once (and never more than two thirds of the connection cap), so the web page,
# status polls and Cancel always find a free slot.
_MAX_SYNC_WAITS = 32

# A surplus connection is answered by a short-lived refuser thread (so the
# accept thread never blocks): it sends the 503, then reads and drops what the
# client is still uploading for at most this long / this many bytes, so the
# reply is not lost to a connection reset. At most _MAX_REFUSERS run at once;
# beyond that a surplus connection is simply closed.
_REFUSE_DRAIN_S = 2.0
_REFUSE_DRAIN_BYTES = 16 * 1024 * 1024
_REFUSE_IDLE_S = 0.3
_MAX_REFUSERS = 16

# Total-time budgets. The per-read socket timeout (_HANDLER_TIMEOUT_S) restarts
# with every received byte, so a client sending one byte every 50 s would hold
# a thread for ever. The handler's own reader (_DeadlineReader) therefore
# enforces a deadline for the phase it is in, inside every blocking read:
#   * waiting for a request line + its headers: _HEADER_TOTAL_S. This is also
#     how long an idle keep-alive connection is kept: a slot is held for the
#     whole connection, so an idle one must not sit on it for a minute;
#   * a small JSON body: _JSON_BODY_TOTAL_S;
#   * an upload body: progress based. Every 64 KB chunk that arrives extends the
#     deadline by _UPLOAD_STALL_S, so an honest slow uploader of a big file is
#     never cut, a trickle is (64 KB per 60 s is about 1 KB/s). Only as a
#     sanity bound, the whole upload may take at most its size at
#     _UPLOAD_SANITY_RATE_BPS (but not less than _UPLOAD_MIN_TOTAL_S and not
#     more than _UPLOAD_MAX_TOTAL_S).
_UPLOAD_TOO_SLOW_MSG = ("upload too slow: no data arrived in time, "
                        "or the whole upload took too long")
_HEADER_TOTAL_S = 15.0
_JSON_BODY_TOTAL_S = 60.0
_UPLOAD_STALL_S = 60.0
_UPLOAD_SANITY_RATE_BPS = 16 * 1024
_UPLOAD_MIN_TOTAL_S = 600.0
_UPLOAD_MAX_TOTAL_S = 6 * 3600.0
_UPLOAD_BLOCK = 64 * 1024
_CHUNK_LINE_LIMIT = 1024
_MAX_TRAILERS = 100
_CHUNK_CLOSE_S = 0.1

# Names that reach this computer directly although they are not IP literals,
# and that no website can point at it: localhost, and the name Docker gives
# the host to its containers (how Open WebUI in Docker reaches the server).
_DIRECT_HOST_NAMES = frozenset({"localhost", "host.docker.internal"})


# --- pure parsing helpers (unit-testable, no socket needed) ------------------

class Route(NamedTuple):
    """A parsed request line split into the pieces the handler dispatches on."""

    method: str
    # Logical route name, e.g. "root", "health", "formats", "jobs",
    # "job", "result", "cancel", or "unknown".
    name: str
    # Path-extracted job id for /api/jobs/<id>[/...] routes, else "".
    job_id: str
    query: dict[str, str]


def parse_route(method: str, raw_path: str) -> Route:
    """Map ``(method, path)`` onto a logical route without touching a socket.

    Unknown paths resolve to ``name="unknown"`` so the handler returns 404.
    Query values are flattened to their first occurrence (single-valued API).
    """
    try:
        split = urllib.parse.urlsplit(raw_path)
    except ValueError:
        # e.g. an absolute-form target with unbalanced IPv6 brackets
        # ("http://[::1"): urlsplit raises, the request is still answered.
        return Route(method.upper(), "unknown", "", {})
    path = split.path.rstrip("/") or "/"
    query = {k: (v[0] if v else "")
             for k, v in urllib.parse.parse_qs(split.query).items()}
    parts = [p for p in path.split("/") if p]

    m = method.upper()
    if path == "/" or path == "":
        return Route(m, "root", "", query)
    if parts == ["api", "health"]:
        return Route(m, "health", "", query)
    if parts == ["api", "formats"]:
        return Route(m, "formats", "", query)
    if parts == ["api", "options"]:
        return Route(m, "options", "", query)
    if len(parts) == 3 and parts[:2] == ["api", "speech"]:
        if (m == "GET" and parts[2] in ("read", "docs")) or (
                m == "POST" and parts[2] in ("start", "audio", "finish", "cancel")):
            return Route(m, "speech", parts[2], query)
    if parts == ["api", "jobs"]:
        # GET = list, POST = create — the handler dispatches on method.
        return Route(m, "jobs", "", query)
    if len(parts) == 3 and parts[0] == "api" and parts[1] == "jobs":
        return Route(m, "job", parts[2], query)
    if (len(parts) == 4 and parts[0] == "api" and parts[1] == "jobs"
            and parts[3] in ("result", "cancel", "pause", "resume",
                             "outputs")):
        return Route(m, parts[3], parts[2], query)
    if (len(parts) == 4 and parts[:2] == ["api", "language-models"]
            and parts[3] == "download"):
        # POST: fetch the model trained for this language (ADR 0018). The language code
        # travels in ``job_id``.
        return Route(m, "language_model_download", parts[2], query)
    if parts == ["mcp"]:
        return Route(m, "mcp", "", query)
    # OpenAI-compatible surface (see the module docstring). The real API
    # lives under /v1, so tools configured with a .../v1 base URL hit these.
    if parts == ["v1", "models"]:
        return Route(m, "openai_models", "", query)
    if parts == ["v1", "audio", "transcriptions"]:
        return Route(m, "openai_transcriptions", "", query)
    return Route(m, "unknown", "", query)


_THROTTLE_MESSAGE = ("too many wrong passwords from this address; "
                     "wait and try again")


def token_ok(expected: str, header_token: str | None,
             query_token: str | None) -> bool:
    """Auth gate. When no token is configured, every request passes.

    Otherwise the request must present the matching secret via the
    ``X-Auth-Token`` header OR the ``?token=`` query parameter. The compare
    is constant-time (``hmac.compare_digest``) so a remote client can't
    recover the token byte-by-byte via response-timing.
    """
    if not expected:
        return True
    # Compare as BYTES, not str: hmac.compare_digest raises TypeError on any
    # str operand carrying a non-ASCII code point. The candidate token is
    # fully attacker-controlled (?token= is percent-decoded by parse_qs, and
    # the X-Auth-Token header is latin-1-decoded by http.client), so a str
    # compare would let a remote client crash the handler with a non-ASCII
    # ?token=, and would lock out an operator who chose a non-Latin token.
    # Encoding both sides with the same codec preserves the constant-time
    # property for the realistic (matching) case.
    exp_b = expected.encode("utf-8")
    if header_token is not None:
        candidate = header_token.encode("utf-8", "ignore")
        # http.client reads header bytes as latin-1, so this gives back what
        # was sent: a client that wrote the password as UTF-8 (curl does). The
        # two readings differ in length, so at most one can be the password.
        try:
            wire = header_token.encode("latin-1")
        except UnicodeEncodeError:
            wire = candidate
        if len(wire) == len(exp_b):
            candidate = wire
        # Every decoded escape shrinks three bytes to one. Only one form can
        # match the password's byte length, even for a literal percent escape.
        if len(candidate) != len(exp_b) and b"%" in candidate:
            candidate = urllib.parse.unquote_to_bytes(candidate)
        if hmac.compare_digest(candidate, exp_b):
            return True
    return query_token is not None and hmac.compare_digest(
        query_token.encode("utf-8", "ignore"), exp_b)


# One ``key=value`` pair of a query string inside a logged request line. Like
# ``parse_qs``, only ``&`` separates pairs, so a value runs to the next ``&``
# or whitespace (``'`` and ``;`` belong to it). The key excludes ``?`` so a
# request line made of thousands of ``?`` cannot make the regex backtrack
# quadratically (every response line goes through it).
_QUERY_PAIR_RE = re.compile(r"([?&])([^=&?\s]+)=([^&\s]*)")


def redact_secrets(text: str) -> str:
    """Replace the value of every ``token`` query parameter in ``text``.

    The access token may travel as ``?token=`` (the page's download links
    carry it), and ``http.server`` logs the whole request line. The key is
    compared after percent-decoding because ``parse_qs`` decodes it too, so
    ``?%74oken=`` authenticates just like ``?token=``. Linear in the length
    of ``text``.
    """
    def _sub(m: re.Match[str]) -> str:
        if urllib.parse.unquote_plus(m.group(2)).strip().lower() == "token":
            return f"{m.group(1)}{m.group(2)}=[redacted]"
        return m.group(0)

    return _QUERY_PAIR_RE.sub(_sub, text)


def is_json_content_type(content_type: str | None) -> bool:
    """True for ``application/json`` (any parameters, any case).

    A cross-site HTML form or a CORS "simple" request can only send
    ``text/plain``, ``application/x-www-form-urlencoded`` or
    ``multipart/form-data`` without a preflight, so requiring the JSON type
    on JSON POSTs keeps another website from creating jobs.
    """
    if not content_type:
        return False
    return content_type.split(";", 1)[0].strip().lower() == "application/json"


def _split_host_port(value: str, default_port: int) -> tuple[str, int] | None:
    """Parse a ``Host`` value / origin netloc into ``(host, port)``.

    The host comes back lower-cased, without IPv6 brackets or a trailing dot.
    ``None`` for anything malformed (user info, a path, a bad port).
    """
    value = (value or "").strip()
    if not value:
        return None
    try:
        split = urllib.parse.urlsplit("//" + value)
        host = split.hostname
        port = split.port
    except ValueError:
        return None
    if (not host or split.username is not None or split.path
            or split.query or split.fragment):
        return None
    return host.rstrip("."), (port if port is not None else default_port)


def own_host_names() -> frozenset[str]:
    """This machine's names a browser may use to reach the server directly.

    The computer name and its ``.local`` (mDNS) form. ``getfqdn()`` is
    deliberately not used: it can block on a reverse DNS lookup.
    """
    try:
        name = socket.gethostname()
    except OSError:
        return frozenset()
    name = (name or "").strip().lower().rstrip(".")
    if not name:
        return frozenset()
    short = name.split(".", 1)[0]
    return frozenset({name, short, short + ".local"})


def host_allowed(host_header: str | None, own_names: frozenset[str]) -> bool:
    """DNS-rebinding guard: does ``Host`` name this machine directly?

    Accepted: any IP literal (a rebinding attack needs a DNS name the
    attacker controls), ``localhost``, ``host.docker.internal`` and this
    computer's own names. A missing ``Host`` is accepted too: browsers
    always send one, so its absence means a non-browser client.
    """
    if host_header is None:
        return True
    parsed = _split_host_port(host_header, 0)
    if parsed is None:
        return False
    name = parsed[0]
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    return name in _DIRECT_HOST_NAMES or name in own_names


def origin_allowed(origin: str | None, host_header: str | None, *,
                   https: bool) -> bool:
    """Cross-site guard: a browser request must come from the server itself.

    Browsers send ``Origin`` on every cross-origin request and on POSTs; a
    request without one comes from a non-browser client (curl, an SDK) or a
    plain same-origin navigation. With ``Origin`` present, its scheme must
    match the server's and its host and port must equal ``Host``.
    ``Origin: null`` (sandboxed frames, local files) is refused.
    """
    if origin is None:
        return True
    origin = origin.strip()
    if not origin or origin.lower() == "null":
        return False
    try:
        split = urllib.parse.urlsplit(origin)
    except ValueError:
        return False
    scheme = split.scheme.lower()
    if scheme not in ("http", "https") or (scheme == "https") != https:
        return False
    default_port = 443 if https else 80
    theirs = _split_host_port(split.netloc, default_port)
    ours = _split_host_port(host_header or "", default_port)
    return theirs is not None and ours is not None and theirs == ours


def parse_multipart_filename(content_type: str | None) -> str:
    """Pull the multipart boundary's significance out of a Content-Type.

    Returns the boundary string for a multipart/form-data body, or "" when
    the content type is not multipart. Kept tiny + pure so the handler's
    decision ("is this an upload or a JSON body?") is testable.
    """
    if not content_type:
        return ""
    ctype = content_type.lower()
    if not ctype.startswith("multipart/form-data"):
        return ""
    for part in content_type.split(";"):
        part = part.strip()
        if part.lower().startswith("boundary="):
            return part[len("boundary="):].strip('"')
    return ""


_TIMESTAMP_FIELD = "timestamp_granularities[]"


class _UploadFields(dict[str, str]):
    def __init__(self) -> None:
        super().__init__()
        self.timestamps: set[str] = set()

    def add(self, name: str, value: str) -> None:
        if name == _TIMESTAMP_FIELD:
            # Keep one invalid marker even if later values are valid.
            self.timestamps.add(value if value in ("segment", "word") else "")
        else:
            self[name] = value


def extract_upload(body: bytes, boundary: str) -> tuple[str, bytes,
                                                        _UploadFields]:
    """Parse a multipart/form-data body into ``(filename, file_bytes, fields)``.

    A deliberately small parser for exactly the shape this server's own
    page sends: one ``file`` part plus optional plain ``formats`` /
    ``language`` text fields. Returns ``("", b"", fields)`` when no file
    part is present. Pure (no I/O) so it is unit-testable.
    """
    if not boundary:
        return "", b"", _UploadFields()
    delim = b"--" + boundary.encode("latin-1")
    fields = _UploadFields()
    filename = ""
    file_bytes = b""
    for chunk in body.split(delim):
        if not chunk or chunk in (b"--\r\n", b"--", b"\r\n"):
            continue
        # Strip a single leading CRLF that follows the boundary line.
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        head_end = chunk.find(b"\r\n\r\n")
        if head_end == -1:
            continue
        raw_headers = _decode_part_headers(chunk[:head_end])
        value = chunk[head_end + 4:]
        # Trailing CRLF before the next boundary.
        if value.endswith(b"\r\n"):
            value = value[:-2]
        name = _header_param(raw_headers, "name")
        fname = _header_param(raw_headers, "filename")
        if fname:
            filename = fname
            file_bytes = value
        elif name:
            fields.add(name, value.decode("utf-8", "replace"))
    return filename, file_bytes, fields


class _UploadParts(NamedTuple):
    """Result of locating the parts in a multipart temp file (no payload copy).

    ``filename`` / ``file_start`` / ``file_end`` describe the byte range of the
    single ``file`` part's body inside the temp file (``file_start == -1`` when
    there is no file part). ``fields`` holds the small plain text parts.
    """

    filename: str
    file_start: int
    file_end: int
    fields: _UploadFields


class _UploadError(Exception):
    """A multipart receive failure, carrying the HTTP status to reply with.

    Raised by :meth:`JobRequestHandler._receive_upload` so its two callers
    (the JSON job API and the OpenAI-compatible route) can each render the
    failure in their own error envelope.
    """

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class _StreamedUpload(NamedTuple):
    """A multipart body streamed to a temp file, with its file part located.

    ``tmp_path`` is owned by the caller, which must delete it. The file part
    body lives at ``[file_start, file_end)`` inside that temp file.
    """

    tmp_path: str
    filename: str
    file_start: int
    file_end: int
    fields: _UploadFields


def _boundary_line(marker: bytes, *, partial: bool = False, tail: bool = False) -> re.Pattern[bytes]:
    # Only a closing delimiter can end at EOF, never at a partial window edge.
    closing_end = rb"\r\n" if partial else rb"(?:\r\n|\Z)"
    prefix = rb"\r\n" if tail else rb"(?:\A|\r\n)"
    return re.compile(prefix + re.escape(marker)
                      + rb"(?:(--)[ \t]*" + closing_end + rb"|[ \t]*\r\n)")


def scan_multipart_file(data: bytes, boundary: str, *, partial: bool = False) -> _UploadParts:
    """Locate the ``file`` part's byte RANGE + text fields without copying it.

    A streaming-friendly companion to :func:`extract_upload`: instead of
    returning the file bytes (a second large allocation), it returns the
    ``[file_start, file_end)`` offsets of the file part's body within ``data``
    so the caller can copy that slice straight from the temp file to disk in
    fixed-size chunks. Text fields (small) are still decoded eagerly. Pure (no
    I/O) so it is unit-testable; the live path feeds it only the leading window
    of the temp file (large file payloads are never materialised in RAM).
    When that window ends before the request body does, ``partial`` omits any text
    field whose closing delimiter has not been read yet.
    """
    if not boundary:
        return _UploadParts("", -1, -1, _UploadFields())
    try:
        delim_base = b"--" + boundary.encode("latin-1")
    except UnicodeEncodeError:
        delim_base = b"--" + boundary.encode("utf-8", "replace")
    line = _boundary_line(delim_base, partial=partial)
    fields = _UploadFields()
    filename = ""
    file_start = -1
    file_end = -1
    match = line.search(data)
    while match and not match[1]:
        seg_start = match.end()
        head_delim = b"\r\n\r\n"
        head_end = data.find(head_delim, seg_start)
        if head_end == -1:
            break

        raw_headers = _decode_part_headers(data[seg_start:head_end])
        body_start = head_end + len(head_delim)

        match = line.search(data, body_start)
        body_end = match.start() if match else len(data)

        name = _header_param(raw_headers, "name")
        fname = _header_param(raw_headers, "filename")
        if fname:
            filename = fname
            file_start = body_start
            file_end = body_end
        elif name and (match or not partial):
            fields.add(name, data[body_start:body_end].decode("utf-8", "replace"))

    return _UploadParts(filename, file_start, file_end, fields)


def _decode_part_headers(raw: bytes) -> str:
    """Decode a multipart part's header block: UTF-8 first, latin-1 fallback.

    Browsers send the raw UTF-8 bytes of a file name in
    ``filename="..."``; reading them as latin-1 turned a non-English name
    into mojibake. Bytes that are not valid UTF-8 (an old client) still
    decode, as latin-1, instead of failing the upload.
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", "replace")


# One ``; key=value`` of a header: a quoted value is consumed whole, so a ";" or
# "name=" inside a file name is never read as a parameter of its own.
_HEADER_PARAM_RE = re.compile(r';[ \t]*([^\s;=]+)=("[^"]*"|[^;]*)')


def _header_param(raw_headers: str, key: str) -> str:
    """The ``key`` parameter of a part's Content-Disposition, quoted or not.

    .NET clients write ``name=file; filename=a.wav``, and put a non-English
    name as an encoded word in ``filename`` and readably in ``filename*``.
    """
    for line in raw_headers.split("\r\n"):
        header, _, rest = line.partition(":")
        if header.strip().lower() != "content-disposition":
            continue
        params: dict[str, str] = {}
        for name, value in _HEADER_PARAM_RE.findall(rest):
            quoted = len(value) > 1 and value[0] == value[-1] == '"'
            params.setdefault(name.lower(), value[1:-1] if quoted else value.strip())
        charset, _, encoded = params.get(f"{key}*", "").partition("''")
        if encoded and charset.lower() == "utf-8":
            return urllib.parse.unquote(encoded)
        return params.get(key, "")
    return ""


def normalize_formats(raw: Any) -> list[str]:
    """Coerce a formats value (list, CSV string, or None) to known formats.

    Drops unknown names; falls back to ``["srt"]`` when nothing valid is
    left so a job always has at least one output to write.
    """
    available = set(supported_formats())
    items: list[str]
    if isinstance(raw, str):
        items = [p.strip() for p in raw.split(",")]
    elif isinstance(raw, (list, tuple)):
        items = [str(p).strip() for p in raw]
    else:
        items = []
    out = [p.lower() for p in items if p and p.lower() in available]
    # Preserve order, de-dupe.
    seen: set[str] = set()
    deduped = [p for p in out if not (p in seen or seen.add(p))]
    return deduped or ["srt"]


# Curated language whitelist for the web UI, mirroring the desktop's
# language list (app.domain.languages.SUBTITLE_LANGUAGES) but expressed as
# the ISO codes Whisper accepts directly (core.transcriber._normalize_language
# would otherwise strip BCP-47 region/script suffixes). ``""`` = auto-detect.
# core stays Tk-free, so this is duplicated here rather than imported from app/.
WEB_LANGUAGE_CODES: tuple[str, ...] = (
    "", "en", "ar", "bn", "zh", "cs", "da", "nl", "fi", "fr", "de", "el", "he",
    "hi", "hu", "id", "it", "ja", "kn", "ko", "mr", "no", "fa", "pl", "pt", "ro",
    "ru", "sk", "es", "sv", "ta", "te", "th", "tr", "uk", "vi",
)


def normalize_language(raw: Any) -> str:
    """Coerce a language hint to a code Whisper accepts, or "" (auto-detect).

    Any of the engine's languages counts, not only those the web page lists:
    an API client that says ``ur`` must not get auto-detect instead. A
    BCP-47 suffix is dropped (``en-US`` -> ``en``); unknown / blank values
    return "" so the job auto-detects rather than failing. Pure + testable.
    """
    if not isinstance(raw, str):
        return ""
    if running_backend() == "kirinki":
        from core.language_models import kirinki_language
        return kirinki_language(raw.strip())
    if running_backend() == "tinyasr":
        from core.language_models import tiny_language

        return tiny_language(raw.strip())  # its own list: no traditional Chinese, but Kyrgyz
    return normalize_whisper_language(raw.strip()) or ""


# Stdio admits jobs against the saved settings for the next run. Never
# change an in-flight engine's config while serving a new request.
_pending_engine: ContextVar[dict[str, Any] | None] = ContextVar("pending_engine", default=None)


@contextlib.contextmanager
def submission_engine(settings: dict[str, Any] | None) -> Iterator[None]:
    token = _pending_engine.set(settings)
    try:
        yield
    finally:
        _pending_engine.reset(token)


def _engine_config() -> dict[str, Any]:
    pending = _pending_engine.get()
    if pending is not None:
        return pending
    from core import transcriber
    return transcriber.config


def running_backend() -> str:
    """The engine serving this queue, independent of later desktop edits."""
    from core.backends.availability import normalise_engine

    return normalise_engine(_engine_config().get("transcribe_backend"))


def english_only_problem(language: str) -> str | None:
    """A client-facing message when the server's model cannot do ``language``.

    An English-only Whisper model (``tiny.en``, ``small.en``, ...) turns speech
    in any other language into made-up English text without an error, so a
    request that names another language is refused up front. Auto-detect
    (``""``) and ``"en"`` pass: English media is what such a model is for, and
    a request that names no language is the normal shape of an OpenAI client.
    Only the Faster-Whisper engine uses this model catalog; any other engine,
    a custom model or a failed lookup returns ``None`` (never blocks).
    """
    if running_backend() == "kirinki":
        from core.language_models import kirinki_language
        if not kirinki_language(language):
            return "Kirinki · Feanor Labs requires a supported language. Select a language or switch engines."
        return None
    if not language or language == "en":
        return None
    models = _english_only_model()
    if models is None:
        return None
    slug, alt = models
    return (
        f"The server's Whisper model '{slug}' understands English only, so it "
        f"cannot transcribe language '{language}'. Send language=en, or ask "
        f"the server's operator to switch to a multilingual model such as "
        f"'{alt}'."
    )


def _english_only_model() -> tuple[str, str] | None:
    """Share the admission decision with the browser's language picker."""
    try:
        from core.backends.availability import normalise_engine
        from core.model_manager import (
            DEFAULT_MODEL_SLUG,
            is_english_only,
            multilingual_counterpart,
        )

        cfg = _engine_config()
        if normalise_engine(cfg.get("transcribe_backend")) != "faster_whisper":
            return None
        slug = str(cfg.get("whisper_model") or DEFAULT_MODEL_SLUG).strip()
        if is_english_only(cfg, slug) is not True:
            return None
        return slug, multilingual_counterpart(cfg, slug)
    except Exception:  # noqa: BLE001 - a guard must never block a request
        logger.debug("server: English-only model check failed", exc_info=True)
        return None


def _server_engine_is_faster_whisper() -> bool:
    """True when the server transcribes with the Faster-Whisper engine (or the check fails)."""
    try:
        from core.backends.availability import normalise_engine

        return normalise_engine(_engine_config().get("transcribe_backend")) == "faster_whisper"
    except Exception:  # noqa: BLE001 - a guard must never block a request
        logger.debug("server: engine check failed", exc_info=True)
        return True


def parse_second_language(raw: Any, language: str) -> tuple[str, str | None]:
    """Validate the optional second language of mixed-language audio.

    Returns ``(language2, problem)``: ``("", None)`` when no second language
    was sent (a one-language job), the code and ``None`` when the pair can be
    used, else ``("", message)`` with a client-facing reason. A value that is
    sent but not a known code is refused rather than silently dropped, so the
    user never gets a one-language transcript they did not ask for.
    """
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return "", None
    language2 = normalize_language(text)
    if not language2:
        return "", f"Unknown second language '{text[:20]}'."
    if not language:
        return "", ("Mixed-language audio needs the first language picked "
                    "(not Auto-detect).")
    if language2 == language:
        return "", "Mixed-language audio needs two different languages."
    if not _server_engine_is_faster_whisper():
        return "", ("Mixed-language audio works with the faster-whisper engine "
                    "only; this server uses another engine.")
    problem = english_only_problem(language2)
    if problem:
        return "", problem
    return language2, None


def job_language_model(language: str, language2: str = "") -> tuple[str, str]:
    """``(model id, name)`` of the installed language model a job runs on, or ``("", "")``.

    ADR 0016: decided once, at submission, from the server's current engine; never downloads.
    """
    try:
        from core import language_models as lm

        row = lm.web_job_model(_engine_config(), language, language2)
    except Exception:  # noqa: BLE001 - the choice must never block a request
        logger.debug("server: language model choice failed", exc_info=True)
        return "", ""
    return (row.model, row.name) if row is not None else ("", "")


def language_model_notes() -> dict[str, dict[str, Any]]:
    """For ``/api/options``: per language with a model trained for it (ADR 0016, 0018).

    ``ready``: jobs in that language use it here. ``state``: "ready"; "missing" (the page may
    ask this computer to download it, ``size_gb``); "downloading" (``percent`` when known);
    "failed" (``message`` says why; the page may ask again); "other_engine" (this computer runs
    an engine that does not use language models, so a download would not help).
    """
    try:
        from core import language_model_fetch as fetch
        from core import language_models as lm
        from core import transcriber as _trans

        cfg = _trans.config
        whisper_server = (str(cfg.get("transcribe_backend") or lm.ENGINE_WHISPER).strip().lower()
                          == lm.ENGINE_WHISPER)
        notes: dict[str, dict[str, Any]] = {}
        current = lm.active(cfg)
        for code, primary in lm.primary_models().items():
            if code not in WEB_LANGUAGE_CODES:
                continue
            row = current if current and current.language == code else primary
            ready = current == row or lm.web_job_model(cfg, code) is not None
            if not ready and not lm.can_offer(row):
                continue
            note: dict[str, Any] = {"name": row.name, "ready": bool(ready),
                                    "size_gb": round(row.size_gb, 1)}
            progress = fetch.status(code)
            if ready:
                note["state"] = "ready"
            elif progress and progress.get("state") in ("downloading", "failed"):
                note["state"] = progress["state"]
                note["percent"] = progress.get("percent")
                note["message"] = redact_paths(str(progress.get("message") or ""))
            elif not whisper_server:
                note["state"] = "other_engine"
            else:
                note["state"] = "missing"
            notes[code] = note
        return notes
    except Exception:  # noqa: BLE001
        logger.debug("server: language model notes failed", exc_info=True)
        return {}


def _server_word_timestamps_default() -> bool:
    from core.config import effective_word_timestamps, load_config

    return effective_word_timestamps(load_config(fetch_online=False))


# Per-job options the web may set. Each entry is (key, kind) where kind drives
# the coercion in normalize_options. These mirror the desktop Advanced dialog /
# Transcribe-tab keys and are written into the per-job .whisperproject.json so
# the engine's per-folder override mechanism applies them to THAT job only.
#
# ``transcribe_backend`` is deliberately ABSENT: switching backend per job can
# trigger an alt-backend (re)load (a heavy, server-global side effect) and the
# cloud backends upload audio to third parties + need keys. Backend stays a
# server-level setting. ``clip_start`` / ``clip_end`` are handled separately
# (they map onto the _ServerTask attributes, not the override file).
_OPTION_SPEC: tuple[tuple[str, str], ...] = (
    ("vad_enabled", "bool"),
    ("vad_threshold", "float01"),
    ("vad_min_silence_ms", "int_nonneg"),
    ("word_timestamps", "bool"),
    ("diarization_enabled", "bool"),
    ("diarization_num_speakers", "int_speakers"),
    ("demucs_enabled", "bool"),
    ("hallucination_detect_enabled", "bool"),
    ("auto_chapters_enabled", "bool"),
)


def _coerce_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off", ""):
            return False
    return None


def _coerce_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _coerce_int(value: Any) -> int | None:
    f = _coerce_float(value)
    # Reject non-finite floats. A client int option of 'inf' / 'nan' /
    # '1e400' parses to inf/nan here, and int(inf) raises OverflowError while
    # int(nan) raises ValueError — unhandled in the POST handler, that drops
    # the connection (RemoteDisconnected) instead of a clean 400. Returning
    # None lets normalize_options skip the option cleanly, mirroring the
    # float01 clamp that already neutralises inf/nan.
    if f is None or not math.isfinite(f):
        return None
    return int(f)


def _clamp_int(key: str, number: int) -> int:
    """Clamp ``number`` into the range the project-file loader accepts.

    ``core.config`` drops a ``.whisperproject.json`` value outside
    ``_PROJECT_KEY_RANGES``, which would silently turn a too-large web option
    into "not set"; clamping keeps the request's intent at the nearest valid
    value.
    """
    low, high = _PROJECT_KEY_RANGES.get(key, (number, number))
    clamped = int(max(low, min(high, number)))
    if clamped != number:
        logger.info("server: option %s=%d is outside %d..%d; using %d",
                    key, number, low, high, clamped)
    return clamped


def normalize_options(raw: Any) -> dict[str, Any]:
    """Whitelist + type-coerce a raw options blob into a validated dict.

    PURE (no I/O). Whitelists exactly the keys in :data:`_OPTION_SPEC`,
    coerces each to the right type, drops unknown keys and any value that
    can't be coerced. The result is shaped to overlay DEFAULT_CONFIG, so
    writing it into a per-job ``.whisperproject.json`` passes
    ``core.config._validate_overrides`` cleanly. Mirrors the existing
    ``normalize_formats`` / ``parse_*`` seams so it is unit-testable without
    a socket.
    """
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key, kind in _OPTION_SPEC:
        if key not in raw:
            continue
        value = raw[key]
        if kind == "bool":
            coerced: Any = _coerce_bool(value)
        elif kind == "float01":
            f = _coerce_float(value)
            # A non-finite value is not a threshold: NaN would survive this
            # clamp whole (min(1.0, nan) is 1.0 because NaN compares False)
            # and silently pick the most aggressive setting. Drop it, the way
            # _coerce_int drops non-finite int options.
            coerced = (None if f is None or not math.isfinite(f)
                       else max(0.0, min(1.0, f)))
        elif kind == "int_nonneg":
            i = _coerce_int(value)
            coerced = None if i is None else _clamp_int(key, max(0, i))
        elif kind == "int_speakers":
            # -1 = auto-cluster (the engine's sentinel); otherwise >= 1.
            i = _coerce_int(value)
            if i is None:
                coerced = None
            else:
                coerced = -1 if i < 1 else _clamp_int(key, i)
        else:  # pragma: no cover - guarded by the static spec
            coerced = None
        if coerced is not None:
            out[key] = coerced
    return out


def parse_clip(raw_start: Any, raw_end: Any) -> tuple[float | None, float | None]:
    """Validate a clip window into ``(clip_start, clip_end)`` seconds.

    Either may be ``None`` (omit that bound). A non-positive start is treated
    as no start; an end at/<= the start is dropped (no valid window). Pure.
    """
    start = _coerce_float(raw_start)
    end = _coerce_float(raw_end)
    # JSON allows NaN / Infinity / 1e999; neither is a time. Treated like a
    # missing bound.
    if start is not None and not math.isfinite(start):
        start = None
    if end is not None and not math.isfinite(end):
        end = None
    if start is not None and start <= 0.0:
        start = None
    if end is not None and end <= 0.0:
        end = None
    if start is not None and end is not None and end <= start:
        end = None
    return start, end


# --- OpenAI-compatible response helpers (pure, unit-testable) ----------------

def openai_error_payload(
    message: str,
    *,
    err_type: str = "invalid_request_error",
    param: str | None = None,
    code: str | None = None,
) -> dict[str, Any]:
    """The ``{"error": {message, type, param, code}}`` envelope OpenAI
    clients (and the official SDKs) parse on a failed request."""
    return {
        "error": {
            "message": message,
            "type": err_type,
            "param": param,
            "code": code,
        },
    }


def openai_full_text(segments: list[dict[str, Any]], language: str = "") -> str:
    """The concatenated transcript text the ``json`` / ``text`` responses use."""
    parts: list[str] = []
    previous = ""
    space_after = False
    for seg in segments:
        raw = unwrapped_text(seg)
        text = raw.strip()
        if not text:
            continue
        if previous:
            if space_after or seg.get("space_before") is True or previous[-1].isspace() or raw[0].isspace():
                parts.append(" ")
            else:
                parts.append(cue_separator(previous, text, seg.get("language") or language,
                                           continuation=seg.get("hangul_continuation")))
        parts.append(text)
        previous = raw
        space_after = seg.get("space_after") is True
    return "".join(parts)


def openai_verbose_segments(
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Map our segment dicts onto OpenAI's ``TranscriptionSegment`` shape.

    Every field the SDK type declares is present. Our engine does not expose
    per-segment logprobs / token ids, so those fields carry neutral values
    (0.0 / empty list) rather than being omitted — a client that types the
    response with the official SDK requires the keys to exist.
    """
    out: list[dict[str, Any]] = []
    for index, seg in enumerate(segments):
        start = _coerce_float(seg.get("start"))
        end = _coerce_float(seg.get("end"))
        start = start if start is not None else 0.0
        end = end if end is not None else start
        out.append({
            "id": index,
            # whisper's own seek unit is a 10 ms frame; centiseconds keeps
            # the field in the same spirit for consumers that display it.
            "seek": int(round(start * 100)),
            "start": start,
            "end": end,
            "text": str(seg.get("text") or ""),
            "tokens": [],
            "temperature": 0.0,
            "avg_logprob": 0.0,
            "compression_ratio": 0.0,
            "no_speech_prob": 0.0,
        })
    return out


def openai_verbose_words(
    segments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Flatten per-segment ``words`` onto OpenAI's ``TranscriptionWord`` shape."""
    words: list[dict[str, Any]] = []
    for seg in segments:
        for word in seg.get("words") or []:
            if not isinstance(word, dict):
                continue
            start = _coerce_float(word.get("start"))
            end = _coerce_float(word.get("end"))
            start = start if start is not None else 0.0
            end = end if end is not None else start
            words.append({
                "word": str(word.get("word") or ""),
                "start": start,
                "end": end,
            })
    return words


def build_openai_verbose_json(
    segments: list[dict[str, Any]], *, language: str = "",
    timestamps: set[str] | None = None,
) -> dict[str, Any]:
    """Build the ``verbose_json`` response from our segment list.

    ``language`` is the engine's detected ISO code (e.g. ``en``); the real
    API returns an English name (e.g. ``english``), but the field is free
    text and a code is the honest value this server actually knows.
    """
    duration = 0.0
    for seg in segments:
        end = _coerce_float(seg.get("end"))
        if end is not None and end > duration:
            duration = end
    payload: dict[str, Any] = {
        "task": "transcribe",
        "language": language,
        "duration": duration,
        "text": openai_full_text(segments, language),
    }
    if not timestamps or "segment" in timestamps:
        payload["segments"] = openai_verbose_segments(segments)
    payload["usage"] = {"type": "duration", "seconds": int(round(duration))}
    if not timestamps or "word" in timestamps:
        words = openai_verbose_words(segments)
        if words or timestamps:
            payload["words"] = words
    return payload


# --- the HTTP server ---------------------------------------------------------

class _ClientGone(Exception):
    """The client closed its connection while a synchronous request waited."""


class _BudgetExceeded(TimeoutError):
    """A read ran past the time budget of its phase."""


# How soon a waiting read notices that its connection was evicted (Windows).
_EVICTION_CHECK_S = 0.5


class _DeadlineReader(io.RawIOBase):
    """Raw socket reader whose reads stop at a deadline set by the handler.

    A socket timeout restarts with every byte, so it cannot stop a client that
    trickles data, and shutting the socket down from another thread does not
    wake a read that waits in ``select`` on Windows. The deadline is therefore
    enforced by the reading thread itself: each read waits at most until the
    deadline (or the socket's own timeout, whichever is shorter) and raises
    :class:`_BudgetExceeded` when it has passed. ``deadline`` is a
    ``time.monotonic()`` value, or ``None`` for no budget.
    """

    def __init__(self, sock: Any) -> None:
        super().__init__()
        self._sock = sock
        self.deadline: float | None = None
        # Set by the handler: has the server evicted this connection?
        self.evicted: Callable[[], bool] | None = None
        # Ask evicted() on every system, also where shutdown() wakes a read.
        self.watched = False

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        sock = self._sock
        deadline = self.deadline
        current = sock.gettimeout()
        changed = False
        # True when the deadline, not the socket's own timeout, ends this read.
        deadline_binds = False
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _BudgetExceeded("time budget used up")
            deadline_binds = current is None or remaining <= current
            want = remaining if deadline_binds else current
            if want != current:
                sock.settimeout(want)
                changed = True
        try:
            if os.name == "nt" or self.watched:
                self._wait_unless_evicted()
            return sock.recv_into(buffer)
        except _BudgetExceeded:
            raise
        except TimeoutError:
            # The socket's timer can fire a little before time.monotonic()
            # reaches the deadline (coarse clocks, select rounding), so a
            # timeout of our own making must not depend on re-reading it.
            if deadline is not None and (
                    deadline_binds or time.monotonic() >= deadline):
                raise _BudgetExceeded("time budget used up") from None
            raise
        finally:
            if changed:
                try:
                    sock.settimeout(current)
                except OSError:
                    pass  # the socket was closed under us

    def _wait_unless_evicted(self) -> None:
        """Wait for data in short slices. shutdown() from another thread does
        not wake a waiting read on Windows, so an evicted connection would keep
        its slot until its own time limit."""
        sock = self._sock
        if self.evicted is None or (isinstance(sock, ssl.SSLSocket) and sock.pending()):
            return
        limit = sock.gettimeout()
        end = None if limit is None else time.monotonic() + limit
        while True:
            wait = _EVICTION_CHECK_S
            if end is not None:
                wait = min(wait, max(0.0, end - time.monotonic()))
            if select.select([sock], [], [], wait)[0]:
                return
            if self.evicted():
                raise _BudgetExceeded("connection evicted")
            if end is not None and time.monotonic() >= end:
                raise TimeoutError("timed out")


class JobHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying the shared JobManager + auth token."""

    daemon_threads = True
    # POSIX: SO_REUSEADDR only lets a restart rebind past TIME_WAIT. Windows:
    # it lets a SECOND socket bind a port that is already listening, so two
    # servers would share it silently. There a plain bind already rebinds past
    # TIME_WAIT, and server_bind() asks for an exclusive one (the same split
    # as the standard library's socket.create_server).
    allow_reuse_address = os.name != "nt"

    def __init__(self, server_address: tuple[str, int],
                 manager: JobManager, *, token: str = "",
                 max_upload_mb: int = 512,
                 ssl_context: ssl.SSLContext | None = None,
                 max_connections: int = _MAX_CONNECTIONS,
                 max_sync_waits: int | None = None,
                 max_pending: int | None = None,
                 max_pending_per_host: int = _MAX_PENDING_PER_HOST) -> None:
        if server_address[0] and ":" in server_address[0]:
            self.address_family = socket.AF_INET6
        self.manager = manager
        from .speech import Receiver
        self.speech = Receiver(manager)
        self.token = token
        # Slows down repeated wrong access passwords per client address.
        self.auth_throttle = AuthThrottle()
        # URL-token guesses have an independent allowance, so they cannot
        # consume the header-token channel's comparison budget.
        self.navigation_auth_throttle = AuthThrottle()
        # Signs the session cookies of clients that already logged in (they
        # are then independent of the per-address failure counts).
        self.session_key = os.urandom(32)
        self.max_upload_bytes = (
            min(max(1, max_upload_mb), _ABSOLUTE_MAX_UPLOAD_MB) * 1024 * 1024
        )
        # TLS is applied per connection in finish_request(), on that
        # connection's own thread: wrapping the listening socket ran every
        # handshake inside accept() on the single serve thread, with no
        # timeout, so one idle TCP connection froze the whole server.
        self.ssl_context = ssl_context
        self.speech_access: Any = None
        self.lan_pin = getattr(ssl_context, "lan_pin", "")
        self.own_names = own_host_names()
        self._max_connections = max(1, max_connections)
        self._max_pending = max(1, max_pending if max_pending is not None
                                else self._max_connections * 3 // 4)
        self._max_pending_per_host = max(1, max_pending_per_host)
        # connection -> (client host, overflow?, accepted at, socket)
        self._pending: dict[tuple[Any, ...],
                            tuple[str, bool, float, Any]] = {}
        # Keys of evicted connections whose thread has not ended yet; they
        # still count in ``_active`` until it has.
        self._evicted: set[tuple[Any, ...]] = set()
        self._pending_normal = 0
        self._pending_hosts: dict[str, int] = {}
        if max_sync_waits is None:
            max_sync_waits = min(_MAX_SYNC_WAITS,
                                 max(1, self._max_connections * 2 // 3))
        self._max_sync_waits = max(1, max_sync_waits)
        self._sync_waiting = 0
        self._refuser_slots = threading.BoundedSemaphore(_MAX_REFUSERS)
        self._active = 0
        self._active_lock = threading.Lock()
        self._last_busy_log = float("-inf")
        super().__init__(server_address, JobRequestHandler)

    def active_connections(self) -> int:
        """How many connections currently hold a handler thread."""
        with self._active_lock:
            return self._active

    def server_close(self) -> None:
        self.speech.shutdown()
        super().server_close()

    def sync_wait_full(self) -> bool:
        """True when no more synchronous requests may wait for their job."""
        with self._active_lock:
            return self._sync_waiting >= self._max_sync_waits

    def take_sync_wait(self) -> bool:
        with self._active_lock:
            if self._sync_waiting >= self._max_sync_waits:
                return False
            self._sync_waiting += 1
            return True

    def release_sync_wait(self) -> None:
        with self._active_lock:
            self._sync_waiting -= 1

    def crowded(self) -> bool:
        """True when three quarters of the connection slots are in use.

        Then every reply ends its connection (``Connection: close``): a
        keep-alive client would otherwise sit on a slot between requests.
        """
        return self.active_connections() >= max(
            2, self._max_connections * 3 // 4)

    def verify_request(self, request: Any, client_address: Any) -> bool:
        if self.speech_access is not None:
            from core.lan_pair import private
            return private(client_address[0])
        return super().verify_request(request, client_address)

    def process_request(self, request: Any, client_address: Any) -> None:
        """Start a handler thread, unless too many connections are open.

        Runs on the single accept thread, so the refusal must never block.
        """
        victim = self._take_pending(request, client_address)
        if victim is False:
            self._refuse_busy(request, client_address)
            return
        if victim is not None:
            try:  # wakes the evicted connection's thread, which then ends
                victim.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.release_pending(client_address)
            self._release_slot(client_address)
            raise

    def _take_pending(self, request: Any, client_address: Any) -> Any:
        """Take a slot and count the connection as pending (no complete
        request yet).

        Returns False when it must be refused, else None, or the socket of the
        pending connection that was evicted to make room (its slot is given
        back here; the caller shuts the socket down).
        """
        host = str(client_address[0]) if client_address else "?"
        key = tuple(client_address) if client_address else ()
        victim_sock = None
        with self._active_lock:
            host_full = (self._pending_hosts.get(host, 0)
                         >= self._max_pending_per_host)
            if host_full or self._active >= self._max_connections:
                # Make room by replacing a stalled pending connection: this
                # address's oldest when the address is at its own limit
                # (a shared NAT must not lock itself out), else the oldest.
                if len(self._evicted) >= max(1, self._max_connections // 4):
                    return False
                victim = self._oldest_pending_locked(
                    host if host_full else None)
                if victim is None:
                    return False
                victim_sock = self._pending[victim][3]
                self._drop_pending_locked(victim)
                self._evicted.add(victim)  # its slot stays held until it ends
            overflow = self._pending_normal >= self._max_pending
            if not overflow:
                self._pending_normal += 1
            self._pending[key] = (host, overflow, time.monotonic(), request)
            self._pending_hosts[host] = self._pending_hosts.get(host, 0) + 1
            self._active += 1
            return victim_sock

    def hold_as_pending(self, client_address: Any, sock: Any) -> bool:
        """Count a connection whose request is being refused as pending again,
        so it can be evicted like a stalled one. False (not counted) when its
        address already has its share."""
        host = str(client_address[0]) if client_address else "?"
        key = tuple(client_address) if client_address else ()
        with self._active_lock:
            if self._pending_hosts.get(host, 0) >= self._max_pending_per_host:
                return False
            overflow = self._pending_normal >= self._max_pending
            if not overflow:
                self._pending_normal += 1
            self._pending[key] = (host, overflow, time.monotonic(), sock)
            self._pending_hosts[host] = self._pending_hosts.get(host, 0) + 1
            return True

    def is_evicted(self, client_address: Any) -> bool:
        with self._active_lock:
            return tuple(client_address or ()) in self._evicted

    def _oldest_pending_locked(self, host: str | None = None
                               ) -> tuple[Any, ...] | None:
        """The pending connection to evict: overflow ones first, oldest first
        (only those of ``host`` when given)."""
        best = None
        for key, (phost, overflow, since, _sock) in self._pending.items():
            if host is not None and phost != host:
                continue
            rank = (0 if overflow else 1, since)
            if best is None or rank < best[0]:
                best = (rank, key)
        return None if best is None else best[1]

    def _drop_pending_locked(self, key: tuple[Any, ...]) -> None:
        entry = self._pending.pop(key, None)
        if entry is None:
            return
        host, overflow = entry[0], entry[1]
        if not overflow:
            self._pending_normal -= 1
        left = self._pending_hosts.get(host, 1) - 1
        if left > 0:
            self._pending_hosts[host] = left
        else:
            self._pending_hosts.pop(host, None)

    def header_deadline_for(self, client_address: Any) -> float:
        """Seconds a new connection has for its first request header."""
        key = tuple(client_address) if client_address else ()
        with self._active_lock:
            entry = self._pending.get(key)
        return _OVERFLOW_HEADER_S if entry and entry[1] else _HEADER_TOTAL_S

    def release_pending(self, client_address: Any) -> None:
        """The connection has sent its headers (or ended): no longer pending."""
        key = tuple(client_address) if client_address else ()
        with self._active_lock:
            self._drop_pending_locked(key)

    def pending_connections(self) -> int:
        with self._active_lock:
            return len(self._pending)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.release_pending(client_address)
            self._release_slot(client_address)

    def _release_slot(self, client_address: Any) -> None:
        key = tuple(client_address) if client_address else ()
        with self._active_lock:
            self._evicted.discard(key)
            self._active -= 1

    def _refuse_busy(self, request: Any, client_address: Any) -> None:
        """Answer a surplus connection with a short 503 and close it.

        Over TLS no reply is possible without a handshake (which would run on
        the accept thread), so the socket is just closed.
        """
        now = time.monotonic()
        if self.speech_access is None and now - self._last_busy_log >= 10.0:  # one line per 10 s, not per flood hit
            self._last_busy_log = now
            logger.info("server: %d connections open, refusing new ones "
                        "(latest from %s)", self.active_connections(),
                        client_address[0] if client_address else "?")
        if (self.ssl_context is None
                and self._refuser_slots.acquire(blocking=False)):
            try:
                threading.Thread(
                    target=self._refuse_and_drain, args=(request,),
                    name="http-refuse", daemon=True).start()
                return
            except BaseException:
                self._refuser_slots.release()
                self.shutdown_request(request)
                raise
        self.shutdown_request(request)

    def _refuse_and_drain(self, request: Any) -> None:
        """Send the 503, then swallow what the client is still sending.

        Closing a socket that holds unread bytes makes the OS reset the
        connection (Windows then drops the reply the client had not read yet),
        so a client in the middle of an upload would never see the 503. The
        drain is bounded in time and bytes, and uses no normal slot.
        """
        body = b'{"error": "server is busy; try again shortly"}'
        head = (
            "HTTP/1.1 503 Service Unavailable\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Retry-After: 5\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        try:
            request.settimeout(1.0)
            request.sendall(head + body)
            request.shutdown(socket.SHUT_WR)
            deadline = time.monotonic() + _REFUSE_DRAIN_S
            total = 0
            while total < _REFUSE_DRAIN_BYTES:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                request.settimeout(min(left, _REFUSE_IDLE_S))
                chunk = request.recv(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
        except OSError:
            pass  # includes the idle timeout: the client has nothing more
        finally:
            self.shutdown_request(request)
            self._refuser_slots.release()

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if os.name == "nt" and exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        if (self.address_family == socket.AF_INET6 and self.server_address[0] == "::"
                and hasattr(socket, "IPV6_V6ONLY")):
            # All interfaces means IPv4 too: Windows defaults to IPv6-only, and
            # reachable_urls() lists the 127.0.0.1 / LAN IPv4 addresses for "::".
            try:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except OSError as e:
                logger.warning("server: could not accept IPv4 on the IPv6 socket: %s", e)
        super().server_bind()

    def finish_request(self, request: Any, client_address: Any) -> None:
        """Handle one connection; for HTTPS, do the handshake here first.

        Runs on the connection's own thread (ThreadingMixIn), so a slow or
        silent client only ever delays itself.
        """
        if self.ssl_context is None:
            super().finish_request(request, client_address)
            return
        request.settimeout(_TLS_HANDSHAKE_TIMEOUT_S)
        try:
            tls_sock = self.ssl_context.wrap_socket(request, server_side=True)
        except (OSError, ValueError) as e:
            # A plain-HTTP request, a port scan or a client that never spoke
            # TLS. wrap_socket closed its own socket; the caller closes the
            # (now detached) plain one.
            if self.speech_access is None:
                logger.info("server: TLS handshake with %s failed: %s",
                            client_address[0] if client_address else "?", e)
            else:
                logger.info("server: TLS handshake failed (%s)", type(e).__name__)
            return
        try:
            super().finish_request(tls_sock, client_address)
        finally:
            self.shutdown_request(tls_sock)

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A client that hangs up mid-request is routine, not a crash.

        socketserver prints a full traceback to stderr for every exception
        out of a handler; a reset or timed-out connection gets one log line
        instead. Anything else still goes to the default report.
        """
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, TimeoutError, ssl.SSLError)):
            if self.speech_access is None:
                logger.info("server: connection from %s ended early: %s",
                            client_address[0] if client_address else "?", exc)
            else:
                logger.info("server: connection ended early (%s)", type(exc).__name__)
            return
        super().handle_error(request, client_address)


class JobRequestHandler(BaseHTTPRequestHandler):
    """Typed request handler dispatching the small JSON API + static page."""

    server_version = "WhisperTranscriberSuiteServer/" + __version__
    protocol_version = "HTTP/1.1"
    # StreamRequestHandler applies this to the connection socket.
    timeout = _HANDLER_TIMEOUT_S

    # narrow the loosely-typed server attr for the type checker
    @property
    def _srv(self) -> JobHTTPServer:
        srv = self.server
        assert isinstance(srv, JobHTTPServer)
        return srv

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if self._srv.speech_access is not None:
            return
        # The request line can carry ?token= (download links do).
        logger.info("%s - %s", self.address_string(),
                    redact_secrets(format % args))

    # --- time budgets ---------------------------------------------------------

    def setup(self) -> None:
        super().setup()
        # Replace the plain buffered reader by one that honours deadlines.
        self._reader = _DeadlineReader(self.connection)
        self._reader.evicted = lambda: self._srv.is_evicted(self.client_address) or (
            self._reader.watched and not self._srv.speech.open_for_more())
        self.rfile = io.BufferedReader(self._reader)

    def _set_deadline(self, seconds: float | None) -> None:
        self._reader.deadline = (
            None if seconds is None else time.monotonic() + seconds)

    def log_error(self, format: str, *args: Any) -> None:  # noqa: A002
        if self._srv.speech_access is not None:
            return
        # An idle keep-alive connection that ends at its budget is routine.
        if args and isinstance(args[0], _BudgetExceeded):
            logger.debug("server: %s - connection ended at its time budget",
                         self.address_string())
            return
        super().log_error(format, *args)

    def handle_one_request(self) -> None:
        """Serve one request; waiting for its request line + headers is budgeted."""
        self._set_deadline(self._srv.header_deadline_for(self.client_address))
        try:
            super().handle_one_request()
        finally:
            self._set_deadline(None)

    def parse_request(self) -> bool:
        try:
            if not super().parse_request():
                return False
            if self._srv.speech_access is not None and (
                    self.command != "POST" or not self.path.startswith("/api/speech/")):
                self.close_connection = True
                return False
            return True
        finally:
            # The headers are in: the handler sets its own body budget, and
            # the connection no longer counts as pending.
            self._reader.watched = self._private_response = False
            self._set_deadline(None)
            self._srv.release_pending(self.client_address)

    # Speech replies must not be cached or framed.
    _private_response = False
    # Refused for who sent it (origin or password), so it is not to be trusted
    # with a connection slot while its body arrives.
    _stranger = False
    # Status code of the response being written (0 before the first one).
    _status_code = 0
    # Remaining discard allowance after a chunked read timed out.
    _chunk_close: tuple[int, float] | None = None
    # Session cookie value to send with the next final response, if any.
    _session_cookie: str | None = None

    def send_response_only(self, code: int, message: str | None = None) -> None:
        # Covers the interim "100 Continue" too, which send_response() skips.
        self._status_code = int(code)
        super().send_response_only(code, message)

    def end_headers(self) -> None:
        if self._private_response:
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        # Only a final response may announce the end of the connection: on the
        # interim 100 Continue it would switch keep-alive off for the real
        # reply that follows. send_header() also sets close_connection for it.
        if (self._status_code >= 200 and not self.close_connection
                and self._srv.crowded()):
            self.send_header("Connection", "close")
        if self._status_code >= 200:
            self.send_header("Vary", "Sec-Fetch-Site, Sec-Fetch-Mode, Sec-Fetch-Dest")
        if self._status_code >= 200 and self._session_cookie:
            secure = "; Secure" if self._srv.ssl_context is not None else ""
            self.send_header(
                "Set-Cookie",
                f"{auth_session.COOKIE_NAME}={self._session_cookie}; "
                f"Path=/; Max-Age={int(auth_session.SESSION_TTL_S)}; "
                f"HttpOnly; SameSite=Strict{secure}")
            self._session_cookie = None
        super().end_headers()

    def _client_gone(self) -> bool:
        """True when the connection was reset or has failed.

        A FIN is deliberately NOT "gone": a client may half-close after it has
        sent its whole request (HTTP/1.0 style) and still wait for the answer,
        and cancelling a real person's transcription is worse than holding a
        slot a little longer (the number of waiters is capped). A client that
        really left makes the reply write fail harmlessly. So only a reset or a
        socket error counts. The peek never consumes: pipelined (or, over TLS,
        encrypted) bytes stay for the next request. It looks at the raw TCP
        stream, so TLS needs no special case.
        """
        sock = self.connection
        try:
            readable, _w, _x = select.select([sock], [], [], 0)
            if readable:
                socket.socket.recv(sock, 1, socket.MSG_PEEK)
        except (OSError, ValueError):
            return True
        return False

    @contextlib.contextmanager
    def _within(self, seconds: float) -> Iterator[None]:
        """Reads inside the block must finish within ``seconds`` in all."""
        self._set_deadline(seconds)
        try:
            yield
        finally:
            self._set_deadline(None)

    def _queue_is_full(self) -> bool:
        """Advisory: is the job queue at its cap right now?

        Asked before a request body is read, so a refused upload never reaches
        the disk. ``submit_*`` still decides authoritatively (the queue can
        change between the two); a manager that does not expose its cap is
        treated as having room.
        """
        manager = self._srv.manager
        limit = getattr(manager, "max_queued", getattr(manager, "_max_queued", None))
        if not isinstance(limit, int):
            return False
        queued = sum(1 for row in manager.list()
                     if row.get("status") == STATUS_QUEUED)
        return queued >= limit

    # --- shared helpers ------------------------------------------------------

    def _route(self) -> Route:
        return parse_route(self.command, self.path)

    def _browser_guard_problem(self) -> str:
        """Why this request must be refused as a browser attack, or "".

        Always: a subresource load from another site (``Sec-Fetch-Site``
        cross-site / same-site outside a document navigation, including
        ``<iframe>``, ``<object>`` and ``<embed>`` navigation)
        is refused, so another page cannot use the 200 / 401 answer to guess
        the password; following a shared link (a navigation) still works.

        Without a token, Host is the only thing that tells a rebinding page's
        domain apart from this machine, and Origin the only thing that tells
        another site's form apart from the server's own page: both checked.

        With a token, Host is not checked (a page cannot read anything
        without the token, and a reverse proxy forwards its own name), and a
        token sent in a header passes whatever the Origin: another site's
        form cannot set a header, and a cross-origin fetch with one needs a
        CORS preflight this server never grants. Only a query-string token
        (which a form CAN carry, e.g. a guessed password) must come with no
        Origin or the server's own.
        """
        srv = self._srv
        site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        mode = (self.headers.get("Sec-Fetch-Mode") or "").strip().lower()
        destination = (self.headers.get("Sec-Fetch-Dest") or "").strip().lower()
        # Adapted from web.dev (https://web.dev/articles/fetch-metadata) —
        # distinguish document navigation from embedded resource navigation.
        navigation = mode == "navigate" and destination in ("", "document")
        if site in ("cross-site", "same-site") and not navigation:
            return "cross-site request refused"
        host = self.headers.get("Host")
        https = srv.ssl_context is not None
        if srv.token:
            if (self.headers.get("X-Auth-Token") or self._bearer_token()
                    or origin_allowed(self.headers.get("Origin"), host,
                                      https=https)):
                return ""
            return ("cross-origin request refused: send the token in the "
                    "X-Auth-Token header")
        if not host_allowed(host, srv.own_names):
            return ("unknown Host header: open the server by its IP address, "
                    "localhost or this computer's name, or set an access "
                    "password")
        if not origin_allowed(self.headers.get("Origin"), host, https=https):
            return "cross-origin request refused"
        return ""

    def _bearer_token(self) -> str | None:
        """The OpenAI-style ``Authorization: Bearer <token>`` value, if any.

        Tools that treat this server as a drop-in OpenAI STT backend put
        their API key in this header; accepting it (as an alternative to
        ``X-Auth-Token``) is what lets them authenticate at all.
        """
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            # Only HTTP blanks: str.strip() would also drop the bytes 85 and
            # A0, which end many UTF-8 letters.
            return auth[len("bearer "):].strip(" \t")
        return None

    def _authed(self, route: Route) -> bool:
        """True when the request may proceed.

        With an access password set, a client address that sent too many wrong
        passwords is refused for a growing time (``_auth_wait`` then holds the
        seconds, and the caller answers 429 instead of 401). A request that
        carries no password at all is refused but not counted: only a wrong
        password is a guess.
        """
        self._auth_wait = 0
        self._session_cookie = None
        srv = self._srv
        if not srv.token:
            return True
        now = time.time()
        own_origin = origin_allowed(
            self.headers.get("Origin"), self.headers.get("Host"),
            https=srv.ssl_context is not None)
        cookie = auth_session.from_cookie_header(self.headers.get("Cookie"))
        if cookie and own_origin:
            left = auth_session.remaining(srv.session_key, srv.token, cookie,
                                          now=now)
            if left > 0:
                # An already authenticated client: no password is compared and
                # the address's failure count is neither read nor changed.
                if left < auth_session.SESSION_TTL_S / 2:
                    self._session_cookie = auth_session.issue(
                        srv.session_key, srv.token, now=now)
                return True
        who = self.client_address[0] if self.client_address else ""
        header = self.headers.get("X-Auth-Token") or self._bearer_token()
        # A foreign Origin passes the browser guard only through a header.
        # Authenticate that header itself, rather than a cookie or URL token
        # that a browser can attach without knowing the header password.
        query = route.query.get("token") if own_origin else None
        if not (header or query):
            # No password at all is not a guess: refuse, book nothing.
            self._auth_wait = max(srv.auth_throttle.peek(who),
                                  srv.navigation_auth_throttle.peek(who))
            return False
        candidates = ((srv.auth_throttle, header, None),
                      (srv.navigation_auth_throttle, None, query))
        compared = False
        waits: list[int] = []
        for throttle, header_token, query_token in candidates:
            if not (header_token or query_token):
                continue
            # A blocked header must not hide an independently admitted URL token.
            wait = throttle.admit(who)
            if wait:
                waits.append(wait)
                continue
            compared = True
            if token_ok(srv.token, header_token, query_token):
                throttle.refund(who)
                self._session_cookie = auth_session.issue(
                    srv.session_key, srv.token, now=now)
                return True
        if not compared:
            self._auth_wait = min(waits)
            return False
        locked = max(srv.auth_throttle.peek(who),
                     srv.navigation_auth_throttle.peek(who))
        if locked:
            logger.warning(
                "server: %s sent too many wrong access passwords; "
                "refused for %d s", who, locked)
        return False

    def _send_json(self, status: int, payload: dict[str, Any], retry_after: int | None = None) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, message: str, retry_after: int | None = None) -> None:
        self._send_json(status, {"error": message}, retry_after=retry_after)

    def _send_json_close(self, status: int, payload: dict[str, Any], retry_after: int | None = None) -> None:
        """Send a JSON body and close the connection.

        Used when we reject a request WITHOUT consuming its body (the
        oversized-upload path). Under HTTP/1.1 keep-alive an unread body
        desyncs the connection, so the next read would mangle the client's
        bytes — close instead of trying to keep the socket alive.
        """
        body = json.dumps(payload).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.end_headers()
        self.wfile.write(body)
        if self._chunk_close is not None:
            # A trickling sender may still have bytes in flight. As in
            # _refuse_and_drain, send the FIN first so an immediate Windows
            # reset cannot erase the response before the peer sees it.
            count, seconds = self._chunk_close
            with contextlib.suppress(OSError):
                self.connection.shutdown(socket.SHUT_WR)
                self._discard_body(count, seconds, seconds)

    def _send_error_json_close(self, status: int, message: str, retry_after: int | None = None) -> None:
        self._send_json_close(status, {"error": message}, retry_after=retry_after)

    def _send_openai_error(
        self,
        status: int,
        message: str,
        *,
        err_type: str = "invalid_request_error",
        param: str | None = None,
        code: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        self._send_json(status, openai_error_payload(
            message, err_type=err_type, param=param, code=code), retry_after=retry_after)

    def _send_openai_error_close(
        self,
        status: int,
        message: str,
        *,
        err_type: str = "invalid_request_error",
        param: str | None = None,
        code: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        self._send_json_close(status, openai_error_payload(
            message, err_type=err_type, param=param, code=code), retry_after=retry_after)

    def _send_body(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _speech(self, route: Route) -> None:
        from .speech import TERMINAL, allowed_peer

        srv = self._srv
        receiver = srv.speech
        action = route.job_id
        tls = srv.ssl_context is not None
        self._private_response = True
        # Each 250 ms of sound is two requests. A new TLS handshake for every one
        # is slower than that on weak Wi-Fi, so a success may keep its connection.
        keep = not self.close_connection and not self.headers.defects
        self.close_connection = True
        if (not srv.token.strip() or "token" in route.query
                or len(self.headers.get_all("Origin", [])) > 1
                or not origin_allowed(self.headers.get("Origin"), self.headers.get("Host"), https=tls)
                or not allowed_peer(self.client_address[0], srv.server_address[0] == "0.0.0.0",
                                    tls, action == "start")):
            self._send_error_json_close(403, "Password and local access required")
            return
        if not receiver.slots.acquire(blocking=False):
            self._send_error_json_close(429, "Retry this request", retry_after=1)
            return
        try:
            length = self.headers.get("Content-Length", "0")
            if ("Transfer-Encoding" in self.headers or len(self.headers.get_all("Content-Length", [])) > 1
                    or not re.fullmatch(r"[0-9]{1,4}", length)
                    or int(length) > (8000 if action == "audio" else 0)):
                self._send_error_json_close(400, "Invalid body length")
                return
            if action == "docs":
                with open(os.path.join(_STATIC_DIR, "speech.html"), "rb") as page:
                    self._send_body(200, page.read(), "text/html; charset=utf-8")
                return
            if action == "start":
                from core.language_models import TINY_LANGUAGES
                from core.language_prior import WHISPER_LANGUAGE_CODES

                codes = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query,
                                             keep_blank_values=True).get("language", [])
                if codes and (len(codes) != 1 or (
                        codes[0] not in WHISPER_LANGUAGE_CODES and codes[0] not in TINY_LANGUAGES)):
                    self._send_error_json_close(400, "Unknown speech language")
                    return
                status, result = receiver.start(self.headers.get("X-Keep-Recording") == "1",
                                                codes[0] if codes else None)
            else:
                value = route.query.get("cursor" if action == "read" else "seq",
                                        "0" if action in ("read", "cancel") else "")
                if not re.fullmatch(r"[0-9]{1,9}", value):
                    self._send_error_json_close(400, "Invalid cursor or sequence")
                    return
                if action == "audio" and self.headers.get_content_type() != "application/octet-stream":
                    self._send_error_json_close(415, "Expected application/octet-stream")
                    return
                block = self._read_exact(int(length))
                if block is None:
                    return
                if len(block) != int(length):
                    self._send_error_json_close(400, "Incomplete frame")
                    return
                status, result = receiver.request(
                    action, self.headers.get("X-Speech-Key", ""), int(value), block)
            # A session that ended gives up its connection, also when the next one has begun.
            ended = result.get("state") in TERMINAL or not receiver.active()
            if keep and status < 300 and not ended and receiver.open_for_more():
                self.close_connection = False
                self._reader.watched = True
                with contextlib.suppress(OSError):  # The body must not wait for the header's ACK.
                    self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._send_json(status, result)
            else:
                self._send_json_close(status, result, retry_after=1 if status == 429 else None)
        finally:
            receiver.slots.release()

    # --- GET -----------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        route = self._route()
        problem = self._browser_guard_problem()
        if problem:
            self._send_error_json(HTTPStatus.FORBIDDEN, problem)
            return
        if route.name == "root":
            self._serve_index()
            return
        if not self._authed(route):
            if self._auth_wait:
                self._send_error_json(
                    HTTPStatus.TOO_MANY_REQUESTS, _THROTTLE_MESSAGE,
                    retry_after=self._auth_wait)
            else:
                self._send_error_json(HTTPStatus.UNAUTHORIZED, "auth required")
            return
        if route.name == "speech":
            self._speech(route)
            return
        if route.name == "health":
            payload: dict[str, Any] = {
                "status": "ok",
                "version": __version__,
                "formats": supported_formats(),
            }
            if hasattr(self._srv.manager, "queue_counts") and hasattr(self._srv.manager, "max_queued"):
                counts = self._srv.manager.queue_counts()
                payload["queue"] = {
                    "queued": counts["queued"],
                    "running": counts["running"],
                    "max_queued": self._srv.manager.max_queued,
                }
            self._send_json(HTTPStatus.OK, payload)
        elif route.name == "formats":
            self._send_json(HTTPStatus.OK, {"formats": supported_formats()})
        elif route.name == "options":
            options = self._options_payload()
            if self._srv.speech.enabled:
                options["live_audio"] = True
            self._send_json(HTTPStatus.OK, options)
        elif route.name == "openai_models":
            self._send_json(HTTPStatus.OK, self._openai_models_payload())
        elif route.name == "jobs":
            # GET /api/jobs -> the live job list.
            self._send_json(HTTPStatus.OK,
                            {"jobs": self._srv.manager.list()})
        elif route.name == "job":
            job = self._srv.manager.get(route.job_id)
            if job is None:
                self._send_error_json(HTTPStatus.NOT_FOUND, "no such job")
            else:
                self._send_json(HTTPStatus.OK, job.public_dict())
        elif route.name == "outputs":
            job = self._srv.manager.get(route.job_id)
            if job is None:
                self._send_error_json(HTTPStatus.NOT_FOUND, "no such job")
            else:
                self._send_json(HTTPStatus.OK, {
                    "job_id": job.job_id,
                    "outputs": [{"fmt": fmt, "name": os.path.basename(p)}
                                for fmt, p in job.outputs],
                })
        elif route.name == "result":
            self._serve_result(route)
        elif route.name == "mcp":
            # Streamable HTTP lets a server refuse the optional SSE stream
            # (GET) with 405; this server only answers POSTs with JSON.
            body = json.dumps({"error": "MCP requires POST"}).encode("utf-8")
            self.send_response(HTTPStatus.METHOD_NOT_ALLOWED)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Allow", "POST")
            self.end_headers()
            self.wfile.write(body)
        else:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not found")

    def _options_payload(self) -> dict[str, Any]:
        """Describe formats, languages, and available backends for the page.

        Backend availability is probed cheaply (no model load); diarization
        availability gates whether the page offers the "Identify speakers"
        toggle. Defensive: any probe failure degrades to "unavailable".
        """
        try:
            from core import diarization as _diar
            diar_available = bool(_diar.is_available())
        except Exception:  # noqa: BLE001
            diar_available = False
        english_only = _english_only_model() is not None
        return {
            "formats": supported_formats(),
            "defaults": {"word_timestamps": _server_word_timestamps_default()},
            "languages": ["", "en"] if english_only else list(WEB_LANGUAGE_CODES),
            "diarization_available": diar_available,
            # The page offers the "two languages in this file" tick only here.
            "mixed_language_available": not english_only and _server_engine_is_faster_whisper(),
            # Languages with a model trained for them (ADR 0016): the page says whether it is used.
            "language_models": {} if english_only else language_model_notes(),
            # Backend is a server-level setting and NOT switchable per job
            # over the web (cloud engines need keys + upload audio; an
            # alt-backend switch is a heavy server-global reload).
            "backend_switchable": False,
            "backend": running_backend(),
        }

    def _start_language_model_download(self, language: str) -> None:
        """POST /api/language-models/<language>/download (ADR 0018): fetch the model trained
        for ``language`` to this computer, in the background; ``/api/options`` reports progress."""
        from core import language_model_fetch as fetch
        from core import language_models as lm
        from core import transcriber as _trans

        row = lm.for_language(language)
        problem = english_only_problem(row.language) if row is not None else None
        if problem:
            outcome, message = "refused", problem
        else:
            outcome, message = fetch.start(language, _trans.config)
        status = {"started": HTTPStatus.ACCEPTED, "installed": HTTPStatus.OK,
                  "busy": HTTPStatus.CONFLICT, "unknown": HTTPStatus.NOT_FOUND}.get(
                      outcome, HTTPStatus.CONFLICT)
        payload: dict[str, Any] = {"outcome": outcome, "message": message}
        if status >= 400:
            payload["error"] = message
        self._send_json(status, payload)

    def _serve_index(self) -> None:
        path = os.path.join(_STATIC_DIR, "index.html")
        try:
            with open(path, "rb") as f:
                body = f.read()
        except OSError:
            self._send_error_json(HTTPStatus.NOT_FOUND, "index missing")
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # No other site may frame the page (clickjacking: a hidden frame
        # would let a visited page steer the user's clicks), and the
        # address, which may still hold ?token=, is never sent as a referrer.
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _read_job_output(self, job: Job, fmt: str) -> tuple[str, bytes]:
        """``(path, bytes)`` of the job's ``fmt`` output, from the first copy that reads.

        The job object is the one the caller already holds, never looked up again:
        the table may evict it at any moment, which moves its files to the archive
        and deletes its folder, so the live path is tried first and the archived
        copy second. Raises ``FileNotFoundError`` when no copy exists and the last
        ``OSError`` when copies exist but none can be read.
        """
        def candidates() -> list[str]:
            return self._srv.manager.output_candidates(job, fmt)

        return read_output(job, candidates(), refresh=candidates)

    def _serve_result(self, route: Route) -> None:
        fmt = route.query.get("fmt", "")
        if not fmt:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "fmt required")
            return
        job = self._srv.manager.get(route.job_id)
        try:
            if job is None:
                raise FileNotFoundError(fmt)
            path, body = self._read_job_output(job, fmt)
        except FileNotFoundError:
            self._send_error_json(HTTPStatus.NOT_FOUND, "no such output")
            return
        except OSError:
            self._send_error_json(HTTPStatus.NOT_FOUND, "output unreadable")
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header(
            "Content-Disposition",
            content_disposition_attachment(os.path.basename(path)),
        )
        self.end_headers()
        self.wfile.write(body)

    # --- POST ----------------------------------------------------------------

    def do_POST(self) -> None:  # noqa: N802
        if self._srv.speech_access is not None and self.path.startswith("/api/speech/"):
            from .lan_queue import handle
            handle(self)
            return
        route = self._route()
        problem = self._browser_guard_problem()
        if (not problem and route.name == "mcp"
                and not origin_allowed(
                    self.headers.get("Origin"), self.headers.get("Host"),
                    https=self._srv.ssl_context is not None)):
            # The MCP spec requires every request's Origin to be validated
            # (DNS rebinding), so unlike /api/jobs a token in a header does
            # not excuse a foreign Origin here.
            problem = "cross-origin request refused"
        if problem:
            # Without a password anybody may upload anyway.
            self._stranger = bool(self._srv.token)
            if route.name == "openai_transcriptions":
                self._reject_openai_post_early(
                    HTTPStatus.FORBIDDEN, problem, code="forbidden")
            else:
                self._reject_post_early(HTTPStatus.FORBIDDEN, problem)
            return
        if not self._authed(route):
            # Drain the declared body before replying. Under HTTP/1.1
            # keep-alive an unread request body desyncs the connection —
            # the next request would read this body's leftover bytes. We
            # send Connection: close as a belt-and-braces guard too.
            self._stranger = True
            if self._auth_wait:
                if route.name == "openai_transcriptions":
                    self._reject_openai_post_early(
                        HTTPStatus.TOO_MANY_REQUESTS, _THROTTLE_MESSAGE,
                        code="rate_limit_exceeded",
                        retry_after=self._auth_wait)
                else:
                    self._reject_post_early(
                        HTTPStatus.TOO_MANY_REQUESTS, _THROTTLE_MESSAGE,
                        retry_after=self._auth_wait)
            elif route.name == "openai_transcriptions":
                self._reject_openai_post_early(
                    HTTPStatus.UNAUTHORIZED, "Incorrect API key provided.",
                    code="invalid_api_key")
            else:
                self._reject_post_early(
                    HTTPStatus.UNAUTHORIZED, "auth required")
            return
        if route.name == "speech":
            self._speech(route)
        elif route.name == "mcp":
            self._mcp_dispatch()
        elif route.name == "jobs":
            self._create_job()
        elif route.name == "openai_transcriptions":
            self._openai_transcribe()
        elif route.name == "cancel":
            self._drain_declared_body()
            ok = self._srv.manager.cancel(route.job_id)
            if ok:
                self._send_json(HTTPStatus.OK, {"cancelled": route.job_id})
            else:
                self._send_error_json(
                    HTTPStatus.NOT_FOUND, "no such active job")
        elif route.name == "pause":
            self._drain_declared_body()
            ok = self._srv.manager.pause(route.job_id)
            if ok:
                self._send_json(HTTPStatus.OK, {"paused": route.job_id})
            else:
                self._send_error_json(
                    HTTPStatus.NOT_FOUND, "no such active job")
        elif route.name == "resume":
            self._drain_declared_body()
            ok = self._srv.manager.resume(route.job_id)
            if ok:
                self._send_json(HTTPStatus.OK, {"resumed": route.job_id})
            else:
                self._send_error_json(
                    HTTPStatus.NOT_FOUND, "no such active job")
        elif route.name == "language_model_download":
            self._drain_declared_body()
            self._start_language_model_download(route.job_id)
        else:
            self._reject_post_early(HTTPStatus.NOT_FOUND, "not found")

    def _declared_length(self) -> int:
        """The non-negative Content-Length, or 0 when absent / malformed."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            return 0
        return length if length > 0 else 0

    def _drain_declared_body(self) -> None:
        """Consume the request body for a control POST that carries one.

        cancel/pause/resume take no body, but a client may still send one
        (or a stray Content-Length); draining keeps keep-alive in sync.
        """
        length = self._declared_length()
        if length and not self._discard_body(
                length, _DISCARD_TOTAL_S, _DISCARD_IDLE_S):
            # Body bytes are still on the wire: they would be read as the
            # next request line, so end this connection after the reply.
            self.close_connection = True

    def _drain_for_reject(self) -> None:
        """Before an early reject: discard the declared body, within bounds.

        Draining lets the client read the reply instead of a connection
        reset (the historical 401-on-POST desync), but the work is bounded
        (see :data:`_EARLY_REJECT_DRAIN_S`): a body over the upload cap is
        never read, the whole drain stops after the time budget, and a pause
        of :data:`_EARLY_REJECT_IDLE_S` ends it at once. The reply then goes
        out with Connection: close either way.
        """
        # The body of a stranger's request has proven nothing: left uncounted,
        # one computer sending slowly could hold every connection slot.
        if self._stranger and not self._srv.hold_as_pending(
                self.client_address, self.connection):
            return  # answer without reading it
        try:
            length = self._upload_length()
        except _UploadError:
            return  # No unambiguous body to discard.
        if length is None:
            self._discard_chunks(self._chunk_sizes(), _EARLY_REJECT_DRAIN_S,
                                 _EARLY_REJECT_IDLE_S, self._srv.max_upload_bytes)
            return
        if length <= 0 or length > self._srv.max_upload_bytes:
            return
        self._discard_body(length, _EARLY_REJECT_DRAIN_S, _EARLY_REJECT_IDLE_S)

    def _discard_body(self, length: int, total_s: float, idle_s: float) -> bool:
        """Read and drop up to ``length`` body bytes within a time budget.

        The one helper behind every "refuse but keep the connection readable"
        path. Stops at the end of the body (True), when the client closes,
        pauses for ``idle_s`` or runs past ``total_s`` in all (False). The
        read is one socket read at a time (``read1``), so the deadline is
        checked even against a client that sends a byte per second.
        """
        read = getattr(self.rfile, "read1", None) or self.rfile.read
        deadline = time.monotonic() + total_s
        remaining = length
        try:
            while remaining > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self.connection.settimeout(min(left, idle_s))
                buf = read(min(64 * 1024, remaining))
                if not buf:
                    return False
                remaining -= len(buf)
            return True
        except OSError:  # incl. TimeoutError: the client paused or left
            return False
        finally:
            # The reply that follows is written with the normal timeout.
            try:
                self.connection.settimeout(self.timeout)
            except OSError:
                pass

    def _reject_post_early(self, status: int, message: str, retry_after: int | None = None) -> None:
        """Reject a POST before reading its body, keeping HTTP/1.1 in sync.

        Drains the declared body within bounds (see
        :meth:`_drain_for_reject`), then replies with Connection: close.
        """
        self._drain_for_reject()
        self._send_error_json_close(status, message, retry_after=retry_after)

    def _reject_openai_post_early(
        self,
        status: int,
        message: str,
        *,
        err_type: str = "invalid_request_error",
        param: str | None = None,
        code: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        """OpenAI-envelope twin of :meth:`_reject_post_early`."""
        self._drain_for_reject()
        self._send_openai_error_close(
            status, message, err_type=err_type, param=param, code=code, retry_after=retry_after)

    def _read_body(self) -> bytes | None:
        """Read the request body, enforcing the max-upload cap.

        Returns ``None`` after sending a 413 when the declared length
        exceeds the cap (the worker's 1 MB JSON guard does NOT cover
        uploads, so this is the only size gate on the upload path).
        """
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            length = 0
        if length < 0:
            self._send_error_json_close(HTTPStatus.BAD_REQUEST, "bad length")
            return None
        if length > self._srv.max_upload_bytes:
            # Drain + discard the oversized body in bounded chunks before
            # replying, so the client finishes sending and reliably reads
            # the 413 (an immediate close races the still-uploading client
            # into a connection-reset on Windows). We never buffer it.
            self._drain_body(length)
            self._send_error_json_close(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                f"upload exceeds {self._srv.max_upload_bytes // (1024 * 1024)} MB cap",
            )
            return None
        return self._read_exact(length)

    def _read_json_body(self) -> bytes | None:
        """Read a small JSON / control body, capped well below the upload cap.

        The JSON control path (``POST /api/jobs`` with a ``{"url": ...}`` body)
        is a few hundred bytes; without a dedicated cap it would buffer a body
        as large as the multimedia upload cap (default 512 MB, up to 4096 MB)
        — a memory-amplification DoS with no media file even involved. Reject
        anything over :data:`_MAX_JSON_BODY_BYTES` with a 413, draining the
        declared body first so HTTP/1.1 keep-alive stays in sync.
        """
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            self._send_error_json_close(
                HTTPStatus.LENGTH_REQUIRED,
                "chunked requests are not supported")
            return None
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            length = 0
        else:
            if isinstance(raw_len, str):
                raw_len = raw_len.strip(" \t")  # RFC 9110 field values may carry spaces/tabs around them
            if not isinstance(raw_len, str) or not raw_len.isascii() or not raw_len.isdigit():
                self._send_error_json_close(HTTPStatus.BAD_REQUEST, "bad length")
                return None
            if len(raw_len.lstrip("0")) > 18:
                # Far over any cap, and int() raises past 4300 digits, which
                # killed the handler with no reply. Nothing to drain sensibly.
                self._send_error_json_close(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    f"request body exceeds "
                    f"{_MAX_JSON_BODY_BYTES // (1024 * 1024)} MB cap",
                )
                return None
            length = int(raw_len)  # ASCII digits only: never negative
        if length > _MAX_JSON_BODY_BYTES:
            self._drain_body(length)
            self._send_error_json_close(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                f"request body exceeds "
                f"{_MAX_JSON_BODY_BYTES // (1024 * 1024)} MB cap",
            )
            return None
        return self._read_exact(length)

    def _read_exact(self, length: int) -> bytes | None:
        """Read a body of ``length`` bytes within the JSON-body time budget.

        Returns ``None`` after sending a 408 when the budget ran out.
        """
        if not length:
            return b""
        try:
            with self._within(_JSON_BODY_TOTAL_S):
                return self.rfile.read(length)
        except _BudgetExceeded:
            self._send_error_json_close(
                HTTPStatus.REQUEST_TIMEOUT,
                "request body too slow: it did not arrive in time")
            return None

    def _drain_body(self, length: int) -> None:
        """Read + discard ``length`` bytes from the request body.

        Used on the reject path so an oversized upload is consumed (never
        buffered whole) and the client can read our response instead of
        hitting a mid-upload connection reset. Bounded in time: see
        :meth:`_discard_body`.
        """
        self._discard_body(length, _DISCARD_TOTAL_S, _DISCARD_IDLE_S)

    def _create_job(self) -> None:
        ctype = self.headers.get("Content-Type", "")
        boundary = parse_multipart_filename(ctype)
        if boundary:
            if self._queue_is_full():
                # Before the body is stored: N clients must not each write a
                # full-size upload to the temp folder just to be told "full".
                self._reject_post_early(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    "too many queued jobs; try again later",
                    retry_after=30)
                return
            self._create_upload_job(boundary)
        else:
            self._create_url_job()

    @staticmethod
    def _clip_warning(raw_end: Any, end: float | None) -> str:
        if end is None and raw_end not in (None, ""):
            return "clip_end was ignored because it must be a finite number greater than zero and clip_start."
        return ""

    def _send_accepted(self, job_id: str, warning: str) -> None:
        reply: dict[str, Any] = {"job_id": job_id}
        if warning:
            reply["warnings"] = [warning]
        self._send_json(HTTPStatus.ACCEPTED, reply)

    def _options_from(self, getter: Any) -> tuple[dict[str, Any], float | None,
                                                  float | None]:
        """Build (options, clip_start, clip_end) from a raw-field getter.

        ``getter`` maps a key to its raw value (JSON dict or multipart fields).
        Validated through the pure ``normalize_options`` / ``parse_clip``
        seams so the caller never touches raw client data directly.
        """
        raw_opts = {key: getter(key) for key, _ in _OPTION_SPEC
                    if getter(key) is not None}
        options = normalize_options(raw_opts)
        clip_start, clip_end = parse_clip(getter("clip_start"),
                                          getter("clip_end"))
        return options, clip_start, clip_end

    def _upload_length(self) -> int | None:
        """Return the declared length, or None for a single chunked coding."""
        encodings = self.headers.get_all("Transfer-Encoding", [])
        lengths = self.headers.get_all("Content-Length", [])
        if len(encodings) + len(lengths) > 1:
            raise _UploadError(HTTPStatus.BAD_REQUEST, "ambiguous upload framing")
        if encodings:
            if encodings[0].strip(" \t").lower() != "chunked":
                raise _UploadError(HTTPStatus.NOT_IMPLEMENTED, "unsupported Transfer-Encoding")
            return None
        if not lengths:
            raise _UploadError(HTTPStatus.LENGTH_REQUIRED,
                               "send a Content-Length header or a chunked body")
        value = lengths[0].strip(" \t")
        if not re.fullmatch(r"[0-9]+", value):
            raise _UploadError(HTTPStatus.BAD_REQUEST, "bad length")
        digits = value.lstrip("0") or "0"
        if len(digits) > 18:
            raise _UploadError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload too large")
        return int(digits)

    def _chunk_line(self) -> bytes:
        line = self.rfile.readline(_CHUNK_LINE_LIMIT)
        if not line.endswith(b"\r\n"):
            raise _UploadError(HTTPStatus.BAD_REQUEST, "incomplete or long chunk line")
        return line[:-2]

    def _read_trailers(self) -> None:
        """Consume bounded trailer fields without merging them into headers."""
        for _ in range(_MAX_TRAILERS + 1):
            line = self._chunk_line()
            if not line:
                return
            name, sep, value = line.partition(b":")
            if (not sep or not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name)
                    or name.lower() in (b"content-length", b"transfer-encoding")
                    or re.search(rb"[\x00-\x08\x0a-\x1f\x7f]", value)):
                raise _UploadError(HTTPStatus.BAD_REQUEST, "bad chunk trailer")
        raise _UploadError(HTTPStatus.BAD_REQUEST, "too many chunk trailers")

    def _chunk_sizes(self) -> Iterator[int]:
        """The caller consumes exactly the yielded size before advancing."""
        while True:
            line = self._chunk_line()
            match = re.fullmatch(rb"([0-9A-Fa-f]+)(?:[ \t]*;[^\r\n]*)?", line)
            if not match:
                raise _UploadError(HTTPStatus.BAD_REQUEST, "bad chunk size")
            size = int(match[1], 16)
            if size == 0:
                self._read_trailers()
                return
            yield size
            if self.rfile.read(2) != b"\r\n":
                raise _UploadError(HTTPStatus.BAD_REQUEST, "bad chunk framing")

    def _discard_chunks(self, sizes: Iterator[int], total_s: float,
                        idle_s: float, limit: int | None = None) -> None:
        """Let a streaming client finish sending so it can read the rejection."""
        # Reserve the close interval inside both existing discard budgets.
        reserve = min(_CHUNK_CLOSE_S, total_s / 4, idle_s / 4)
        try:
            self.connection.settimeout(idle_s - reserve)
            with self._within(total_s - reserve):
                for size in sizes:
                    if limit is not None:
                        if size > limit:
                            return
                        limit -= size
                    while size:
                        block = self.rfile.read(min(size, _UPLOAD_BLOCK))
                        if not block:
                            return
                        size -= len(block)
        except TimeoutError:
            count = _UPLOAD_BLOCK if limit is None else min(_UPLOAD_BLOCK, limit)
            self._chunk_close = count, reserve
        except (_UploadError, OSError):
            pass  # Preserve the original rejection even on timeout or bad framing.
        finally:
            self.connection.settimeout(self.timeout)

    def _upload_blocks(self, length: int | None) -> Iterator[bytes]:
        """Yield decoded bytes, stopping only at the exact framing boundary."""
        sizes = self._chunk_sizes() if length is None else iter((length,))
        remaining = self._srv.max_upload_bytes
        progress = 0
        for size in sizes:
            if size > remaining:
                self._discard_chunks(itertools.chain((size,), sizes),
                                     _DISCARD_TOTAL_S, _DISCARD_IDLE_S)
                raise _UploadError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload too large")
            remaining -= size
            while size:
                count = min(size, _UPLOAD_BLOCK - progress)
                block = self.rfile.read(count)
                if len(block) != count:
                    raise _UploadError(HTTPStatus.BAD_REQUEST,
                                       "upload incomplete: the connection ended early")
                size -= count
                progress = (progress + count) % _UPLOAD_BLOCK
                yield block

    def _drop_rest(self, blocks: Iterator[bytes]) -> None:
        """After a failed write, read on within bounds: a client that is still
        sending would see a connection reset instead of the reason."""
        stop = self._reader.deadline = time.monotonic() + _EARLY_REJECT_DRAIN_S
        with contextlib.suppress(_BudgetExceeded, _UploadError, OSError):
            for _buf in blocks:
                if time.monotonic() >= stop:
                    break
        self._chunk_close = _UPLOAD_BLOCK, _CHUNK_CLOSE_S

    def _receive_upload(self, boundary: str) -> _StreamedUpload:
        """Stream a multipart body to a temp file and locate its file part.

        Streams the body in blocks of at most 64 KB, enforcing the cap on
        decoded bytes, then locates the single ``file`` part's byte RANGE
        (from a bounded leading + trailing window — never the whole body).
        The payload is therefore never materialised in RAM (the old
        whole-body ``read()`` + ``extract_upload`` copy buffered it ~twice);
        ``extract_upload`` itself is retained only as the PURE unit-test seam.

        Raises :class:`_UploadError` (already drained/cleaned up) on any
        failure; on success the caller owns ``tmp_path`` and must delete it.
        """
        import tempfile
        from core.storage import temp_dir

        length = self._upload_length()
        if length is not None and length > self._srv.max_upload_bytes:
            self._drain_body(length)
            raise _UploadError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                f"upload exceeds "
                f"{self._srv.max_upload_bytes // (1024 * 1024)} MB cap",
            )

        try:
            fd, tmp_path = tempfile.mkstemp(prefix="upload-", suffix=".part", dir=temp_dir())
        except OSError as e:
            logger.warning("server: could not create upload file: %s", e)
            self._drain_for_reject()
            raise _UploadError(*_storage_error(
                e, HTTPStatus.INTERNAL_SERVER_ERROR, _JOB_STORAGE_FAILED)) from e
        written = 0
        started = time.monotonic()

        def total_deadline(size: int) -> float:
            return started + min(_UPLOAD_MAX_TOTAL_S,
                                 max(_UPLOAD_MIN_TOTAL_S, size / _UPLOAD_SANITY_RATE_BPS))

        def next_deadline(now: float) -> float:
            # Give the pending block time to arrive at the minimum rate.
            # Recheck the exact size once the final chunk arrives.
            size = length if length is not None else min(
                written + _UPLOAD_BLOCK, self._srv.max_upload_bytes)
            return min(total_deadline(size), now + _UPLOAD_STALL_S)

        try:
            with os.fdopen(fd, "wb") as out:
                # Every underlying socket read, including framing, shares this
                # absolute deadline. Tiny chunks cannot buy extra stall time.
                deadline = next_deadline(started)
                self._reader.deadline = deadline
                try:
                    blocks = self._upload_blocks(length)
                    for buf in blocks:
                        now = time.monotonic()
                        if now >= deadline:
                            raise _BudgetExceeded
                        try:
                            out.write(buf)
                        except OSError:
                            self._drop_rest(blocks)
                            raise
                        written += len(buf)
                        if written % _UPLOAD_BLOCK == 0:
                            deadline = next_deadline(now)
                            self._reader.deadline = deadline
                    if time.monotonic() >= min(deadline, total_deadline(written)):
                        raise _BudgetExceeded
                finally:
                    self._set_deadline(None)
            # Hard cap guard even when Content-Length lied about the size.
            if written > self._srv.max_upload_bytes:
                raise _UploadError(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "upload too large")
            filename, file_start, file_end, fields = (
                self._extract_upload_from_file(tmp_path, written, boundary))
        except _BudgetExceeded as e:
            if length is None:
                self._chunk_close = _UPLOAD_BLOCK, _CHUNK_CLOSE_S
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise _UploadError(
                HTTPStatus.REQUEST_TIMEOUT, _UPLOAD_TOO_SLOW_MSG) from e
        except OSError as e:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            # The OSError text names local paths; the client gets a plain
            # message and the detail goes to the log.
            logger.warning("server: could not receive an upload: %s", e)
            raise _UploadError(*_storage_error(
                e, HTTPStatus.BAD_REQUEST, "could not read the upload")) from e
        except _UploadError:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        return _StreamedUpload(
            tmp_path, filename, file_start, file_end, fields)

    def _create_upload_job(self, boundary: str) -> None:
        """Create a job from a streamed multipart upload.

        The payload is streamed disk-to-disk (see :meth:`_receive_upload`)
        and only the file part's byte range is copied into the per-job dir.
        """
        try:
            upload = self._receive_upload(boundary)
        except _UploadError as e:
            self._send_error_json_close(e.status, e.message)
            return
        manager = self._srv.manager
        try:
            if (not upload.filename or upload.file_start < 0
                    or upload.file_end <= upload.file_start):
                self._send_error_json(
                    HTTPStatus.BAD_REQUEST, "no file part in upload")
                return
            formats = normalize_formats(upload.fields.get("formats"))
            language = normalize_language(upload.fields.get("language", ""))
            problem = english_only_problem(language)
            language2 = ""
            if not problem:
                language2, problem = parse_second_language(
                    upload.fields.get("language2", ""), language)
            if problem:
                self._send_error_json(HTTPStatus.BAD_REQUEST, problem)
                return
            options, clip_start, clip_end = self._options_from(
                upload.fields.get)
            warning = self._clip_warning(upload.fields.get("clip_end"), clip_end)
            try:
                job_id, media_path = manager.submit_upload_stream(
                    upload.filename, formats, language, options=options, clip_warning=warning,
                    clip_start=clip_start, clip_end=clip_end,
                    language2=language2,
                    language_model=job_language_model(language, language2))
            except QueueFull as e:
                self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, str(e), retry_after=30)
                return
            except ValueError as e:
                self._send_error_json(HTTPStatus.BAD_REQUEST, str(e))
                return
            except OSError as e:
                logger.warning("server: could not create a job: %s", e)
                self._send_error_json(*_storage_error(
                    e, HTTPStatus.INTERNAL_SERVER_ERROR, _JOB_STORAGE_FAILED))
                return
            try:
                # Copy just the file part's byte range from the temp file to
                # its final per-job location, in fixed-size chunks — the
                # payload never sits whole in RAM.
                self._copy_range(
                    upload.tmp_path, media_path,
                    upload.file_start, upload.file_end)
            except OSError as e:
                manager.discard(job_id)
                logger.warning("server: could not save upload %s: %s",
                               job_id, e)
                self._send_error_json(*_storage_error(
                    e, HTTPStatus.INTERNAL_SERVER_ERROR,
                    "could not save the upload on the server"))
                return
            try:
                manager.enqueue_upload(job_id)
            except QueueFull as e:
                manager.discard(job_id)
                self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, str(e))
                return
            self._send_accepted(job_id, warning)
        finally:
            try:
                os.unlink(upload.tmp_path)
            except OSError:
                pass

    @staticmethod
    def _extract_upload_from_file(
        tmp_path: str, size: int, boundary: str,
    ) -> tuple[str, int, int, _UploadFields]:
        """Locate the file part's ``[start, end)`` range + text fields on disk.

        Reads only a bounded leading window (headers + the file part's header)
        and a bounded trailing window (the closing boundary + any text parts
        placed after the file) of the temp file — never the payload. Returns
        ``(filename, file_start, file_end, fields)`` with ``file_start == -1``
        when no file part is present.

        The server's own page (and a browser ``FormData`` in general) sends the
        ``file`` part FIRST and the small ``formats`` / ``language`` / option
        text fields AFTER it, so for any real (multi-MB) upload those fields lie
        BEYOND the leading window. We therefore scan the trailing window not
        just for the file part's true end but for those after-file text fields
        too, merging them with anything the leading window already yielded. The
        file's true end is the FIRST delimiter after its body start (the one
        closing the file part) — using the LAST delimiter would swallow the
        trailing text-field parts into the saved media as junk bytes.
        """
        delim_base = b"--" + boundary.encode("latin-1")
        with open(tmp_path, "rb") as f:
            head = f.read(min(size, _MULTIPART_HEADER_WINDOW))
            parts = scan_multipart_file(head, boundary, partial=len(head) < size)
            file_start = parts.file_start
            file_end = parts.file_end
            fields = parts.fields
            if file_start < 0:
                return "", -1, -1, fields
            # Whenever the whole body did NOT fit the leading window, the small
            # after-file text fields (formats / language / options the server's
            # page appends AFTER the file part) may lie beyond it — and so may
            # the file part's true end. Read a bounded tail window to recover
            # BOTH without buffering the payload. The field recovery must run
            # even when file_end was located inside the head window: the file's
            # closing boundary can fit the window while the trailing fields
            # spill past it, and gating the recovery on file_end-past-the-window
            # would silently drop those fields (-> [srt] + auto fallback).
            if len(head) < size:
                tail_len = min(size, _MULTIPART_TAIL_WINDOW)
                # Never read back past the file part's start, so we don't
                # buffer the payload; otherwise overlap a delimiter that may
                # straddle the window boundary by reading the trailing window.
                tail_start = max(file_start, size - tail_len - len(delim_base) - 6)
                f.seek(tail_start)
                tail = f.read(size - tail_start)
                # The file part's body ends at the FIRST delimiter after its
                # start, NOT the last: any text-field parts sit between that
                # first delimiter and the closing boundary, and must not be
                # copied into the media file.
                # A window edge is not a line start. Require the actual CRLF.
                match = _boundary_line(delim_base, tail=True).search(tail)
                if match is None:
                    # No delimiter in the tail: only re-resolve the end if it
                    # was still pinned at the window edge (the closing boundary
                    # lay past both windows). An end already found inside the
                    # head window is correct and stays put.
                    if file_end >= len(head):
                        file_end = size
                else:
                    end = tail_start + match.start()
                    # Only adopt the tail's end when the head scan left file_end
                    # pinned at the window edge; an end already resolved inside
                    # the head window is authoritative and must not move.
                    if file_end >= len(head):
                        file_end = end
                    # Re-scan the tail from the file part's closing delimiter so
                    # the after-file text fields (formats/language/options) are
                    # recovered. Leading-window fields, if any, take precedence.
                    tail_parts = scan_multipart_file(tail[match.start() + 2:], boundary)
                    fields.timestamps.update(tail_parts.fields.timestamps)
                    for key, val in tail_parts.fields.items():
                        fields.setdefault(key, val)
            return parts.filename, file_start, file_end, fields

    @staticmethod
    def _copy_range(src_path: str, dst_path: str, start: int, end: int) -> None:
        """Copy bytes ``[start, end)`` from ``src_path`` to ``dst_path``.

        Fixed-size chunks via ``shutil.copyfileobj``-style loop, so a multi-GB
        file part is streamed disk-to-disk without a large RAM allocation.
        """
        remaining = max(0, end - start)
        chunk = 1024 * 1024
        with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
            src.seek(start)
            while remaining > 0:
                buf = src.read(min(chunk, remaining))
                if not buf:
                    break
                dst.write(buf)
                remaining -= len(buf)

    def _create_url_job(self) -> None:
        if self._queue_is_full():
            # Refuse before the body is read, as the upload path does: a
            # client that stalls mid-body must not hold the connection for
            # the whole read budget just to learn the queue is full.
            self._reject_post_early(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "too many queued jobs; try again later",
                retry_after=30)
            return
        body = self._read_json_body()
        if body is None:
            return  # error already sent (JSON cap exceeded)
        if not is_json_content_type(self.headers.get("Content-Type")):
            # A cross-site form or fetch can send text/plain without a CORS
            # preflight; application/json it cannot.
            self._send_error_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "send JSON with Content-Type: application/json, "
                "or a file as multipart/form-data")
            return
        manager = self._srv.manager
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError, RecursionError):
            # RecursionError: a deeply nested body ("[[[[...").
            self._send_error_json(HTTPStatus.BAD_REQUEST, "invalid JSON body")
            return
        if not isinstance(data, dict):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "JSON object expected")
            return
        url = str(data.get("url", "")).strip()
        if not url:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST, "provide a file upload or a JSON url")
            return
        formats = normalize_formats(data.get("formats"))
        language = normalize_language(data.get("language", ""))
        problem = english_only_problem(language)
        language2 = ""
        if not problem:
            language2, problem = parse_second_language(
                data.get("language2", ""), language)
        if problem:
            self._send_error_json(HTTPStatus.BAD_REQUEST, problem)
            return
        for key in ("clip_start", "clip_end", *(k for k, _ in _OPTION_SPEC)):
            value = data.get(key)
            if isinstance(value, int):
                try:
                    float(value)
                except OverflowError:
                    self._send_error_json(HTTPStatus.BAD_REQUEST, f"{key} is too large")
                    return
        options, clip_start, clip_end = self._options_from(data.get)
        warning = self._clip_warning(data.get("clip_end"), clip_end)
        try:
            job_id = manager.submit_url(
                url, formats, language, options=options, clip_warning=warning,
                clip_start=clip_start, clip_end=clip_end,
                language2=language2,
                language_model=job_language_model(language, language2))
        except ValueError as e:
            self._send_error_json(HTTPStatus.BAD_REQUEST, str(e))
            return
        except QueueFull as e:
            self._send_error_json(HTTPStatus.SERVICE_UNAVAILABLE, str(e), retry_after=30)
            return
        except OSError as e:
            logger.warning("server: could not create a job: %s", e)
            self._send_error_json(*_storage_error(
                e, HTTPStatus.INTERNAL_SERVER_ERROR, _JOB_STORAGE_FAILED))
            return
        self._send_accepted(job_id, warning)

    def _mcp_dispatch(self) -> None:
        """POST /mcp: one JSON-RPC message in, one JSON response out.

        MCP Streamable HTTP (revision 2025-06-18) without the optional SSE
        stream or session. Auth, the browser guard and the Origin check ran
        in do_POST; the body checks match POST /api/jobs.
        """
        body = self._read_json_body()
        if body is None:
            return  # error already sent (JSON cap exceeded)
        if not is_json_content_type(self.headers.get("Content-Type")):
            # A cross-site form or fetch can send text/plain without a CORS
            # preflight; application/json it cannot.
            self._send_error_json(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "send JSON-RPC with Content-Type: application/json")
            return
        version = self.headers.get("MCP-Protocol-Version")
        if version is not None and version.strip() not in mcp.PROTOCOL_VERSIONS:
            # The spec's rule for an unsupported version header.
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                f"unsupported MCP-Protocol-Version {version.strip()!r}; "
                f"supported: {', '.join(mcp.PROTOCOL_VERSIONS)}")
            return
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            self._send_json(HTTPStatus.BAD_REQUEST, mcp.error_response(
                None, mcp.PARSE_ERROR, "Parse error: body is not JSON"))
            return
        response = mcp.handle(data, self._srv.manager, app_version=__version__,
                              client_address=self.client_address[0],
                              has_password=bool(self._srv.token))
        if response is None:
            # A notification or a client's response: 202 with an explicit
            # empty body, so a keep-alive client does not wait for one.
            self.send_response(HTTPStatus.ACCEPTED)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        # An error that could not be tied to a request id means the body was
        # not a usable request: say so at the HTTP level too.
        status = (HTTPStatus.BAD_REQUEST
                  if "error" in response and response.get("id") is None
                  else HTTPStatus.OK)
        self._send_json(status, response)

    # --- OpenAI-compatible surface -------------------------------------------

    def _openai_models_payload(self) -> dict[str, Any]:
        """A one-entry model list so OpenAI clients can validate the backend.

        ``whisper-1`` is the real API's STT model id. The server ignores the
        requested model (the engine/model is a server-level setting) but
        clients insist on selecting one from this list.
        """
        return {
            "object": "list",
            "data": [{
                "id": "whisper-1",
                "object": "model",
                "created": 0,
                "owned_by": "whisper-transcriber-suite",
            }],
        }

    def _openai_transcribe(self) -> None:
        """POST /v1/audio/transcriptions — synchronous, OpenAI-shaped.

        Streams the multipart upload into the normal job queue, then waits
        for the single worker to finish and renders the transcript in the
        requested ``response_format``. Blocking here is deliberate: the
        OpenAI contract is request/response, and the manager still runs one
        transcription at a time. ThreadingHTTPServer serves other clients
        meanwhile.
        """
        boundary = parse_multipart_filename(
            self.headers.get("Content-Type", ""))
        if not boundary:
            self._reject_openai_post_early(
                HTTPStatus.BAD_REQUEST,
                "Expected multipart/form-data with a 'file' field.",
                param="file")
            return
        # A synchronous request waits for its job; the number of waiters is
        # capped so they can never use every connection slot. The cap is
        # checked before the body is read (so a refused upload is not stored)
        # but a place is taken only once the whole upload is in: a slow upload
        # must not occupy one while it is still sending.
        if self._srv.sync_wait_full():
            self._reject_openai_post_early(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "too many transcriptions are waiting; try again later",
                err_type="server_error", retry_after=30)
            return
        if self._queue_is_full():
            self._reject_openai_post_early(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "too many queued jobs; try again later",
                err_type="server_error", retry_after=30)
            return
        try:
            upload = self._receive_upload(boundary)
        except _UploadError as e:
            self._send_openai_error_close(
                e.status, e.message,
                err_type="server_error" if e.status >= 500 else "invalid_request_error")
            return
        waiting = False
        try:
            try:
                waiting = self._srv.take_sync_wait()
                if not waiting:
                    self._send_openai_error(
                        HTTPStatus.SERVICE_UNAVAILABLE,
                        "too many transcriptions are waiting; try again later",
                        err_type="server_error")
                    return
                queued = self._openai_stage_upload(upload)
            finally:
                # Only the job's own copy is needed during the potentially
                # long wait for the worker. Release the multipart body now.
                with contextlib.suppress(OSError):
                    os.unlink(upload.tmp_path)
            if queued is not None:
                self._openai_wait_and_reply(*queued)
        finally:
            if waiting:
                self._srv.release_sync_wait()

    def _openai_stage_upload(self, upload: _StreamedUpload) -> tuple[Job, str, set[str]] | None:
        """Validate the fields and enqueue the media, or send an error."""
        if (not upload.filename or upload.file_start < 0
                or upload.file_end <= upload.file_start):
            self._send_openai_error(
                HTTPStatus.BAD_REQUEST,
                "Invalid file: no file part in the upload.", param="file")
            return
        fields = upload.fields
        model = str(fields.get("model") or "").strip()
        if not model:
            # Matches the real API, which rejects a missing model.
            self._send_openai_error(
                HTTPStatus.BAD_REQUEST,
                "You must provide a model parameter.", param="model")
            return
        response_format = str(
            fields.get("response_format") or "json").strip().lower()
        if response_format not in OPENAI_RESPONSE_FORMATS:
            self._send_openai_error(
                HTTPStatus.BAD_REQUEST,
                f"Invalid response_format '{response_format}'. Supported "
                "formats: " + ", ".join(OPENAI_RESPONSE_FORMATS) + ".",
                param="response_format")
            return
        timestamps = fields.timestamps if response_format == "verbose_json" else set()
        if "" in timestamps:
            self._send_openai_error(
                HTTPStatus.BAD_REQUEST,
                "Use word or segment for timestamp_granularities[].",
                param=_TIMESTAMP_FIELD)
            return
        language = normalize_language(fields.get("language", ""))
        problem = english_only_problem(language)
        if problem:
            self._send_openai_error(
                HTTPStatus.BAD_REQUEST, problem, param="language")
            return
        manager = self._srv.manager
        try:
            job_id, media_path = manager.submit_upload_stream(
                upload.filename, ["json"], language,
                language_model=job_language_model(language))
        except QueueFull as e:
            self._send_openai_error(
                HTTPStatus.SERVICE_UNAVAILABLE, str(e),
                err_type="server_error", retry_after=30)
            return
        except ValueError as e:
            self._send_openai_error(
                HTTPStatus.BAD_REQUEST, str(e), param="file")
            return
        except OSError as e:
            logger.warning("server: could not create a job: %s", e)
            self._send_openai_error(
                *_storage_error(e, HTTPStatus.INTERNAL_SERVER_ERROR, _JOB_STORAGE_FAILED),
                err_type="server_error")
            return
        try:
            self._copy_range(upload.tmp_path, media_path,
                             upload.file_start, upload.file_end)
        except OSError as e:
            manager.discard(job_id)
            logger.warning("server: could not save upload %s: %s", job_id, e)
            self._send_openai_error(
                *_storage_error(e, HTTPStatus.INTERNAL_SERVER_ERROR,
                                "could not save the upload on the server"),
                err_type="server_error")
            return
        try:
            return manager.enqueue_upload(job_id), response_format, timestamps
        except QueueFull as e:
            manager.discard(job_id)
            self._send_openai_error(HTTPStatus.SERVICE_UNAVAILABLE, str(e), err_type="server_error")
            return None

    def _openai_wait_and_reply(self, queued: Job, response_format: str,
                               timestamps: set[str]) -> None:
        try:
            job = self._wait_for_job(queued)
        except _ClientGone:
            return
        if job is None:
            self._send_openai_error(
                HTTPStatus.SERVICE_UNAVAILABLE, "server is shutting down",
                err_type="server_error")
            return
        if job.status == STATUS_CANCELLED:
            self._send_openai_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "transcription was cancelled", err_type="server_error")
            return
        if job.status == STATUS_ERROR:
            self._send_openai_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                job.error or "transcription failed", err_type="server_error")
            return
        self._openai_send_result(job, response_format, timestamps)

    def _wait_for_job(self, job: Job) -> Job | None:
        """Block until ``job`` is terminal, or the server stops.

        Returns the job, or ``None`` when the manager was stopped first
        (in-process GUI stop / CLI shutdown) so the caller can answer 503
        instead of hanging forever. The Job object reference is kept rather
        than re-looking it up, so terminal-job eviction can't race us.

        A client that hangs up while it waits is noticed within a poll: its
        job is cancelled (nobody is left to read the answer, and a retrying
        client would otherwise leave one waiting handler and one queued job
        per attempt) and :class:`_ClientGone` ends the request.
        """
        manager = self._srv.manager
        while True:
            if job.status in (STATUS_FINISHED, STATUS_ERROR, STATUS_CANCELLED):
                return job
            if manager.stopped:
                return None
            if self._client_gone():
                logger.info("server: client left; cancelling job %s",
                            job.job_id)
                manager.cancel(job.job_id)
                self.close_connection = True
                raise _ClientGone()
            time.sleep(_OPENAI_POLL_INTERVAL_S)

    def _openai_send_result(self, job: Job, response_format: str,
                            timestamps: set[str] | None = None) -> None:
        """Read the job's JSON sidecar and render the requested format."""
        try:
            _path, raw = self._read_job_output(job, "json")
        except FileNotFoundError:
            self._send_openai_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "transcription produced no JSON output",
                err_type="server_error")
            return
        except OSError as e:
            logger.warning("server: could not read the transcript of job %s: %s",
                           job.job_id, e)
            self._send_openai_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "could not read the transcript",
                err_type="server_error")
            return
        try:
            segments = json.loads(raw.decode("utf-8"))
        except ValueError as e:
            logger.warning("server: could not read the transcript of job %s: %s",
                           job.job_id, e)
            self._send_openai_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "could not read the transcript",
                err_type="server_error")
            return
        if not isinstance(segments, list):
            self._send_openai_error(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "transcript output has an unexpected shape",
                err_type="server_error")
            return
        language = job.detected_language or job.language
        if response_format == "text":
            body = openai_full_text(segments, language).encode("utf-8")
            self._send_body(HTTPStatus.OK, body, "text/plain; charset=utf-8")
            return
        if response_format in ("srt", "vtt"):
            try:
                text = get_writer(response_format)(segments, "")
            except (KeyError, TypeError, ValueError) as e:
                self._send_openai_error(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    f"could not render the transcript: {e}",
                    err_type="server_error")
                return
            self._send_body(
                HTTPStatus.OK, text.encode("utf-8"),
                "text/plain; charset=utf-8")
            return
        if response_format == "verbose_json":
            self._send_json(HTTPStatus.OK, build_openai_verbose_json(
                segments, language=language, timestamps=timestamps))
            return
        self._send_json(
            HTTPStatus.OK, {"text": openai_full_text(segments, language)})
