"""oTranscribe (.otr) bidirectional file-format converter.

Public API (exactly five names):

    fmt_otr_time(seconds) -> str          # display format M:SS or H:MM:SS
    srt_to_otr(srt_path, media_filename=...) -> str
    whisper_json_to_otr(json_path, media_filename=...) -> str
    otr_to_srt(otr_path) -> str
    segments_to_otr(segments, media_filename=...) -> str

Everything else in this module is private.

The .otr format is a JSON-wrapped HTML transcript; see the helpers below.
The contract for end-time inference in otr_to_srt: for all but the last
segment, end = next segment's start. For the last segment,
end = max(media_time, start + 5.0).

Stdlib only (json, html, html.parser, re, pathlib).
"""
from __future__ import annotations

import html
import json
import math
import re
from html.parser import HTMLParser
from pathlib import Path

__all__ = [
    "fmt_otr_time",
    "srt_to_otr",
    "whisper_json_to_otr",
    "otr_to_srt",
    "segments_to_otr",
]

NBSP = " "


# A hand-edited .otr / transcription .json can carry a lone surrogate half as a
# JSON \ud83d escape. str.encode("utf-8") refuses it, so an unconverted one
# would fail the whole output write; mirror core.writers.base and replace every
# half with U+FFFD (core.integrations must stay stdlib-only: core.writers.otr
# imports this module, so core.writers.base cannot be imported from here).
_LONE_SURROGATES = {c: "\ufffd" for c in range(0xD800, 0xE000)}


def _no_lone_surrogates(text: str) -> str:
    return text if text.isascii() else text.translate(_LONE_SURROGATES)


def _safe_seconds(value: object, default: float = 0.0) -> float:
    """Coerce a possibly-malformed timestamp to a finite float.

    A hand-edited ``.json`` / ``.otr`` can carry ``None``, a non-numeric
    string (``"abc"``), an integer too large for a float, or a non-finite
    value (NaN / Infinity). A bare ``float()`` / ``int()`` on those raised
    and aborted the whole export; clamp to *default* instead, mirroring
    ``core.writers.base.coerce_seconds``.
    """
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    return out if math.isfinite(out) else default


def fmt_otr_time(seconds: float) -> str:
    """oTranscribe display format. < 1 hour: 'M:SS'. >= 1 hour: 'H:MM:SS'.

    No zero-padding on the leading hour or minute, two-digit minutes/seconds
    elsewhere. Matches src/js/app/timestamps.js in the oTranscribe repo.
    """
    s = int(_safe_seconds(seconds))
    if s < 0:
        s = 0
    h = s // 3600
    m = (s % 3600) // 60
    sec = s % 60
    if h:
        return f"{h}:{m:02}:{sec:02}"
    return f"{m}:{sec:02}"


def _srt_milliseconds(seconds: float) -> int:
    try:
        total_ms = int(round(_safe_seconds(seconds) * 1000))
    except OverflowError:
        total_ms = 0
    return max(0, total_ms)


def _fmt_srt_time(seconds: float) -> str:
    total_ms = _srt_milliseconds(seconds)
    h = total_ms // 3_600_000
    m = (total_ms % 3_600_000) // 60_000
    s = (total_ms % 60_000) // 1000
    ms = total_ms % 1000
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


_SRT_CLOCK = r"(?:(\d+)[:：])?(\d+)[:：](\d+)(?:[,.،，．](\d+))?"
_SRT_TS = re.compile(_SRT_CLOCK + r"\s*-->\s*" + _SRT_CLOCK + r"(?![\d,.،，．])")


def _fraction_ms(digits: str | None) -> int:
    # Match core.convert's decimal clocks, while still rejecting corrupt
    # fields thousands of digits long before truncating to milliseconds.
    if digits and len(digits) > 1000:
        raise ValueError("Invalid SRT fraction")
    return int(((digits or "") + "000")[:3])


def _cue_lines(block: str):
    """Split compact cues without mistaking an arrow in dialogue for a clock."""
    lines: list[str] = []
    index = None
    width = 0
    consecutive = False
    for line in block.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        if not lines:
            if stripped.isascii() and stripped.isdigit() and len(stripped) <= 18:
                index = int(stripped)
                width = len(stripped) if stripped.startswith("0") else 0
            if "-->" not in line:
                continue
        elif _SRT_TS.match(stripped.lstrip("\ufeff\u200b\u200e\u200f")):
            # Treat a consecutive ASCII index as numbering after speech.
            # Keep a sole numeric payload until the sequence is established.
            if index is not None:
                index += 1
                expected = str(index).zfill(width)
                if (len(lines) > 2 or consecutive or expected.startswith("0")) and lines[-1].strip() == expected:
                    lines.pop()
                    consecutive = True
                else:
                    index = None
            yield lines
            lines = []
        lines.append(line)
    yield lines  # An unreadable block still counts toward the skipped total.


def _parse_srt(text: str, path: str = ""):
    """Yield (start_seconds, end_seconds, body) tuples from SRT text."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return
    blocks = re.split(r"\n\s*\n+", text)
    from ..convert import _skip

    for number, lines in enumerate((cue for block in blocks for cue in _cue_lines(block)), 1):
        m = _SRT_TS.search(lines[0]) if lines else None
        if not m or len(lines) < 2:
            _skip(f"{Path(path).name} #{number}")
            continue
        try:
            start = (
                int(m.group(1) or 0) * 3600
                + int(m.group(2)) * 60
                + int(m.group(3))
                + _fraction_ms(m.group(4)) / 1000.0
            )
            end = (
                int(m.group(5) or 0) * 3600
                + int(m.group(6)) * 60
                + int(m.group(7))
                + _fraction_ms(m.group(8)) / 1000.0
            )
        except (ValueError, OverflowError):
            # digit strings past Python's int limit (or too big for a float):
            # not a usable timecode, skip this cue and keep the rest
            _skip(f"{Path(path).name} #{number}")
            continue
        body_lines = lines[1:]
        body = " ".join(ln.strip() for ln in body_lines).strip()
        if body:
            yield (start, end, body)


def _segments_to_otr_string(
    segments, media_filename: str = "", media_time: float = 0.0
) -> str:
    """Build the .otr JSON string from a sequence of (start, end, body)."""
    paragraphs = []
    for start, _end, body in segments:
        # Coerce both fields: segments_to_otr feeds this raw writer-shaped
        # dicts, which a hand-edited JSON can leave malformed.
        secs = _safe_seconds(start)
        body_text = ("" if body is None else str(body)).strip()
        if not body_text:
            continue
        ts = f"{secs:.3f}"
        display = fmt_otr_time(secs)
        body_html = html.escape(body_text)
        paragraphs.append(
            f'<p><span class="timestamp" contenteditable="false" '
            f'data-timestamp="{ts}">{display}</span>{NBSP}{body_html}</p>'
        )
    text_html = "".join(paragraphs).replace("\n", " ").replace("\r", " ")
    payload = {
        "text": text_html,
        "media": Path(media_filename).name if media_filename else "",
        "media-source": "",
        "media-time": _safe_seconds(media_time),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def srt_to_otr(srt_path: str, media_filename: str = "") -> str:
    """Read an SRT file at *srt_path*, return its .otr JSON as a string.

    The output is UTF-8 safe (``ensure_ascii=False``). Pass *media_filename*
    so the .otr's "media" field shows the source filename's basename in
    oTranscribe; only the basename is used.
    """
    with open(srt_path, "r", encoding="utf-8-sig") as f:
        text = f.read()
    segments = list(_parse_srt(text, srt_path))
    return _segments_to_otr_string(segments, media_filename)


def whisper_json_to_otr(json_path: str, media_filename: str = "") -> str:
    """Read this app's JSON output (a list of {start, end, text} dicts) at
    *json_path* and return the .otr JSON string. Same output schema as
    ``srt_to_otr``.
    """
    # utf-8-sig: a JSON saved by an editor that adds a BOM must load too
    # (the two sibling readers already accept one).
    # The JSON decoder detects UTF-8/16/32 and optional byte-order marks.
    with open(json_path, "rb") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(
            f"Expected a JSON array of segments at {json_path}; got {type(data).__name__}"
        )
    segments = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        start = _safe_seconds(entry.get("start", 0.0))
        end = _safe_seconds(entry.get("end"), start)
        raw_text = entry.get("text")
        # A hand-edited JSON can hold a lone surrogate half as a \ud800-style
        # escape; the returned .otr text must stay UTF-8 encodable.
        body = _no_lone_surrogates("" if raw_text is None else str(raw_text)).strip()
        if body:
            segments.append((start, end, body))
    return _segments_to_otr_string(segments, media_filename)


def segments_to_otr(segments, media_filename: str = "") -> str:
    """Build the .otr JSON string from writer-shaped segments.

    Accepts the same ``{start, end, text}`` dict shape every
    ``core.writers`` text writer consumes (this is what lets
    ``core.writers.otr`` — and so ``core.convert``'s generic
    "convert to any format" picker — offer .otr as an EMIT target
    alongside ``srt_to_otr``/``whisper_json_to_otr``'s existing
    file-based entry points). Only ``start`` and ``text`` are read;
    ``end`` has no separate representation in the .otr format itself.
    """
    triples = (
        (seg.get("start", 0.0), seg.get("end"), seg.get("text", ""))
        for seg in segments
        if isinstance(seg, dict)
    )
    return _segments_to_otr_string(triples, media_filename)


class _OtrParser(HTMLParser):
    """Walk an .otr text HTML payload into a list of (start_seconds, body)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.segments: list[tuple[float, str]] = []
        self._current_start = None  # type: float | None
        self._buffer: list[str] = []
        self._in_timestamp = False
        # Text typed in oTranscribe without a timestamp (a paragraph of its
        # own) has no start; it is kept with the previous cue, or at 0.0
        # when nothing came before it.
        self._untimed = False

    def _flush(self) -> None:
        if self._current_start is None:
            return
        body = "".join(self._buffer).strip().lstrip(NBSP + " \t").strip()
        if self._untimed and self.segments and body:
            start, prev = self.segments[-1]
            self.segments[-1] = (start, f"{prev}\n{body}" if prev else body)
        else:
            self.segments.append((self._current_start, body))
        self._current_start = None
        self._buffer = []
        self._untimed = False

    def _body_break(self) -> None:
        # A Shift+Enter line break (<br>) inside a paragraph: the words on
        # either side must stay separated in the exported cue body.
        if self._current_start is not None and not self._in_timestamp:
            self._buffer.append(" ")

    def handle_starttag(self, tag, attrs):
        if tag == "span":
            attrs_dict = dict(attrs)
            if "timestamp" in re.split(r"[ \t\n\f\r]+", attrs_dict.get("class") or ""):
                self._flush()
                ts_raw = attrs_dict.get("data-timestamp") or "0"
                # _safe_seconds also rejects NaN/Infinity, which float()
                # happily parsed out of a corrupt data-timestamp and then
                # crashed the SRT formatter on.
                self._current_start = _safe_seconds(ts_raw)
                self._in_timestamp = True
        elif tag == "br":
            self._body_break()
        # Any other tag inside body keeps adding text via handle_data.

    def handle_endtag(self, tag):
        if tag == "span" and self._in_timestamp:
            self._in_timestamp = False
        elif tag == "p":
            self._flush()

    def handle_startendtag(self, tag, attrs):
        # Self-closing <br/> inside the body still separates the words.
        if tag == "br":
            self._body_break()

    def handle_data(self, data):
        if self._in_timestamp:
            return
        if self._current_start is None:
            if not data.strip(NBSP + " \t\r\n"):
                return
            self._current_start = self.segments[-1][0] if self.segments else 0.0
            self._untimed = True
        self._buffer.append(data)

    def finalize(self):
        self._flush()


def otr_to_segments(otr_path: str) -> list[dict]:
    """Read an .otr file without interpreting its decoded text as subtitle syntax.

    End times are inferred:
      * for all but the last segment, end = next segment's start;
      * for the last segment, end = max(media_time, start + 5.0).
    """
    with open(otr_path, "rb") as f:
        payload = json.load(f)
    return _otr_segments(payload, otr_path)


def _otr_segments(payload: object, otr_path: str) -> list[dict]:
    if not isinstance(payload, dict):
        raise ValueError(f"{otr_path} is not a JSON object")
    text_html = payload.get("text") or ""
    if not isinstance(text_html, str):
        # A hand-edited / corrupt .otr can carry a non-string here (a
        # number, list, ...); parser.feed() would raise TypeError and
        # abort the whole import. There are no cues to extract, so treat
        # it as empty.
        text_html = ""
    # A hand-edited / corrupt media-time ("abc", null, Infinity) must not
    # abort the import; it only seeds the last cue's end.
    media_time = _safe_seconds(payload.get("media-time"))

    parser = _OtrParser()
    parser.feed(text_html)
    parser.finalize()
    segments = [(s, b) for s, b in parser.segments if b]

    result: list[dict] = []
    for i, (start, body) in enumerate(segments):
        if i + 1 < len(segments):
            end = segments[i + 1][0]
        else:
            end = max(media_time, start + 5.0)
        if end <= start:
            end = start + 5.0
        # Keep the importer's existing millisecond precision and overflow
        # handling without routing any decoded body text through SRT.
        result.append({"start": _srt_milliseconds(start) / 1000,
                       "end": _srt_milliseconds(end) / 1000,
                       "text": _no_lone_surrogates(body)})
    return result


def otr_to_srt(otr_path: str) -> str:
    """Read an .otr file at *otr_path* and return SRT text."""
    out_lines = [
        f"{i + 1}\n{_fmt_srt_time(segment['start'])} --> {_fmt_srt_time(segment['end'])}\n"
        f"{segment['text']}\n"
        for i, segment in enumerate(otr_to_segments(otr_path))
    ]
    return "\n".join(out_lines)
