"""Session-only accepted lines. A changed prefix invalidates every reader's cursor."""
from __future__ import annotations

import math
from typing import Any

Cue = tuple[float, float, str]


def accept(job: Any, first: int, items: list[Any]) -> None:
    lines: list[Cue] = getattr(job, "draft_cues", [])
    if type(first) is not int or not 0 <= first <= len(lines):
        return
    batch = []
    for start, end, text in items:
        if not isinstance(text, str) or not math.isfinite(start) or not math.isfinite(end):
            return
        batch.append((start, end, text))
    if first < len(lines) or not first:
        lines = lines[:first]
    lines.extend(batch)
    job.draft_cues = lines


def plain_text(job: Any) -> str:
    return "\n".join(text for _, _, text in getattr(job, "draft_cues", ()))
