"""Bounded local recording discovery. Run on a worker, including the history lookup."""
from __future__ import annotations

import json
import logging
import os
import re
import stat
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.burn_subs import SUBBED_STEM_RE
from core.history import HistoryDB
from core.paths import render_filename_template, too_long_for_windows
from core.translate_task import TRANSLATED_LANGUAGE, translated_base
from core.watcher import is_download_intermediate, is_media_file

MAX_FILES = 1000
_MAX_ENTRIES = 200_000
_MAX_DEPTH = 16
# OFFLINE, RECALL_ON_OPEN and RECALL_ON_DATA_ACCESS. Even is_media_file
# reads the first byte of a .ts, so this must precede the extension check.
_RECALL = 0x1000 | 0x40000 | 0x400000
_REPARSE = 0x400
_HIDDEN_SYSTEM = 0x2 | 0x4
logger = logging.getLogger(__name__)


@dataclass
class ScanResult:
    files: list[str] = field(default_factory=list)
    nested: set[str] = field(default_factory=set)
    done: set[str] = field(default_factory=set)
    unreadable: list[str] = field(default_factory=list)
    too_long: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)
    capped: bool = False
    history_failed: bool = False

    def selected(self, include_subfolders: bool = True, skip_done: bool = True) -> list[str]:
        return [p for p in self.files if (include_subfolders or p not in self.nested)
                and (not skip_done or p not in self.done)][:MAX_FILES]


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _natural(path: str) -> list[str | int]:
    return [int(part) if i % 2 else part.casefold()
            for i, part in enumerate(re.split(r"(\d+)", path))]


def _unavailable(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & (_REPARSE | _RECALL))


def is_local_file(path: str) -> bool:
    """Check the file itself. Its parent can be a chosen alias or a mount."""
    try:
        info = os.lstat(path)
        return stat.S_ISREG(info.st_mode) and not _unavailable(info)
    except (OSError, ValueError):
        return False


def source_key(path: str) -> tuple[int, int] | str:
    """Cache physical aliases in the input checker, never stat pairs on Tk."""
    try:
        info = os.stat(path)
        if info.st_ino:
            return (info.st_dev, info.st_ino)
    except OSError:
        pass
    return _key(path)


def _transcript(path: str, folder: str) -> bool:
    try:
        # A filename template can introduce directories below the recording.
        # Apply the same link policy here as during recursive discovery.
        if os.path.dirname(path) != folder:
            parent = Path(folder)
            for part in Path(path).relative_to(parent).parts[:-1]:
                parent /= part
                if part == ".." or _unavailable(os.lstat(parent)):
                    return False
        if not is_local_file(path):
            return False
        with open(path, encoding="utf-8-sig") as stream:
            # The writer emits a top-level array. Check the entire file one
            # cue at a time, so long lectures need no large in-memory copy.
            chunk = 65536
            buf = stream.read(chunk).lstrip()
            if buf.startswith("{"):
                # Also accept the older segments wrapper.
                limit = 16 * 1024 * 1024
                rest = stream.read(limit + 1)
                if len(rest) > limit:
                    return False
                segments = json.loads(buf + rest).get("segments")
                return isinstance(segments, list) and all(
                    isinstance(row, dict) and isinstance(row.get("text"), str) for row in segments
                )
            if not buf.startswith("["):
                return False
            decoder = json.JSONDecoder()
            while True:
                buf = buf[1:].lstrip()  # opening bracket or separator
                while True:
                    try:
                        cue, end = decoder.raw_decode(buf)
                        break
                    except json.JSONDecodeError:
                        more = stream.read(chunk)
                        if not more or len(buf) > 1024 * 1024:
                            return False
                        buf = (buf + more).lstrip()
                if not (isinstance(cue, dict) and isinstance(cue.get("text"), str)
                        and all(type(cue.get(t)) in (int, float) for t in ("start", "end"))):
                    return False
                buf = buf[end:].lstrip()
                while not buf:
                    more = stream.read(chunk)
                    if not more:
                        return False
                    buf = more.lstrip()
                if buf.startswith("]"):
                    return not buf[1:].strip() and not any(s.strip() for s in iter(lambda: stream.read(chunk), ""))
                if not buf.startswith(","):
                    return False
    except (OSError, ValueError, RecursionError):
        return False


def _history_paths(path: str, outputs: dict[str, list[str]], aliases: dict[Path, set[Path]]) -> Iterable[str]:
    yield from outputs.get(_key(path), ())
    if outputs and aliases:
        # Older jobs may have recorded the chosen spelling. Translate only
        # scanned paths, without probing every historical source on disk.
        source = Path(path)
        for parent in source.parents:
            for alias in aliases.get(parent, ()):
                yield from outputs.get(_key(str(alias / source.relative_to(parent))), ())


def _has_transcript(path: str, outputs: Iterable[str], config: Mapping[str, Any]) -> bool:
    folder = os.path.dirname(path)
    if any(is_local_file(p) for p in outputs):
        return True
    base = os.path.splitext(path)[0]
    template = str(config.get("output_filename_template") or "{base}.{ext}")
    stems = [(base, str(config.get("language") or ""))]
    if config.get("translate_to_english"):
        stems.append((translated_base(base), TRANSLATED_LANGUAGE))
    for stem, language in stems:
        if _transcript(stem + ".json", folder):
            return True
        if template != "{base}.{ext}" and "{base}" in template:
            candidate = render_filename_template(template, base=stem, ext="json", lang=language)
            if (candidate != stem + ".json" and candidate.lower().endswith(".json")
                    and _transcript(candidate, folder)):
                return True
    return False


def scan(
    folders: Iterable[str], *, files: Iterable[str] = (), history: HistoryDB | None = None,
    config: Mapping[str, Any] | None = None, cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[int], None] | None = None,
) -> ScanResult:
    """Scan several roots as one batch. Explicit roots always count as top-level."""
    result = ScanResult()
    seen: set[str] = set()
    visited: set[str] = set()
    remaining = _MAX_ENTRIES

    def failed(path: str) -> None:
        (result.too_long if too_long_for_windows(path) else result.unreadable).append(path)

    roots: dict[str, str] = {}
    aliases: dict[Path, set[Path]] = {}
    for chosen in folders:
        if cancelled():
            return result
        try:
            root = os.path.realpath(chosen, strict=True)
        except (OSError, ValueError):
            failed(chosen)
            continue
        roots[_key(root)] = root
        if _key(root) != _key(chosen):
            aliases.setdefault(Path(root), set()).add(Path(chosen).absolute())
    stack = [(p, 0) for p in reversed(list(roots.values()))]
    outputs: dict[str, list[str]] | None = None

    def accept(path: str, depth: int) -> bool:
        nonlocal outputs
        key = _key(path)
        if key in seen:
            return True
        if outputs is None:
            try:
                outputs = history.finished_outputs() if history is not None else {}
            except Exception:
                logger.warning("Folder scan could not read history", exc_info=True)
                outputs = {}
                result.history_failed = True
        # Finished rows remain visible and can be included in a new batch.
        # Only unfinished recordings consume the default addition limit.
        if _has_transcript(path, _history_paths(path, outputs, aliases), config or {}):
            result.done.add(path)
        elif len(seen) - len(result.done) >= MAX_FILES:
            result.capped = True
            return False
        seen.add(key)
        result.files.append(path)
        if depth:
            result.nested.add(path)
        if progress and (len(seen) <= MAX_FILES or len(seen) % 100 == 0):
            progress(len(seen))
        return True

    for path in files:
        if cancelled():
            return result
        if not is_local_file(path):
            result.unavailable.append(path)
        elif not accept(path, 0):
            stack.clear()
            break

    while stack and remaining and not cancelled():
        folder, depth = stack.pop()
        key = _key(folder)
        if key in visited or (depth and key in roots):
            continue
        visited.add(key)
        media: list[str] = []
        children: list[str] = []
        try:
            if _unavailable(os.lstat(folder)):
                result.unavailable.append(folder)
                continue
            with os.scandir(folder) as entries:
                for entry in entries:
                    if cancelled():
                        return result
                    if not remaining:
                        result.capped = True
                        break
                    remaining -= 1
                    if entry.name.startswith(".") or entry.name.lower() == "$recycle.bin":
                        continue
                    path = entry.path
                    try:
                        info = os.lstat(path)
                    except OSError:
                        failed(path)
                        continue
                    if _unavailable(info):
                        result.unavailable.append(path)
                    elif getattr(info, "st_file_attributes", 0) & _HIDDEN_SYSTEM:
                        continue
                    elif stat.S_ISDIR(info.st_mode):
                        if depth < _MAX_DEPTH:
                            children.append(path)
                        else:
                            result.capped = True
                    elif stat.S_ISREG(info.st_mode) and is_media_file(path) and not is_download_intermediate(path):
                        media.append(path)
        except OSError:
            failed(folder)
            continue
        stems = {os.path.normcase(os.path.splitext(p)[0]) for p in media}
        for path in sorted(media, key=_natural):
            if cancelled():
                return result
            stem = os.path.splitext(path)[0]
            match = SUBBED_STEM_RE.search(stem)
            if match and os.path.normcase(stem[:match.start()]) in stems:
                continue
            if not accept(path, depth):
                stack.clear()
                break
        else:
            stack.extend((p, depth + 1) for p in sorted(children, key=_natural, reverse=True))
    if stack and not remaining:
        result.capped = True
    if cancelled() or not result.files:
        return result
    result.files.sort(key=_natural)
    return result
