"""Find the files a finished transcription task really wrote.

``task.output_paths`` is the worker's own list of written files. A re-run
writes ``name (1).srt`` and an output template can move or rename the
outputs, so actions on a finished task (burn-in, export, viewer, "Open
folder") read that list; recomputing ``<source>.<ext>`` is only the
fallback for tasks without one (older history rows).
"""
from __future__ import annotations

import os
import secrets
import unicodedata
from collections.abc import Sequence
from typing import Any

from core.paths import windows_io_path
from core import translate_task


def task_transcript_language(task: Any) -> str | None:
    """Return the language of the written words, leaving the speech hint intact."""
    if translate_task.normalise_task(getattr(task, "whisper_task", None)) == translate_task.TASK_TRANSLATE:
        return translate_task.TRANSLATED_LANGUAGE
    return getattr(task, "language", None) or getattr(task, "detected_language", None)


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
    """Guess from the source only for legacy tasks without an output list."""
    if getattr(task, "output_paths", None) is not None:
        return task_output_with_ext(task, ".srt")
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


# What a person wants to read first when they open "the transcript" of a row: plain text, then documents, then
# subtitles, which Windows hands to a player or an audio editor on many computers. JSON is
# the viewer's file, not something to hand to a text editor, and sidecars never count.
_TRANSCRIPT_OPEN_ORDER = (".txt", ".docx", ".pdf", ".md", ".srt", ".vtt", ".lrc", ".tsv", ".ass")


def pick_openable_transcript(paths: Any) -> str | None:
    """The existing output file to open for "Open transcript"; None when no readable output is on disk."""
    found = [p for p in (paths or ()) if isinstance(p, str) and p and os.path.isfile(p) and not is_sidecar_json(p)]
    for ext in _TRANSCRIPT_OPEN_ORDER:
        for p in found:
            if p.lower().endswith(ext):
                return p
    return next((p for p in found if not p.lower().endswith(".json")), None)


def output_folders_for_paths(
    paths: Sequence[str], template: str = "{base}.{ext}", *,
    formats: Sequence[str] = ("srt", "json"), translated: bool = False,
    language: str | None = None, chapters: bool = False,
) -> list[str]:
    """Resolve distinct destinations using the same template as the writer."""
    from core.language_prior import normalize_whisper_language
    from core.paths import render_filename_template
    from core.translate_task import translated_base
    from core.writers import extension_for, supported_formats

    known = supported_formats()
    extensions = [extension_for(fmt) for fmt in formats if fmt in known and fmt != "smtv_docx"]
    if chapters and "json" not in extensions:
        # The sidecar changes only the suffix of the rendered JSON filename.
        extensions.append("json")
    fixed_language = "en" if translated else normalize_whisper_language(language)
    folders: dict[str, str] = {}
    for path in paths:
        if not path:
            continue
        base = os.path.splitext(path)[0]
        if translated:
            base = translated_base(base)
        source_folder = os.path.dirname(os.path.abspath(base))
        if "smtv_docx" in formats or not extensions:
            folders.setdefault(os.path.normcase(source_folder), source_folder)
        for ext in extensions:
            # The final language and speaker count may only be known at export.
            # If they affect a directory, probe its known parent without creating
            # a guessed directory. The writer still checks the final destination.
            candidates = [
                os.path.dirname(os.path.abspath(render_filename_template(
                    template, base=base, ext=ext, lang=fixed_language or lang,
                    speaker_count=count,
                )))
                for lang, count in (("", 0), ("zh", 123))
            ]
            folder = os.path.commonpath(candidates)
            folders.setdefault(os.path.normcase(folder), folder)
    return list(folders.values())


_PROBE_ATTEMPTS = 8


def probe_folder_writable(path: str, prefix: str = ".wts-write-check-") -> None:
    """Create, write and remove one new file in the existing folder ``path``.

    Raises ``OSError`` when the folder refuses it. Not ``tempfile.mkstemp``: on
    Windows it treats PermissionError in a folder whose read-only attribute is
    clear as a name collision and retries up to ``TMP_MAX`` (2**31 - 1) times, so
    a folder that denies writing through its permissions (Program Files for a
    standard user, a share without write access) hung the check for good.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    for _attempt in range(_PROBE_ATTEMPTS):
        probe_path = windows_io_path(os.path.join(path, f"{prefix}{secrets.token_hex(8)}.tmp"))
        try:
            fd = os.open(probe_path, flags, 0o600)
        except FileExistsError:
            continue  # a real name collision: try another name
        try:
            try:
                if os.write(fd, b"ok") != 2:
                    raise OSError("Incomplete output probe write")
            finally:
                os.close(fd)
        finally:
            try:
                os.unlink(probe_path)
            except OSError:
                # A scanner can hold the new file for a moment: try once more so
                # no probe is left in the user's folder, then report the failure.
                try:
                    os.unlink(probe_path)
                except OSError:
                    pass
                raise
        return
    raise OSError(f"Could not create a test file in {path}")


class DiskFullDetail(str):
    """Keep the OS detail and its classification through the asynchronous check."""


def check_output_folder_writable(folder: str | os.PathLike[str]) -> tuple[bool, str]:
    """Create a directory if needed and verify an exclusive temp write and removal."""
    try:
        path = os.fspath(folder)
        if not path.strip() or "\x00" in path:
            return False, "Invalid output folder path."
        os.makedirs(windows_io_path(path), exist_ok=True)
        probe_folder_writable(path)
    except (OSError, ValueError, TypeError) as exc:
        from core.model_manager import _is_disk_full

        if _is_disk_full(exc):
            return False, DiskFullDetail(str(exc))
        if isinstance(exc, OSError) and str(exc.filename).startswith("\\\\?\\") and exc.strerror:
            return False, exc.strerror  # The dialog already names the user's folder.
        return False, str(exc)
    return True, ""


def check_output_folders_writable(
    folders: Sequence[str | os.PathLike[str]],
) -> tuple[bool, str, str]:
    """Return the first failed destination and its OS error, if any."""
    seen: set[str] = set()
    for folder in folders:
        raw = os.fspath(folder)
        key = os.path.normcase(os.path.abspath(raw))
        if key in seen:
            continue
        seen.add(key)
        ok, detail = check_output_folder_writable(raw)
        if not ok:
            return False, raw, detail
    return True, "", ""


def missing_input_file(path: str) -> bool:
    """A missing path, distinct from an existing file we cannot access."""
    if not path:
        return False
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        pass
    return False
