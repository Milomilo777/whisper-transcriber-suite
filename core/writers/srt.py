"""SubRip ``.srt`` writer.

If a segment carries a ``speaker`` field (set by the diarisation
pipeline), the SRT line is prefixed with ``Speaker N: ``. This is
the convention SubRip and most media players accept; downstream
viewers like VLC render it cleanly.
"""
from __future__ import annotations

import re

from .base import (
    escape_cue_separator,
    fmt_srt_time,
    normalize_subtitle_text,
    prepare_cues,
    speaker_prefix,
)


def escape_literal_tags(line: str) -> str:
    # Preserve conventional styling and comparisons without a closing tag.
    return re.sub(
        r"<(?!/?(?:i|b|u|s|font|span|strong|em|br)(?:\s[^<>]*)?/?>)(?=/?[a-z][^<>\n]*>)",
        "<\u2060", line, flags=re.IGNORECASE,
    )


def write(segments: list[dict], audio_path: str = "", *, literal: bool = False) -> str:
    def render_text(seg: dict) -> str:
        if literal:
            # One prevalidated script line. Even whitespace belongs to the author.
            line = seg["text"]
            if not line.strip() or any(ch in line for ch in "\r\n\x00"):
                raise ValueError
            return line
        # escape_cue_separator: literal "-->" in the payload would
        # collide with SRT's own time-code separator and confuse
        # downstream parsers.
        text = escape_cue_separator(normalize_subtitle_text(seg.get("text", "")))
        if not text:
            # An empty payload line ends the cue early in strict parsers
            # and shows nothing; ASS and ELAN skip blank segments too.
            return ""
        # The label is hand-editable too: escape it like the payload, or a
        # "-->" in it adds a second separator to the cue.
        # As in burn_subs.escape_cue_text, interrupt tag syntax with a word joiner.
        line = escape_cue_separator(speaker_prefix(seg)) + text
        return escape_literal_tags(line)

    out: list[str] = []
    for i, (start_ms, end_ms, text) in enumerate(
        prepare_cues(segments, render_text), start=1
    ):
        out.append(f"{i}")
        out.append(
            f"{fmt_srt_time(start_ms / 1000)} --> {fmt_srt_time(end_ms / 1000)}"
        )
        out.append(text)
        out.append("")
    return "\n".join(out)
