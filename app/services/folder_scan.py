"""Bounded local recording discovery. Run on a worker, including the history lookup."""
from __future__ import annotations

import json
import logging
import os
import re
import stat
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.burn_subs import SUBBED_STEM_RE
from core.history import HistoryDB
from core.media_types import MEDIA_EXTENSIONS, VIDEO_EXTENSIONS
from core.paths import render_filename_template, too_long_for_windows
from core.translate_task import TRANSLATED_LANGUAGE, translated_base
from core.watcher import _YTDLP_PART_RE, is_media_file, watch_skip_reason
from core.writers import BINARY_WRITERS, WRITERS, extension_for

_TRANSCRIPT_TYPES = {extension_for(key) for key in (*WRITERS, *BINARY_WRITERS)}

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
    marked: int = 0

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


def _marked(folder: str) -> bool:
    try:
        info = os.lstat(os.path.join(folder, ".wts-skip"))
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & _REPARSE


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


def _transcript(path: str, folder: str, source: str | None = None) -> bool:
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
            # Copies and sync can reset creation times. Compare last writes only.
            if source and os.fstat(stream.fileno()).st_mtime_ns < os.stat(source).st_mtime_ns:
                return False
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
                return (isinstance(segments, list)
                        and all(isinstance(row, dict) and isinstance(row.get("text"), str) for row in segments)
                        and any(row["text"].strip() for row in segments))
            if not buf.startswith("["):
                return False
            has_text = False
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
                        and ((source is None and "start" not in cue and "end" not in cue)
                             or all(type(cue.get(t)) in (int, float) for t in ("start", "end")))):
                    return False
                has_text |= bool(cue["text"].strip())
                buf = buf[end:].lstrip()
                while not buf:
                    more = stream.read(chunk)
                    if not more:
                        return False
                    buf = more.lstrip()
                if buf.startswith("]"):
                    return has_text and not buf[1:].strip() and not any(
                        s.strip() for s in iter(lambda: stream.read(chunk), ""))
                if not buf.startswith(","):
                    return False
    except (OSError, ValueError, RecursionError):
        return False


_Outputs = dict[str, list[tuple[str, tuple[int, ...] | None]]]


def _matches_take(path: str, stamp: tuple[int, ...] | None) -> bool:
    if stamp is None:
        return True
    if len(stamp) != 3:
        from app.services.download_service import _saved_media_stamp

        return _saved_media_stamp(list(stamp), path) is not None
    from core.media_audio import repair_identity

    try:
        return repair_identity(Path(path)) == stamp
    except OSError:
        return False


def whole_recording(options: object) -> bool:
    return options in ("", None) or (isinstance(options, dict)
                                     and options.get("clip_start") in (None, 0)
                                     and options.get("clip_end") is None)


def _finished_outputs(history: HistoryDB) -> tuple[_Outputs, set[str]]:
    """One snapshot. Even a clip owns its filename, including a default JSON sidecar."""
    outputs: _Outputs = {}
    claimed: set[str] = set()
    for row in history.list_transcriptions(limit=-1):  # newest first
        source, paths = row["file_path"], row["output_paths"]
        if row["status"] != "finished" or not isinstance(paths, list) or not isinstance(source, str):
            continue
        options = row["run_options"]
        dispatch = options.get("checkpoint_dispatch") if isinstance(options, dict) else None
        identity = dispatch.get("source_identity") if isinstance(dispatch, dict) else None
        if isinstance(identity, dict):
            identity = identity.get("source_identity")
        stamp = (tuple(identity) if isinstance(identity, list) and len(identity) == 3
                 and all(type(v) is int for v in identity) else None)
        if stamp is None and row.get("source_stamp") is not None:
            saved = row["source_stamp"]
            stamp = (tuple(saved) if isinstance(saved, list) and len(saved) == 4
                     and all(type(v) is int for v in saved) else ())
        for output in paths:
            if not isinstance(output, str) or not output:
                continue
            key = _key(output)
            if key not in claimed:
                claimed.add(key)
                if whole_recording(options) and speech_output(output, row.get("word_count")):
                    outputs.setdefault(_key(source), []).append((output, stamp))
    return outputs, claimed


def _history_keys(path: str, aliases: dict[Path, set[Path]]) -> Iterable[str]:
    yield _key(path)
    if aliases:
        # Translate only scanned paths, without probing historical sources on disk.
        source = Path(path)
        for parent in source.parents:
            for alias in aliases.get(parent, ()):
                yield _key(str(alias / source.relative_to(parent)))


def speech_output(path: str, words: object) -> bool:
    # Formatted documents can contain headers even without speech.
    return (os.path.splitext(path)[1].lower() in {".txt", ".json", ".srt", ".vtt", ".tsv", ".docx"}
            or (isinstance(words, int) and words > 0))


def _docx_text(path: str) -> bool:
    import io
    import zipfile
    import zlib
    from typing import cast
    from xml.etree import ElementTree as ET

    class BoundedReader(io.BufferedReader):
        def read(self, size: int = -1) -> bytes:
            # ZipFile loads the entire central directory before opening a member.
            if size > 262144:
                raise ValueError
            return super().read(size)

    word = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    try:
        with BoundedReader(io.FileIO(path)) as stream, zipfile.ZipFile(stream) as package:
            package.getinfo("[Content_Types].xml")
            package.getinfo("_rels/.rels")
            with package.open("word/document.xml") as document:
                # Bound decompression even for a long recording on the UI thread.
                head = document.read(65537)
                parser = ET.XMLPullParser(("start", "end"))
                parser.feed(head)
                if len(head) <= 65536:
                    parser.close()
                inside = heading = found = False
                # Only start/end events were requested, never namespace events.
                for event, node in cast(Iterable[tuple[str, ET.Element]], parser.read_events()):
                    if node.tag == word + "body":
                        inside = event == "start"
                    elif node.tag == word + "p":
                        heading = False
                    elif node.tag == word + "pStyle":
                        heading = node.get(word + "val") in ("Heading1", "IntenseQuote")
                    elif inside and not heading and event == "end" and node.tag == word + "t" and (node.text or "").strip():
                        found = True
                return found
    except (OSError, ValueError, LookupError, RuntimeError, zipfile.BadZipFile, ET.ParseError, zlib.error, EOFError):
        return False


def readable_transcript(path: str) -> bool:
    ext = os.path.splitext(path)[1][1:].lower()
    if ext == "json":
        return _transcript(path, os.path.dirname(path))  # also excludes chapter lists
    if ext not in _TRANSCRIPT_TYPES or not is_local_file(path):
        return False
    if ext == "docx":
        return _docx_text(path)
    try:
        with open(path, "rb") as stream:
            # Keep the read bounded even for an hour-long subtitle file.
            head = stream.read(65536)
            if ext not in {"txt", "srt", "vtt", "tsv"}:
                return bool(head.strip())
            import codecs
            if ext in ("srt", "vtt"):
                # Check controls after decoding. A bounded read can split a surrogate pair.
                for encoding, marks in (("utf-32", (codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)),
                                        ("utf-16", (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))):
                    if head.startswith(marks):
                        decoder = codecs.getincrementaldecoder(encoding)()
                        head = decoder.decode(head, final=len(head) < 65536).encode("utf-8")
                        break
                if re.search(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", head):
                    return False
                if ext == "vtt" or b"-->" in head:
                    from core.convert import _timing

                    # Only the clock and presence of speech matter. Legacy
                    # cue bytes need no code page guess for this check.
                    lines = head.decode("utf-8-sig", "replace").splitlines()
                    return any(_timing(start) and cue.strip()
                               for start, cue in zip(lines, lines[1:]))
            text = codecs.getincrementaldecoder("utf-8-sig")().decode(head, final=len(head) < 65536)
            if "\x00" in text:
                return False
            if ext == "srt":
                # Older imports can contain plain text without cue timings.
                return bool(text.strip()) and not text.strip().isdigit()
            if ext == "tsv":
                return any(line.split("\t", 2)[-1].strip() for line in text.splitlines()[1:])
            return bool(text.strip())
    except (OSError, ValueError):
        return False


def _has_transcript(path: str, outputs: _Outputs, claimed: set[str],
                    aliases: dict[Path, set[Path]], config: Mapping[str, Any], unique: Callable[[], bool]) -> bool:
    for key in _history_keys(path, aliases):
        if any(_matches_take(path, stamp) and readable_transcript(p) for p, stamp in outputs.get(key, ())):
            return True

    def unclaimed_json(candidate: str) -> bool:
        return (not any(key in claimed for key in _history_keys(candidate, aliases))
                and _transcript(candidate, os.path.dirname(path), path) and unique())

    base = os.path.splitext(path)[0]
    template = str(config.get("output_filename_template") or "{base}.{ext}")
    stems = [(base, str(config.get("language") or ""))]
    if config.get("translate_to_english"):
        stems.append((translated_base(base), TRANSLATED_LANGUAGE))
    for stem, language in stems:
        if unclaimed_json(stem + ".json"):
            return True
        if template != "{base}.{ext}" and "{base}" in template:
            candidate = render_filename_template(template, base=stem, ext="json", lang=language)
            if (candidate != stem + ".json" and candidate.lower().endswith(".json")
                    and unclaimed_json(candidate)):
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
    outputs: _Outputs | None = None
    claimed: set[str] = set()

    # Direct drops need siblings outside the selection. Cache one directory
    # at a time without consuming the budget for explicitly chosen folders.
    sibling_budget = _MAX_ENTRIES
    last_folder = ""
    siblings: Counter[str] = Counter()

    def only_take(path: str) -> bool:
        nonlocal last_folder, sibling_budget
        folder = os.path.dirname(path) or "."
        if folder != last_folder:
            last_folder = folder
            siblings.clear()
            try:
                if _marked(folder):
                    return False
                with os.scandir(folder) as entries:
                    for entry in entries:
                        if not sibling_budget or cancelled():
                            siblings.clear()
                            return False
                        sibling_budget -= 1
                        stem, ext = os.path.splitext(entry.name)
                        if ext.lower() in MEDIA_EXTENSIONS:
                            siblings[os.path.normcase(stem)] += 1
            except OSError:
                siblings.clear()
        return siblings[os.path.normcase(Path(path).stem)] == 1

    def accept(path: str, depth: int, unique: bool | None = None) -> bool:
        nonlocal outputs, claimed
        key = _key(path)
        if key in seen:
            return True
        if outputs is None:
            try:
                outputs, claimed = _finished_outputs(history) if history is not None else ({}, set())
            except Exception:
                logger.warning("Folder scan could not read history", exc_info=True)
                outputs = {}
                result.history_failed = True
        # Finished rows remain visible and can be included in a new batch.
        # Only unfinished recordings consume the default addition limit.
        if not result.history_failed and _has_transcript(path, outputs, claimed, aliases, config or {},
                                                         lambda: only_take(path) if unique is None else unique):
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
        media: dict[str, int] = {}
        children: list[str] = []
        try:
            if _unavailable(os.lstat(folder)):
                result.unavailable.append(folder)
                continue
            try:
                if _marked(folder):
                    result.marked += 1
                    continue
            except OSError:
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
                    elif stat.S_ISREG(info.st_mode) and is_media_file(path):
                        media[path] = info.st_size
        except OSError:
            failed(folder)
            continue
        stems = Counter(os.path.normcase(os.path.splitext(p)[0]) for p in media)
        merged = {os.path.normcase(os.path.splitext(p)[0]) for p in media
                  if os.path.splitext(p)[1].lower() in VIDEO_EXTENSIONS}
        for path in sorted(media, key=_natural):
            if cancelled():
                return result
            part = _YTDLP_PART_RE.search(path)
            # A format id such as ".f140" beside its merged video is the downloader's mark.
            # ".temp" is also a name a person gives, so a nonempty one is offered.
            if part and (media[path] == 0 or part[0][1:2].lower() == "f") and os.path.normcase(path[:part.start()]) in merged:
                continue
            if watch_skip_reason(path):
                continue
            # A subtitled copy from an earlier run repeats the video beside it.
            # An audio file cannot be one, whatever its name.
            stem, ext = os.path.splitext(path)
            match = SUBBED_STEM_RE.search(stem)
            if match and ext.lower() in VIDEO_EXTENSIONS and os.path.normcase(stem[:match.start()]) in stems:
                continue
            if not accept(path, depth, remaining > 0 and stems[os.path.normcase(stem)] == 1):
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
