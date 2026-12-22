"""Markdown ``.md`` writer.

Layout:

  # <audio basename>

  **HH:MM:SS** Speaker name :  segment text...
  **HH:MM:SS** Speaker name :  next segment...

Speaker prefixes appear only when the segment carries a ``speaker``
field (set by the diarisation pipeline). Without speakers, the
heading is the audio basename and each segment is a single line:

  **HH:MM:SS**  segment text...

A line the user marked as important starts with a star.

Stdlib only.
"""
from __future__ import annotations

import os

from .base import coerce_seconds, fmt_srt_time, normalize_text, replace_lone_surrogates, unwrapped_text


def _fmt_md_time(seconds: float) -> str:
    """``HH:MM:SS`` — drops the millisecond fraction the SRT helper carries."""
    return fmt_srt_time(seconds).split(",")[0]


def _escape_md_heading(title: str) -> str:
    """Strip markdown control characters from a title.

    Without this, a basename like ``[foo](bar)`` renders as a link in
    Markdown and ``# evil-script`` could inject HTML once rendered.
    """
    return (title or "").translate(str.maketrans({
        "[": "", "]": "", "(": "", ")": "",
        "<": "", ">": "", "#": "", "`": "",
    }))


def write(segments: list[dict], audio_path: str = "") -> str:
    title = _escape_md_heading(
        normalize_text(os.path.basename(audio_path)) if audio_path else "Transcript"
    )
    lines: list[str] = [f"# {title}", ""]
    for seg in segments:
        if not isinstance(seg, dict):
            # A hand-edited transcript JSON can carry a null / bare string
            # among the segments; skip it like the other writers do instead
            # of aborting the whole .md on seg.get().
            continue
        text = normalize_text(unwrapped_text(seg))
        if not text:
            continue
        ts = _fmt_md_time(coerce_seconds(seg.get("start")))
        # Defensive str-cast: a hand-edited JSON could carry a
        # numeric speaker label which (seg.get("speaker") or "")
        # used to .strip() on, raising AttributeError on int.
        raw_speaker = seg.get("speaker")
        # " ".join(...split()) also collapses a newline / tab inside a
        # hand-edited label, which would split the markdown line in two
        # (speaker_prefix does the same for the other line-based formats).
        speaker = normalize_text(raw_speaker)
        star = "\u2605 " if seg.get("marked") is True else ""
        if speaker:
            lines.append(f"{star}**{ts}** _{speaker}:_ {text}")
        else:
            lines.append(f"{star}**{ts}** {text}")
        lines.append("")
    # The heading does not pass through normalize_text.
    return replace_lone_surrogates("\n".join(lines)).rstrip() + "\n"
