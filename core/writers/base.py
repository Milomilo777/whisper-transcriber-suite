"""Shared helpers for the writers package."""
from __future__ import annotations

import math
import unicodedata


def time_ticks(seconds: float, ticks_per_second: int) -> int:
    """Quantise a non-negative clock without overflowing the scaling step."""
    if not isinstance(seconds, (int, float)):
        return 0
    try:
        seconds = float(seconds)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(seconds) or seconds < 0:
        return 0
    scaled = seconds * ticks_per_second
    if not math.isfinite(scaled):
        scaled = MAX_SECONDS * ticks_per_second
    return round(scaled)


def fmt_srt_time(seconds: float) -> str:
    """SRT-style ``HH:MM:SS,ms`` (comma decimal mark)."""
    total_ms = time_ticks(seconds, 1000)
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    sec, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{sec:02d},{ms:03d}"


def fmt_vtt_time(seconds: float) -> str:
    """WebVTT ``HH:MM:SS.ms`` (period decimal mark)."""
    return fmt_srt_time(seconds).replace(",", ".")


def fmt_lrc_time(seconds: float) -> str:
    """LRC ``[mm:ss.xx]`` lyric timestamp."""
    # Quantise to integer centiseconds *before* splitting into
    # minutes/seconds — mirroring fmt_srt_time. Rounding the float
    # remainder after divmod (the old approach) let a value just below a
    # whole minute, e.g. 59.996, keep minutes=0 and round the remainder
    # up to "60.00", emitting the illegal "[00:60.00]" (the ss field must
    # be 0-59). Carrying the carry through the divmod rolls it into the
    # next minute -> "[01:00.00]".
    total_cs = time_ticks(seconds, 100)
    minutes, rem_cs = divmod(total_cs, 6000)
    sec, cs = divmod(rem_cs, 100)
    return f"[{minutes:02d}:{sec:02d}.{cs:02d}]"


_LONE_SURROGATES: dict[int, str] = {cp: chr(0xFFFD) for cp in range(0xD800, 0xE000)}


def replace_lone_surrogates(text: str) -> str:
    """*text* with every lone surrogate half replaced by U+FFFD.

    A Python str never holds a valid pair as two code points, so every half found
    is a lone one. ``str.encode("utf-8")`` refuses it, which cost the whole
    output file of every text format; a hand-edited JSON with an escaped half or a file
    name Python could not decode is enough to bring one in. Pure-ASCII text
    returns at once.
    """
    if text.isascii():
        return text
    return text.translate(_LONE_SURROGATES)


# C0 controls that are not whitespace (NUL, BEL, ESC ...) and DEL: invisible in a
# transcript, and a NUL in an SRT stops the app's own importer.
_CONTROL_STRIP: dict[int, None] = dict.fromkeys(
    [*range(0x00, 0x09), *range(0x0E, 0x1C), 0x7F]
)


def unwrapped_text(seg: dict) -> str:
    """Remove only a generated break that did not replace a space.

    Check the two adjacent characters as well as the offset in the stripped
    text because JSON saves trim outer whitespace and editors can move breaks.
    """
    raw = seg.get("text")
    text = "" if raw is None else str(raw)
    marker = seg.get("unspaced_break")
    if isinstance(marker, dict) and text.count("\n") == 1 and "\r" not in text:
        left, right = text.split("\n")
        offset = marker.get("offset")
        if (type(offset) is int and len(left.lstrip()) == offset > 0 and right.strip()
                and marker.get("edge") == left[-1] + right[0]):
            return left + right
    return text


def normalize_text(text: object) -> str:
    """Trim and collapse internal whitespace runs to a single space.

    Non-string values are coerced with ``str()`` first (``None``/missing
    becomes ""): a hand-edited JSON can put a number in ``text``, and the
    bare ``.split()`` this used to call raised AttributeError on it,
    aborting the whole write for that format. Lone surrogates become U+FFFD
    (:func:`replace_lone_surrogates`), so every writer built on this can
    encode its output.
    """
    cleaned = replace_lone_surrogates("" if text is None else str(text))
    return " ".join(cleaned.translate(_CONTROL_STRIP).split())


def normalize_subtitle_text(text: object) -> str:
    """Like :func:`normalize_text`, but preserves explicit line breaks.

    Normalises ``\\r\\n`` and ``\\r`` to ``\\n``, collapses whitespace within
    each line (stripping spaces around breaks), and drops empty or
    whitespace-only lines so multiple breaks collapse into one and a cue
    never contains a blank line. Input without ``\\r`` or ``\\n`` returns
    the exact same string as :func:`normalize_text`.
    """
    raw = "" if text is None else str(text)
    lines = map(normalize_text, raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"))
    return "\n".join(line for line in lines if line)


#: Largest second count a writer accepts (~31,700 years); a bigger finite value is clamped.
MAX_SECONDS = 1e12


def coerce_seconds(value: object, default: float = 0.0) -> float:
    """Best-effort second count from a possibly-malformed segment field.

    Transcript JSON is user-supplied (or hand-edited), so a segment's
    ``start`` / ``end`` may carry ``None``, a non-numeric string
    (``"abc"``), an integer too large for a float (``10**400``), or a
    non-finite float (NaN / Infinity). A bare ``float(...)`` at the
    segment read raised on all of those and dropped that format's whole
    output file, even though every timestamp formatter already clamps
    such values once they arrive as floats. Coerce to *default* instead,
    mirroring the transcript viewer's ``_seg_float``, so one malformed
    segment never takes the rest of the transcript down with it.
    """
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(out):
        return default
    # Finite but absurd (1e308): the time formatters overflow past ~1e305.
    return max(-MAX_SECONDS, min(MAX_SECONDS, out))


# Control characters that are invalid in XML 1.0 (used by DOCX) plus
# the SRT/VTT cue-separator sequence ``-->`` that, when it appears in
# segment text, breaks downstream parsers that interpret it as a
# timecode line.
_XML_ILLEGAL_CHARS = "".join(
    chr(c) for c in list(range(0x00, 0x09)) + [0x0B, 0x0C]
    + list(range(0x0E, 0x20)) + [0x7F]
)
_XML_TRANSLATE: dict[int, str | None] = {
    **{ord(c): None for c in _XML_ILLEGAL_CHARS},
    # A lone surrogate is not a legal XML character either, and lxml cannot
    # encode it (UnicodeEncodeError on save). A Python str never holds a
    # valid pair as two code points, so every one found here is a lone half.
    # U+FFFE and U+FFFF are XML non-characters: lxml refuses them ("All
    # strings must be XML compatible"), so they are replaced the same way.
    **{cp: chr(0xFFFD) for cp in (*range(0xD800, 0xE000), 0xFFFE, 0xFFFF)},
}


def sanitize_for_xml(text: str) -> str:
    """Strip XML 1.0-illegal control characters from ``text`` and replace
    lone surrogates and the non-characters U+FFFE / U+FFFF with U+FFFD.

    Used by the DOCX writer (python-docx raises ValueError on these
    bytes, and lxml cannot encode a surrogate) and by any writer that
    round-trips through an XML layer.
    """
    if not text:
        return ""
    return text.translate(_XML_TRANSLATE)


def escape_cue_separator(text: str) -> str:
    """Replace literal ``-->`` in segment text with a unicode arrow.

    SRT and WebVTT use ``-->`` as the cue-time separator on its own
    line; embedded occurrences in the cue payload confuse the parser
    (some treat the rest of the line as a malformed timecode). The
    unicode arrow ``→`` reads identically and is safe. Used by SRT only:
    SubRip has no escape syntax, so this is the one deliberate text change
    an SRT round trip makes. WebVTT escapes ``>`` instead
    (:func:`escape_vtt_text`) and keeps the text exact.
    """
    if not text:
        return ""
    return text.replace("-->", "→")


def karaoke_tokens(seg: dict) -> list[tuple[dict, str, bool]] | None:
    """Align the segment's ``words`` with its ``text`` for karaoke output.

    Returns ``(word, token, space_before)`` for every usable word, where
    ``token`` is the word's normalised text and ``space_before`` says
    whether the text has whitespace between this token and the previous
    one; or None when the words do not spell the text.

    The transcript viewer edits only ``text``; the per-word list it came
    with keeps the old wording. Writers that render words (VTT/ASS karaoke)
    must then fall back to ``text``, or the correction silently vanishes
    from those formats. Any change of letters, digits or punctuation is
    such an edit. A change of spacing only ("to day" -> "today") keeps the
    words usable: the writer takes its spaces from ``text``, which also
    keeps CJK text (words without spaces) unspaced.
    """
    tokens = _align_karaoke_tokens(seg, preserve_breaks=False)
    if tokens is None:
        return None
    return [(w, token, bool(sep)) for w, token, sep in tokens]


def karaoke_tokens_with_breaks(seg: dict) -> list[tuple[dict, str, str]] | None:
    """Align ``words`` with ``text``, preserving explicit line breaks.

    Returns ``(word, token, sep_before)`` where ``sep_before`` is ``""``,
    ``" "`` or ``"\\n"`` (always ``""`` for the first token), or ``None``
    when the words do not spell the text.
    """
    return _align_karaoke_tokens(seg, preserve_breaks=True)


def _align_karaoke_tokens(seg: dict, *, preserve_breaks: bool) -> list[tuple[dict, str, str]] | None:
    words = seg.get("words") if isinstance(seg, dict) else None
    if not isinstance(words, list) or not words:
        return None
    text = (normalize_subtitle_text(seg.get("text")) if preserve_breaks
            else normalize_text(unwrapped_text(seg)))
    pos = 0
    out: list[tuple[dict, str, str]] = []
    for w in words:
        if not isinstance(w, dict):
            continue
        token = normalize_text(w.get("word"))
        if not token:
            continue
        sep = ""
        if pos < len(text) and text[pos] in (" ", "\n"):
            sep = text[pos]
            pos += 1
        if not text.startswith(token, pos):
            return None
        out.append((w, token, sep if out else ""))
        pos += len(token)
    if not out or pos != len(text):
        return None
    return out


def words_match_text(seg: dict) -> bool:
    """True when the segment's ``words`` still spell its ``text``.

    Only spacing may differ (see :func:`karaoke_tokens`).
    """
    return karaoke_tokens(seg) is not None


def escape_vtt_text(text: str) -> str:
    """Escape ``&``, ``<`` and ``>`` for a WebVTT cue payload.

    WebVTT reads ``<`` as the start of a tag and ``&`` as the start of a
    character reference, so raw ones break the cue in browsers and are
    stripped by parsers. Escaping ``>`` as well also keeps a literal
    ``-->`` out of the payload, which the spec forbids.
    """
    if not text:
        return ""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def speaker_prefix(seg: dict) -> str:
    """Return ``"Speaker N: "`` when the segment carries one, else "".

    Coerces ``speaker`` to str defensively so numeric / non-string
    labels (which the diarisation result occasionally yields when the
    user has hand-edited the JSON) don't AttributeError on ``.strip``.
    """
    raw = seg.get("speaker") if isinstance(seg, dict) else None
    if raw is None or raw == "":
        return ""
    # Collapse whitespace: a newline or tab in a hand-edited label would
    # split a line-based format (txt, lrc, tsv, srt) in two.
    label = normalize_text(raw)
    return f"{label}: " if label else ""


def labelled_text(seg: dict) -> str:
    """The segment's normalised text with its speaker prefix; "" when the
    text is empty, so an empty segment gets no dangling label."""
    text = normalize_text(unwrapped_text(seg)) if isinstance(seg, dict) else ""
    return speaker_prefix(seg) + text if text else ""


def is_rtl_text(text: str) -> bool:
    """True when *text* is mostly right-to-left (Arabic script, Hebrew).

    Strong RTL letters are counted against strong LTR letters (Latin,
    Cyrillic, CJK, ...). A tie goes to the first strong character, the
    paragraph-direction rule of the Unicode bidi algorithm (UAX #9,
    P2/P3). Counting, not only the first letter, keeps a Persian sentence
    that opens with a brand name ("Google ...") right-to-left. Text with
    no strong character (digits, punctuation) counts as left-to-right.
    """
    rtl = ltr = 0
    first = ""
    for ch in text or "":
        kind = unicodedata.bidirectional(ch)
        if kind in ("R", "AL"):
            rtl += 1
            first = first or "R"
        elif kind == "L":
            ltr += 1
            first = first or "L"
    return rtl > ltr or (rtl == ltr and first == "R")


def _cue_identity(seg: object) -> tuple[str, str]:
    """What makes two segments the *same text* for rule 3.

    The raw speaker and the normalised source text, not the rendered
    payload: SRT rewrites a literal ``-->`` to an arrow, so two different
    source texts can render identically. Comparing payloads would drop
    one of them.
    """
    if not isinstance(seg, dict):
        return ("", "")
    return (speaker_prefix(seg), normalize_text(unwrapped_text(seg)))


def prepare_cues(
    segments: list[dict],
    render_text,
    join_text=None,
) -> list[tuple[int, int, str]]:
    """Return subtitle cues with valid, non-zero written durations.

    ``render_text`` builds a cue's final payload from one segment (the
    writers pass their format-specific text escaping). Empty payloads are
    skipped exactly as before. Times are measured in whole milliseconds,
    the precision the SRT/VTT formatters write, so a positive sub-ms
    difference cannot collapse into a zero-length cue.

    A cue whose end is not after its start is given 1000 ms (clipped to
    the next cue's start when that still leaves at least 100 ms). Only a
    next cue beginning at the same time or 1-99 ms later is merged, keeping
    the current start and joining texts in input order. Earlier-starting
    next cues remain separate, in input order, and do not clip this cue. Exact
    duplicate text is written once; differing text is joined by a space.
    ``join_text`` can preserve format-specific structure when merging payloads.
    Duplicates are compared by source text and speaker (see
    :func:`_cue_identity`), not by rendered payload, and a merge chain
    keeps deduplicating against everything already merged. Valid cues are
    untouched.

    Non-dict entries carry no text and are skipped: one hand-edited
    ``null`` in the list must not abort the whole file (the other
    writers already skip them).
    """
    cues: list[list] = []
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        text = render_text(seg)
        if not text:
            continue
        start = coerce_seconds(seg.get("start"))
        end = max(coerce_seconds(seg.get("end"), start), start)
        cues.append([
            max(0, int(round(start * 1000))),
            max(0, int(round(end * 1000))),
            [(_cue_identity(seg), text)],
        ])

    written: list[list] = []
    i = 0
    while i < len(cues):
        start_ms, end_ms, parts = cues[i]
        i += 1
        if end_ms > start_ms:
            written.append([start_ms, end_ms, parts])
            continue
        # A bad cue takes in whatever starts under 100 ms after it. It stays bad
        # until it takes in a valid cue, whose end it then keeps.
        merged = list(parts)
        found_valid = False
        seen = {key for key, _text in merged}
        while i < len(cues) and 0 <= cues[i][0] - start_ms < 100:
            next_start, next_end, next_parts = cues[i]
            i += 1
            for key, text in next_parts:
                if key not in seen:
                    seen.add(key)
                    merged.append((key, text))
            if next_end > next_start:
                end_ms = next_end
                found_valid = True
                break
        if not found_valid:
            end_ms = start_ms + 1000
            if i < len(cues) and cues[i][0] >= start_ms + 100:
                end_ms = min(end_ms, cues[i][0])
        written.append([start_ms, end_ms, merged])

    join_text = join_text or " ".join
    return [
        (start, end, join_text([text for _key, text in parts]))
        for start, end, parts in written
    ]
