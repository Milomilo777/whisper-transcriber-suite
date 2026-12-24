"""The newest finished transcription in the history whose transcript is still on disk.

The Transcribe tab's Last result card shows it after a restart: before, "where is the
transcript I made yesterday?" had no answer on the screen.
"""
from __future__ import annotations

import os
from collections.abc import Iterable
from typing import Any

from app.domain.task_outputs import is_sidecar_json
from core import distribution
from core.task import TranscriptionTask, apply_run_options

#: Files of a recording without speech hold nothing, or an empty JSON list.
_EMPTY_BYTES = 4


def _size(path: str) -> int:
    try:
        return os.path.getsize(path) if os.path.isfile(path) else -1
    except (OSError, ValueError):
        return -1


def _of_a_removed_folder(row: dict[str, Any]) -> bool:
    """A job from a phone or another computer: its recording lives in a temporary folder."""
    if distribution.is_store_build():
        return False
    from core.server.jobs import is_staged_history_row

    return is_staged_history_row(row)


def newest_result(rows: Iterable[dict[str, Any]]) -> "tuple[TranscriptionTask, list[str]] | None":
    """``(task, files)`` for the first of ``rows`` (newest first) that finished and left a
    transcript which is still there; None when no row did. Reads the disk, so not for the Tk
    thread: a folder on the network can take seconds to answer."""
    for row in rows:
        source, outputs = row.get("file_path"), row.get("output_paths")
        if row.get("status") != "finished" or not source or not isinstance(outputs, list):
            continue
        if _of_a_removed_folder(row):
            continue
        sizes = {p: _size(p) for p in outputs if isinstance(p, str) and p}
        if not any(size > _EMPTY_BYTES and not is_sidecar_json(p) for p, size in sizes.items()):
            continue
        task = TranscriptionTask(source)
        apply_run_options(task, row.get("run_options"))
        task.whisper_task = row.get("task") or "transcribe"
        task.detected_language = row.get("language") or ""
        task.output_paths = list(sizes)
        task.status = "finished"
        return task, [p for p, size in sizes.items() if size >= 0]
    return None
