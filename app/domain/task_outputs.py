"""Find the files a finished transcription task really wrote.

``task.output_paths`` is the worker's own list of written files. A re-run
writes ``name (1).srt`` and an output template can move or rename the
outputs, so actions on a finished task (burn-in, export, viewer, "Open
folder") read that list; recomputing ``<source>.<ext>`` is only the
fallback for tasks without one (older history rows).
"""
from __future__ import annotations

import datetime as _dt
import logging
import os
import tempfile
import unicodedata
from collections.abc import Sequence
from typing import Any

logger = logging.getLogger(__name__)


def task_output_with_ext(task: Any, ext: str) -> str | None:
    """The first existing output of *task* ending in *ext* (e.g. ``".srt"``)."""
    for p in getattr(task, "output_paths", None) or ():
        if isinstance(p, str) and p.lower().endswith(ext) and os.path.isfile(p):
            return p
    return None


# Extra ``.json`` files the worker writes NEXT to the transcript. The
# auto-chapters ``<name>.chapters.json`` is listed in ``output_paths`` like
# any output, but it is a list of chapter dicts, not transcript segments.
_SIDECAR_JSON_SUFFIXES = (".chapters.json",)


def is_sidecar_json(path: str) -> bool:
    """True for a ``.json`` that is a sidecar of the transcript, not the transcript."""
    return os.path.basename(str(path)).lower().endswith(_SIDECAR_JSON_SUFFIXES)


def pick_transcript_json(
    paths: Any, source_path: str | None = None, *, must_exist: bool = False
) -> str | None:
    """The transcript ``.json`` among *paths*, never a sidecar; None if there is none.

    Prefers the exact ``<source stem>.json``; else the first non-sidecar
    ``.json`` (a re-run writes ``name (1).json``, a template renames it).
    With *must_exist* a path that is not a file on disk is skipped.
    """
    found = [
        p for p in (paths or ())
        if isinstance(p, str) and p.lower().endswith(".json")
        and (not must_exist or os.path.isfile(p))
    ]
    if source_path:
        want = os.path.splitext(os.path.basename(source_path))[0].lower() + ".json"
        want_norm = unicodedata.normalize("NFC", want)
        for p in found:
            p_norm = unicodedata.normalize("NFC", os.path.basename(p).lower())
            if p_norm == want_norm:
                return p
    return next((p for p in found if not is_sidecar_json(p)), None)


def task_transcript_json(task: Any, *, must_exist: bool = False) -> str | None:
    """The transcript JSON this task wrote (see :func:`pick_transcript_json`)."""
    return pick_transcript_json(
        getattr(task, "output_paths", None),
        getattr(task, "file_path", None),
        must_exist=must_exist,
    )


def task_srt_output(task: Any) -> str | None:
    """The .srt this task really wrote, else ``<source>.srt``; None if neither exists."""
    found = task_output_with_ext(task, ".srt")
    if found is not None:
        return found
    guessed = os.path.splitext(task.file_path)[0] + ".srt"
    return guessed if os.path.isfile(guessed) else None


def task_output_folder(task: Any) -> str:
    """Folder of the task's first existing output, else the source's folder."""
    for p in getattr(task, "output_paths", None) or ():
        if isinstance(p, str) and os.path.isfile(p):
            return os.path.dirname(os.path.abspath(p))
    return os.path.dirname(task.file_path) or "."


def task_output_file(task: Any) -> str | None:
    """The task's first output file that exists, else None (a file Reveal in Finder can select)."""
    for p in getattr(task, "output_paths", None) or ():
        if isinstance(p, str) and os.path.isfile(p):
            return p
    return None


# What a person wants to read first when they open "the transcript" of a row: plain text, then subtitles, then
# documents. JSON is the viewer's file, not something to hand to a text editor, and sidecars never count.
_TRANSCRIPT_OPEN_ORDER = (".txt", ".srt", ".vtt", ".md", ".docx", ".pdf", ".lrc", ".tsv", ".ass")


def pick_openable_transcript(paths: Any) -> str | None:
    """The existing output file to open for "Open transcript"; None when no readable output is on disk."""
    found = [p for p in (paths or ()) if isinstance(p, str) and p and os.path.isfile(p) and not is_sidecar_json(p)]
    for ext in _TRANSCRIPT_OPEN_ORDER:
        for p in found:
            if p.lower().endswith(ext):
                return p
    return next((p for p in found if not p.lower().endswith(".json")), None)


def _output_folder_for_file(file_path: str, template: str = "{base}.{ext}") -> str:
    """Resolve the destination folder for ``file_path`` under ``template``.

    Mirrors ``core.transcriber._render_filename_template``'s path-traversal
    guard without importing ``core.transcriber`` (which pulls in ASR backends).
    """
    abs_file = os.path.abspath(file_path)
    base = os.path.splitext(abs_file)[0]
    base_dir = os.path.dirname(abs_file) or os.path.abspath(".")
    if not template or template == "{base}.{ext}":
        return base_dir

    class _Fmt(dict[str, str]):
        def __missing__(self, key: str) -> str:
            return "{" + key + "}"

    fields = {
        "base": base,
        "ext": "txt",
        "lang": "en",
        "speaker_count": "1",
        "date": _dt.date.today().isoformat(),
    }
    try:
        rendered = template.format_map(_Fmt(fields))
    except (IndexError, KeyError, ValueError, TypeError, AttributeError):
        return base_dir
    try:
        rendered_abs = os.path.abspath(rendered)
        common = os.path.commonpath([base_dir, rendered_abs])
        if os.path.normcase(common) != os.path.normcase(base_dir):
            return base_dir
    except (OSError, ValueError):
        return base_dir
    return os.path.dirname(rendered_abs) or base_dir


def output_folders_for_paths(
    paths: Sequence[str], template: str = "{base}.{ext}",
) -> list[str]:
    """Distinct output folders for ``paths``, preserving first-seen order."""
    folders: list[str] = []
    seen: set[str] = set()
    for path in paths:
        if not path:
            continue
        folder = _output_folder_for_file(path, template)
        key = os.path.normcase(os.path.abspath(folder))
        if key not in seen:
            seen.add(key)
            folders.append(folder)
    return folders


def check_output_folder_writable(folder: str | os.PathLike[str]) -> tuple[bool, str]:
    """Verify ``folder`` exists (creating it if needed) and accepts a temp file.

    Returns ``(True, "")`` when writable, or ``(False, detail)`` with the OS
    error message when the folder cannot be created or written to. Pure Python,
    no Tk.
    """
    try:
        raw = os.fspath(folder)
    except TypeError as exc:
        return False, str(exc)
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        return False, "Invalid output folder path."
    path = os.path.abspath(raw)
    try:
        if not os.path.isdir(path):
            os.makedirs(path, exist_ok=True)
    except (OSError, ValueError) as exc:
        return False, str(exc)
    probe_path: str | None = None
    try:
        fd, probe_path = tempfile.mkstemp(
            prefix=".wts-write-check-", suffix=".tmp", dir=path,
        )
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
    except (OSError, ValueError) as exc:
        return False, str(exc)
    finally:
        if probe_path is not None:
            try:
                os.unlink(probe_path)
            except OSError:
                logger.debug("Could not remove write-check probe %s", probe_path, exc_info=True)
    return True, ""


def check_output_folders_writable(
    folders: Sequence[str | os.PathLike[str]],
) -> tuple[bool, str, str]:
    """Check each distinct folder in ``folders`` in order.

    Returns ``(True, "", "")`` if all are writable, or
    ``(False, failing_folder, detail)`` for the first unwritable folder.
    """
    seen: set[str] = set()
    for folder in folders:
        raw = os.fspath(folder)
        if not isinstance(raw, str):
            return False, str(raw), "Invalid output folder path."
        if not raw.strip() or "\x00" in raw:
            return False, raw, "Invalid output folder path."
        key = os.path.normcase(os.path.abspath(raw))
        if key in seen:
            continue
        seen.add(key)
        ok, detail = check_output_folder_writable(raw)
        if not ok:
            return False, raw, detail
    return True, "", ""
