"""Timed word commands for the transcript viewer."""
from __future__ import annotations

from functools import partial
from typing import Any

from app.i18n import _
from core import segment_ops as ops, subtitle_qc as qc
from core.corrections import _word_spans


def validate(rows: list[dict], *, editing: bool = False) -> None:
    if not rows:
        raise ValueError
    last = 0
    metadata = None
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("text"), str)
                or row.get("translation") or not qc.valid_word_times(row, positive=True)
                or row["start"] < last or not _word_spans(row["text"], row["words"])):
            raise ValueError
        last = row["end"]
        if editing:
            if (len(row["text"].splitlines()) != 1 or any(row.get(k) for k in (
                    "marked", "suspect", "unspaced_break", "recognized_text", "split_boundary",
                    "hangul_continuation", "space_after", "space_before", "id", "cue_id"))
                    or any(w.get(k) not in (None, "", row.get(k))
                           for w in row["words"] for k in ("speaker", "language"))):
                raise ValueError
            fields = {k: v for k, v in row.items() if k not in ("start", "end", "text", "words")}
            if metadata is not None and fields != metadata:
                raise ValueError
            metadata = fields


def _content(rows: list[dict]) -> tuple:
    return (rows[0]["start"], rows[-1]["end"], "".join("".join(r["text"].split()) for r in rows),
            [w for r in rows for w in r.get("words", [])])


def move(rows: list[dict], previous: bool) -> list[dict]:
    validate(rows, editing=True)
    left, right = rows
    donor = right if previous else left
    spans = _word_spans(donor["text"], donor["words"])
    if not spans or len(spans) < 2 or right["start"] - left["end"] > 0.5:
        raise ValueError
    a, b = ops.split_viewer_cue(donor, spans[1 if previous else -1][0])
    result = [ops.join_viewer_cues(left, a), b] if previous else [a, ops.join_viewer_cues(b, right)]
    if (_content(rows) != _content(result) or result[0]["end"] != result[0]["words"][-1]["end"]
            or result[1]["start"] != result[1]["words"][0]["start"]):
        raise ValueError
    return result


def add_moves(viewer: Any, menu: Any, index: int) -> None:
    revision = viewer.segments

    def visible(i: int) -> bool:
        return (0 <= i < len(revision) - 1 and i in viewer.filtered_indices
                and i + 1 in viewer.filtered_indices)

    def apply(i: int, pair: list[dict], title: str) -> None:
        if viewer.segments is revision and visible(i):
            viewer._apply_edit([*revision[:i], *pair, *revision[i + 2:]], title)

    for start, label in ((index - 1, _("Move first word to previous line")),
                         (index, _("Move last word to next line"))):
        if not visible(start):
            continue
        try:
            result = move(revision[start:start + 2], start < index)
        except (ValueError, OverflowError):
            continue
        menu.add_command(label=label, command=partial(apply, start, result, label))
