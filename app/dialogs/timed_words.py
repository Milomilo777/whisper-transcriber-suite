"""Timed word commands for the transcript viewer."""
from __future__ import annotations

import os
from decimal import Decimal
from functools import partial
from tkinter import filedialog, messagebox
from typing import Any

from app.dialogs import viewer_exports
from app.i18n import _
from app.widgets.error_dialog import show_error
from app.widgets.notice import notify
from core.paths import save_suggestion
from core.writers import srt as subrip
from core.writers.base import MAX_SECONDS, time_ticks
from core import segment_ops as ops, subtitle_qc as qc, subtitle_split as split
from core.corrections import _word_spans


def _milliseconds(start: float, end: float) -> Decimal:
    # Compare decimal transcript clocks before rounding either endpoint.
    return (Decimal(str(end)) - Decimal(str(start))) * 1000


def validate(rows: list[dict], *, editing: bool = False) -> None:
    if not rows:
        raise ValueError
    last = 0
    metadata = None
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("text"), str)
                or row.get("translation") or not qc.valid_word_times(row, positive=True)
                or row["start"] < last or (editing and not _word_spans(row["text"], row["words"]))):
            raise ValueError
        last = row["end"]
        if editing:
            if ("id" in row or "cue_id" in row or row["text"].splitlines() != [row["text"]]
                    or any(row.get(k) for k in (
                    "marked", "suspect", "suspect_reason", "unspaced_break", "recognized_text", "split_boundary",
                    "hangul_continuation", "space_after", "space_before"))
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
    if not spans or len(spans) < 2 or _milliseconds(left["end"], right["start"]) > 500:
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
        shown = viewer.__dict__.get("filtered_indices", ())
        return 0 <= i < len(revision) - 1 and i in shown and i + 1 in shown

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


def render(rows: list[dict], *, srt: bool = False) -> bytes:
    validate(rows)
    subtitles = []
    lines = ["cue\tword_index\tstart_ms\tend_ms\tword\tprobability"]
    for i, row in enumerate(rows, 1):
        for j, word in enumerate(row["words"], 1):
            a, b = (time_ticks(word[k], 1000) for k in ("start", "end"))
            if b <= a or word["end"] > MAX_SECONDS:
                raise ValueError
            if srt:
                duration = _milliseconds(word["start"], word["end"])
                if b - a < 50 or duration < 50 or not qc.has_visible_text(word["word"]):
                    raise ValueError
                subtitles.append(dict(start=a / 1000, end=b / 1000, text=word["word"].strip()))
                continue
            value = word.get("probability")
            score = str(value) if type(value) in (int, float) and 0 <= value <= 1 else ""
            cell = word["word"].replace("\\", "\\\\").replace("\t", "\\t").replace("\r", "\\r").replace("\n", "\\n")
            lines.append(f"{i}\t{j}\t{a}\t{b}\t'{cell}\t{score}")
    if srt:
        return subrip.write(subtitles).encode()
    return ("\n".join(lines) + "\n").encode()


def export(viewer: Any, *, srt: bool = False) -> None:
    if viewer._closing:
        return
    ext = ".srt" if srt else ".tsv"
    stem = os.path.splitext(viewer.json_path)[0]
    rows = viewer.segments
    path = filedialog.asksaveasfilename(
        parent=viewer, title=_("Export"), initialdir=os.path.dirname(stem),
        initialfile=save_suggestion(os.path.basename(stem), ".words" + ext),
        defaultextension=ext, filetypes=[(ext[1:].upper(), "*" + ext)], confirmoverwrite=False,
    )
    if not path or viewer._closing or viewer.segments is not rows:
        return
    if not path.lower().endswith(ext):
        path += ext
    error: Exception | None = None

    def work() -> None:
        nonlocal error
        try:
            with viewer_exports.responsive_threads():
                viewer_exports.write_atomically(path, render(rows, srt=srt), create_only=True)
        except Exception as exc:
            error = exc

    def done() -> None:
        parent = viewer.master if viewer._closing else viewer
        if isinstance(error, FileExistsError):
            show_error(parent, _("Save failed"), _("That file already exists. Choose another name."))
        elif isinstance(error, (ValueError, OverflowError)):
            notify(parent, _("Complete word times are needed."), "warning")
        elif error:
            show_error(parent, _("Save failed"), os.path.basename(path), detail=str(error))
        else:
            notify(parent, _("Saved {name}", name=os.path.basename(path)), "info")

    viewer._run_file_job(work, "word-export", done, path)


def _pauses(row: dict) -> list[dict]:
    text = row["text"]
    edges = split._word_edges(row, text, row["start"], row["end"])
    if edges is None:
        raise ValueError
    cuts = sorted(i for group in split._cuts(text, edges) for i in group
                  if _milliseconds(edges[i][1], edges[i][2]) >= 2000)
    parts = []
    # Work backwards so the remaining offsets still refer to the original text.
    for offset in reversed(cuts):
        row, tail = ops.split_viewer_cue(row, offset)
        parts.append(tail)
    return [row, *reversed(parts)]


def can_regroup(rows: list[dict]) -> bool:
    try:
        validate(rows, editing=True)
    except (ValueError, OverflowError):
        return False
    return True


def regroup(rows: list[dict], language: str | None) -> list[dict]:
    if not 2 <= len(rows) <= 100:
        raise ValueError
    validate(rows, editing=True)
    merged = [rows[0]]
    for row in rows[1:]:
        last = merged[-1]
        if (_milliseconds(last["end"], row["start"]) <= 200
                and not last["text"].rstrip().rstrip('”’」』»")').endswith(tuple(split._SENTENCE))):
            merged[-1] = ops.join_viewer_cues(last, row)
        else:
            merged.append(row)
    divided = [part for row in merged for part in _pauses(row)]
    result = split.split_long_cues(divided, language, preserve_timing=True)
    proposed = result.wrapped()
    validate(proposed)
    if (result.estimated or _content(proposed) != _content(rows)
            or any(issue.severity == "error" for issue in qc.check_segments(proposed, language=language))):
        raise ValueError
    return proposed


def preview(viewer: Any, revision: list[dict], lines: list[int], language: str | None) -> None:
    def current() -> bool:
        return (not viewer._closing and viewer.segments is revision
                and set(lines).issubset(viewer.filtered_indices))

    if not current() or lines != list(range(lines[0], lines[-1] + 1)):
        return
    start, stop = lines[0], lines[-1] + 1
    rows = revision[start:stop]
    try:
        proposed = regroup(rows, language)
    except (ValueError, OverflowError):
        proposed = rows
    if proposed == rows:
        notify(viewer, _("No subtitles were changed."), "info")
        return
    updated = [*revision[:start], *proposed, *revision[stop:]]
    ops.discard_stale_split_edges(updated)
    if updated[:start] != revision[:start] or updated[start + len(proposed):] != revision[stop:]:
        notify(viewer, _("No subtitles were changed."), "info")
        return
    title = _("Regroup selected lines…")
    question = _("Change {before} lines to {after}?", before=len(rows), after=len(proposed))
    if messagebox.askyesno(title, question, parent=viewer) and current():
        viewer._apply_edit(updated, title)
