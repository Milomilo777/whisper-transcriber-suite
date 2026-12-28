"""LRC lyric writer: ``[mm:ss.xx]`` per segment with the audio file name."""
from __future__ import annotations

import os
import re

from .base import coerce_seconds, fmt_lrc_time, labelled_text, normalize_text


def write(segments: list[dict], audio_path: str = "") -> str:
    lines: list[str] = []
    if audio_path:
        title = os.path.splitext(os.path.basename(audio_path))[0]
        # LRC has no escape for "]" inside a tag: a bracket in the name
        # would end the ti tag there and push the rest into the body as a
        # stray lyric line, so drop the brackets (the md heading does the
        # same for its markup).
        title = title.replace("[", "").replace("]", "")
        # A newline / control character in the name (legal on macOS and
        # Linux) would split the tag line in two, leaving the tail as a
        # stray lyric line; collapse it like the md heading does.
        title = normalize_text(title)
        lines.append(f"[ti:{title}]")
    for seg in segments:
        if not isinstance(seg, dict):
            # A hand-edited transcript JSON can carry a null / bare string
            # among the segments; skip it like the other writers do instead
            # of aborting the whole .lrc on seg.get().
            continue
        # coerce_seconds: clamp a malformed start (None / non-numeric /
        # non-finite) instead of aborting the whole .lrc.
        start = coerce_seconds(seg.get("start"))
        body = labelled_text(seg)
        # Adjacent clock tags repeat the lyric. A fullwidth bracket stays visible.
        if re.match(r"\[\s*[+-]?\d+:\s*\d+(?:[.,:]\d+)?\s*\]", body):
            body = "［" + body[1:]
        lines.append(f"{fmt_lrc_time(start)}{body}")
    return "\n".join(lines) + "\n"
