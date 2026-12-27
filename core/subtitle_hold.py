"""Plan subtitle end changes without touching speech or word anchors."""
import math
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from core.subtitle_qc import QcLimits, has_visible_text, valid_word_times, visible_length
from core.writers.base import speaker_prefix


def extensions(rows: list[dict], limits: QcLimits, media_end: float | None) -> dict[int, float]:
    """Return replacement ends in seconds, using decimal millisecond boundaries."""
    if media_end is not None and not math.isfinite(media_end):
        return {}
    proposed: dict[int, float] = {}
    starts: list[Decimal] = []
    ends: list[Decimal] = []
    for row in rows:
        start, end = row.get("start", math.nan), row.get("end", math.nan)
        if (type(start) not in (float, int) or type(end) not in (float, int)
                or not 0 <= start < end < math.inf or (starts and Decimal(str(start)) < starts[-1])):
            return {}
        starts.append(Decimal(str(start)))
        ends.append(Decimal(str(end)))

    gap = max(Decimal("0.083"), Decimal(str(limits.min_gap)))
    previous = Decimal(0)
    for i, row in enumerate(rows[:-1]):
        start, end = starts[i], ends[i]
        overlap = start < previous or end > starts[i+1]
        previous = max(previous, end)
        text = row.get("text")
        if (overlap or not isinstance(text, str) or not has_visible_text(text)
                or "translation" in row or "recognized_text" in row
                or ("words" in row and not valid_word_times(row))):
            continue
        count = visible_length(speaker_prefix(row)) + visible_length(text)
        needed = max(Decimal(str(limits.min_duration)), Decimal(count) / Decimal(str(limits.max_cps)))
        if end - start >= needed:
            continue
        target = ((start + needed) * 1000).to_integral_value(ROUND_CEILING)
        cap = min(end + Decimal("0.2"), start + Decimal(str(limits.max_duration)), starts[i+1] - gap)
        if media_end is not None:
            cap = min(cap, Decimal(str(media_end)))
        result = min(target, (cap * 1000).to_integral_value(ROUND_FLOOR)) / 1000
        if result > end:
            proposed[i] = float(result)
    return proposed
