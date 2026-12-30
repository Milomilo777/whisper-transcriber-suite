"""Keep the exports next to a transcript JSON in step with it (no Tk in here).

The transcript viewer's Save rewrites the JSON first, then rebuilds every text, Word and PDF
export that still holds the transcript it was made from, with the writers the transcription
used. Building a Word file of a long transcript takes tens of seconds, so the viewer runs
:func:`scan_exports` (at open) and :func:`update_exports` (after each Save) in worker threads;
both only touch files and plain data, never a widget.

A file is rewritten only when it equals a rebuild of the transcript as it was last saved
(``scan_exports`` proves that), has not changed since, is not a link and does not change while
it is being rebuilt. Everything else is named in the :class:`ExportReport`, never skipped
quietly, and is left exactly as it is.
"""
from __future__ import annotations

import errno
import glob
import hashlib
import io
import json
import logging
import os
import re
import stat
import sys
import tempfile
import threading
import uuid
import zipfile
import zlib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import unquote_to_bytes, urlsplit
from urllib.request import url2pathname
from xml.etree import ElementTree
from xml.sax.saxutils import unescape as xml_unescape

from app.domain.log_line import font_warning
from app.i18n import _

logger = logging.getLogger(__name__)

# Exports next to the JSON that Save keeps in step with it: (writer key, file
# suffix). Both "txt" and "express_scribe" write a plain ".txt" (the second also
# as "name.express_scribe.txt"), so a ".txt" is tried against each writer.
SIBLING_FILES: tuple[tuple[str, str], ...] = (
    ("srt", ".srt"), ("vtt", ".vtt"), ("ass", ".ass"),
    ("txt", ".txt"), ("express_scribe", ".txt"), ("express_scribe", ".express_scribe.txt"),
    ("md", ".md"), ("tsv", ".tsv"), ("lrc", ".lrc"), ("otr", ".otr"),
    ("elan", ".eaf"), ("inqscribe", ".inqscr"), ("docx", ".docx"),
    ("pdf", ".pdf"),
)
# Writers whose output names the media file; the rest ignore audio_path.
WRITERS_USING_AUDIO_PATH = frozenset({"md", "lrc", "otr", "elan", "docx", "pdf"})
# Everything reading a damaged or odd file can raise: a bad zip, a bad deflate stream, an
# unsupported or encrypted member, text that is not UTF-8, a file that vanished.
_UNREADABLE = (zipfile.BadZipFile, zlib.error, KeyError, ValueError, OSError,
               NotImplementedError, RuntimeError, EOFError)
# The one Word part that holds a save time: everything else must match to count as "ours".
_DOCX_VOLATILE_PART = "docProps/core.xml"
# Up to 2.6.0 the Word count line read "3 segment(s)"; such a file is still ours.
_DOCX_OLD_COUNT = re.compile(rb"(>\d+ segment)(?:\(s\)|s)?(?= \xc2\xb7 )")
# What differs between two PDF builds of the same transcript: the dates and the trailer id.
_PDF_VOLATILE = re.compile(rb"/(?:CreationDate|ModDate) \(D:[^)]*\)|\[<[0-9a-f]{32}><[0-9a-f]{32}>\]")
_PDF_TITLE = re.compile(rb"/Title \(((?:\\.|[^\\)])*)\) /Trapped", re.DOTALL)
# The slow writers: rebuilt after the quick ones, so the subtitle files are ready first.
_SLOW_FORMATS = frozenset({"docx", "pdf"})


_SWITCH_LOCK = threading.Lock()
_SWITCH_USERS = 0
_SWITCH_SAVED = 0.005
# How often Python lets another thread run while a worker builds an export. The default
# (5 ms) makes the Tk thread wait that long for EVERY Tk call it makes while a CPU-bound
# worker is running, which turned a 1.5 s list fill into 18 s; a Word build of 20,000
# segments is mostly Python code, so the interpreter must hand the lock over often.
_RESPONSIVE_INTERVAL = 0.0005


@contextmanager
def responsive_threads() -> Iterator[None]:
    """While a worker builds exports, keep the interpreter's thread switches frequent."""
    global _SWITCH_USERS, _SWITCH_SAVED
    with _SWITCH_LOCK:
        if _SWITCH_USERS == 0:
            _SWITCH_SAVED = sys.getswitchinterval()
            sys.setswitchinterval(min(_SWITCH_SAVED, _RESPONSIVE_INTERVAL))
        _SWITCH_USERS += 1
    try:
        yield
    finally:
        with _SWITCH_LOCK:
            _SWITCH_USERS -= 1
            if _SWITCH_USERS == 0:
                sys.setswitchinterval(_SWITCH_SAVED)


FileStamp = tuple[int, int, bytes]


def stamp_for_bytes(st: os.stat_result, data: bytes) -> FileStamp:
    return (st.st_mtime_ns, st.st_size, hashlib.sha256(data).digest())


def file_stamp(path: str, raw: bytes | None = None) -> FileStamp | None:
    """Identify the exact bytes read, even if an edit preserved size and mtime."""
    try:
        if raw is not None:
            return stamp_for_bytes(os.stat(path), raw)
        with open(path, "rb") as stream:
            st = os.fstat(stream.fileno())
            before_path = os.stat(path)
            digest = hashlib.file_digest(stream, "sha256").digest()
            after_fd = os.fstat(stream.fileno())
            after_path = os.stat(path)
            # On POSIX a rename can change the name without disturbing our
            # open handle. Neither that nor an in-place edit is a stable read.
            # Compare st_ctime_ns only within the same stat call: on Windows,
            # os.stat reports ChangeTime while os.fstat reports CreationTime.
            if (not os.path.samestat(st, after_fd) or st.st_size != after_fd.st_size
                    or st.st_mtime_ns != after_fd.st_mtime_ns
                    or st.st_ctime_ns != after_fd.st_ctime_ns):
                return None
            if (not os.path.samestat(before_path, after_path) or before_path.st_size != after_path.st_size
                    or before_path.st_mtime_ns != after_path.st_mtime_ns
                    or before_path.st_ctime_ns != after_path.st_ctime_ns):
                return None
            if st.st_size != after_path.st_size or st.st_mtime_ns != after_path.st_mtime_ns:
                return None
            if not os.path.samestat(st, after_path):
                from core.paths import keeps_file_identity

                # Some shares name an open Persian or accented file by another ID
                # than its path. There the path must give the same bytes again.
                if keeps_file_identity(path):
                    return None
                with open(path, "rb") as again:
                    if hashlib.file_digest(again, "sha256").digest() != digest:
                        return None
            return (st.st_mtime_ns, st.st_size, digest)
    except OSError:
        return None


def link_reason(path: str) -> str | None:
    """Why ``path`` must not be replaced (a symlink, or a file with other hard links)."""
    # One observation for both checks. An I/O failure cannot establish
    # that replacing this directory entry is safe.
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode):
        return "symbolic link"
    if info.st_nlink > 1:
        return "hard link"
    return None


def read_bytes(path: str) -> bytes | None:
    try:
        with open(path, "rb") as fb:
            return fb.read()
    except OSError:
        return None


def render_bytes(fmt: str, segments: list[dict[str, Any]], audio_path: str) -> bytes:
    """The export ``fmt`` as the transcription's own writer produces it."""
    from core.writers import get_binary_writer, get_writer, is_binary

    if is_binary(fmt):
        return get_binary_writer(fmt)(segments, audio_path)
    return get_writer(fmt)(segments, audio_path).encode("utf-8")


def signature(fmt: str, raw: bytes) -> object | None:
    """What makes two copies of an export "the same transcript"; None when unreadable.

    Text: the content with a BOM dropped and CRLF read as LF. Word: every part of the zip
    except for automatic timestamps. Editorial metadata is part of the document. PDF: every
    byte except its dates and id.
    """
    try:
        if fmt == "pdf":
            return _PDF_VOLATILE.sub(b"", raw) if raw.startswith(b"%PDF-") else None
        if fmt == "docx":
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                parts = {n: z.read(n) for n in z.namelist()}
                props = ElementTree.fromstring(parts[_DOCX_VOLATILE_PART])
                for tag in ("created", "modified"):
                    for field in props.findall("{http://purl.org/dc/terms/}" + tag):
                        field.text = None
                parts[_DOCX_VOLATILE_PART] = ElementTree.tostring(props)
                body = parts["word/document.xml"]
                parts["word/document.xml"] = _DOCX_OLD_COUNT.sub(rb"\1", body, count=1)
                return parts
        return raw.decode("utf-8-sig").replace("\r\n", "\n").rstrip("\n")
    except _UNREADABLE + (ElementTree.ParseError,):
        return None


def title_in_export(fmt: str, raw: bytes) -> str | None:
    """The media name an export was headed with, when the media file is gone.

    Markdown and Word start with the media's file name, a PDF has it as its title, LRC carries its stem in
    ``[ti:...]``, OTR its name and ELAN its path; Save must keep that rather than
    reword it to "Transcript" or drop it.
    """
    try:
        if fmt == "md":
            first = raw.decode("utf-8-sig").split("\n", 1)[0].rstrip("\r")
            return first[2:] if first.startswith("# ") and len(first) > 2 else None
        if fmt == "docx":
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                xml = z.read("word/document.xml").decode("utf-8")
            found = re.search(r"<w:t(?:\s[^>]*)?>([^<]+)</w:t>", xml)
            return xml_unescape(found.group(1)) if found else None
        if fmt == "pdf":
            title = _PDF_TITLE.search(raw)
            if title is None:
                return None
            # A PDF string: \ooo is a byte, \( \) \\ the character; UTF-16 when it has a BOM.
            plain = re.sub(rb"\\([0-7]{3}|.)", lambda m: (
                bytes([int(m[1], 8)]) if len(m[1]) == 3
                else {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}.get(m[1], m[1])
            ), title[1], flags=re.DOTALL)
            if plain.startswith(b"\xfe\xff"):
                return plain[2:].decode("utf-16-be")
            import reportlab.pdfbase.pdfdoc  # type: ignore[import-not-found]  # noqa: F401 - adds the codec

            return plain.decode("pdfdoc")
        if fmt == "lrc":
            first = raw.decode("utf-8-sig").split("\n", 1)[0].rstrip("\r")
            found = re.fullmatch(r"\[ti:(.+)\]", first)
            # The writer keeps the file name without its extension: give it one to drop.
            return f"{found.group(1)}.media" if found else None
        if fmt == "otr":
            media = json.loads(raw.decode("utf-8-sig")).get("media")
            return media if isinstance(media, str) and media else None
        if fmt == "elan":
            found = re.search(r'MEDIA_URL="([^"]+)"', raw.decode("utf-8"))
            if found is None:
                return None
            # The writer saved Path.resolve().as_uri(): undo the file:// URI.
            uri = urlsplit(xml_unescape(found.group(1)))
            if uri.scheme != "file":
                return None
            if os.name == "nt" and uri.netloc:
                # The writer emits an authority for a UNC share, including
                # shares on localhost. Keep the server in the Windows path.
                unc = os.fsdecode(unquote_to_bytes(f"//{uri.netloc}{uri.path}"))
                return unc.replace("/", "\\")
            return url2pathname(uri.path)
    except _UNREADABLE + (AttributeError, ImportError):
        return None
    return None


def audio_path_candidates(fmt: str, raw: bytes, media_path: str | None) -> list[str]:
    """The ``audio_path`` values to try when rebuilding ``fmt``, best guess first."""
    if fmt not in WRITERS_USING_AUDIO_PATH:
        return [""]
    # Rebuilding from the export's own title would let an unrelated recording
    # prove its own identity. Recover that title only without a known source.
    if media_path:
        return [media_path]
    title = title_in_export(fmt, raw)
    return [title or ""]


def sibling_files(json_path: str) -> list[tuple[str, list[str]]]:
    """Existing exports next to the JSON as (path, writer keys that can make it)."""
    base = os.path.splitext(json_path)[0]
    by_path: dict[str, list[str]] = {}
    for fmt, suffix in SIBLING_FILES:
        path = f"{base}{suffix}"
        if os.path.isfile(path):
            by_path.setdefault(path, []).append(fmt)
    return list(by_path.items())


def export_files(
    json_path: str, output_paths: tuple[str, ...] | None,
) -> list[tuple[str, list[str]]]:
    """Respect recorded membership even for matching text and relocated exports."""
    if output_paths is None:
        return sibling_files(json_path)
    files = []
    for path in dict.fromkeys(output_paths):
        suffix = os.path.splitext(path)[1].lower()
        formats = [fmt for fmt, ext in SIBLING_FILES if ext == suffix]
        if formats:
            files.append((path, formats))
    return files


def unrebuildable_files(json_path: str) -> list[str]:
    """Exports next to the JSON that Save cannot rebuild: the SMTV team document."""
    base = os.path.splitext(json_path)[0]
    # "<name> -Transcription in <language> – Translation in English.docx": it needs the
    # language and the work title, which the transcript JSON does not hold.
    return sorted(glob.glob(glob.escape(base) + " -Transcription in*.docx"))


def other_files(json_path: str) -> list[str]:
    """Files a person made FROM this transcript, which Save does not rebuild.

    The bilingual subtitles (the viewer's AI panel) hold translations, not the segments, so
    they stay as they are. The auto-chapters sidecar does too, but nobody asked for that file:
    it is not named here.
    """
    base = os.path.splitext(json_path)[0]
    return sorted(glob.glob(glob.escape(base) + ".bilingual.*.srt"))


def exports_exist(json_path: str) -> bool:
    return bool(sibling_files(json_path) or unrebuildable_files(json_path))


class ChangedWhileBuilding(Exception):
    """The target changed (or became a link) between the check and the replace."""


class _SourceChanged(ChangedWhileBuilding):
    """The saved transcript revision no longer matches the export."""


def _move_changes_id(folder: Path) -> bool:
    """Try it with an own file: FAT volumes and some shares give a moved file another ID."""
    inner = folder / "probe"
    inner.mkdir()
    before, after = folder / "own", inner / "moved"
    try:
        before.write_bytes(b"x")
        first = before.lstat()
        before.rename(after)
        return not os.path.samestat(first, after.lstat())
    finally:
        before.unlink(missing_ok=True)
        after.unlink(missing_ok=True)
        inner.rmdir()


def retire_temporary(path: Path, owned: os.stat_result, *, digest: bytes | None = None) -> None:
    """Check the file again away from the name that another writer can reuse.

    Equal size and rounded times alone cannot authorize deletion, even on a
    volume where a rename sometimes changes the file ID.
    """
    from core.paths import keeps_file_identity, publish_new_file, settled_stat

    if not owned.st_ino:
        return
    folder = Path(tempfile.mkdtemp(prefix=".hold-", dir=path.parent))
    held = folder / "file"
    try:
        # Ask first: a full disk refuses the probe, and then nothing was moved yet.
        renumbers = digest is not None and not keeps_file_identity(str(path)) and _move_changes_id(folder)
        path.rename(held)
        current = held.lstat()
        same = (stat.S_ISREG(current.st_mode) and os.path.samestat(owned, current)
                and current.st_size == owned.st_size and current.st_mtime_ns == owned.st_mtime_ns)
        if not same and renumbers:
            same = settled_stat(str(held), owned) is not None
        if not same or (digest is not None
                        and file_stamp(str(held)) != (current.st_mtime_ns, owned.st_size, digest)):
            # Restore a late arrival without overwriting a newer file at either name.
            publish_new_file(held, path)
            return
        held.unlink()
    finally:
        try:
            folder.rmdir()
        except OSError:
            logger.warning("Check %s for a recovered file", held)


@contextmanager
def transcript_locks(*paths: str) -> Iterator[None]:
    """Serialize final checks and publication across viewer and Live windows."""
    from core import _checkpoint
    from core.config import user_data_dir
    from core.paths import path_key

    folder = user_data_dir() / "viewer-locks"
    folder.mkdir(parents=True, exist_ok=True)
    # Checkpoint locks use only the first hex digit. Acquire each
    # bucket once, in a stable order even for overlapping pairs.
    buckets = {hashlib.sha256(os.fsencode(path_key(p))).hexdigest()[0] for p in paths}
    with ExitStack() as locks:
        for bucket in sorted(buckets):
            locks.enter_context(_checkpoint._checkpoint_lock(folder / bucket))
        yield


def write_atomically(
    path: str, data: bytes, expect_stamp: FileStamp | None = None,
    *, check_missing: bool = False, create_only: bool = False,
    source: tuple[str, FileStamp] | None = None,
    before_create: Callable[[], None] | None = None,
) -> FileStamp:
    """Write ``data`` to a temp sibling of ``path``, then move it into place.

    With ``expect_stamp`` the target is checked once more right before the move and left
    alone (``ChangedWhileBuilding``) when someone changed it while ``data`` was being built.
    ``check_missing`` also checks an expected absent target. ``create_only``
    publishes only to a new name. Return the staged file's stamp.
    """
    from core import distribution
    from core.paths import windows_io_path
    part = windows_io_path(os.path.join(
        os.path.dirname(os.path.abspath(path)), f".viewer-{uuid.uuid4().hex}.part",
    ))
    created: os.stat_result | None = None
    written = False
    expected = hashlib.sha256(data).digest()

    def staged(*, publishing: bool = True) -> os.stat_result:
        """Check the open writer's identity and bytes, even on a retry or failed save."""
        current = Path(part).lstat()
        if (created is None or not stat.S_ISREG(current.st_mode)
                or not os.path.samestat(created, current)
                or current.st_size != len(data)
                or (publishing and file_stamp(part) != (current.st_mtime_ns, len(data), expected))):
            raise ChangedWhileBuilding(part)
        return current

    locks = ExitStack()
    try:
        # A failed server archive can leave History pointing inside a job.
        # Protect staging and publication from a concurrent cleanup retry.
        for folder in Path(os.path.abspath(path)).parents:
            if re.fullmatch(r"[0-9a-fA-F]{32}", folder.name) and not distribution.is_store_build():
                from core.server.jobs import history_output_lock

                locks.enter_context(history_output_lock(folder, editing=True))
        from core import _checkpoint
        with open(part, "xb") as f:
            try:
                f.write(data)
                _checkpoint._flush_to_disk(f)
                written = True
            finally:
                created = os.fstat(f.fileno())
        stamp = (Path(part).lstat().st_mtime_ns, len(data), expected)
        if expect_stamp is not None or source is not None:
            # Acquire after any server lock, and hold through publication.
            protected = [path] if expect_stamp is not None else []
            if source is not None:
                protected.append(source[0])
            locks.enter_context(transcript_locks(*protected))
        if source is not None and file_stamp(source[0]) != source[1]:
            raise _SourceChanged(source[0])
        if (expect_stamp is not None or check_missing) and (
            file_stamp(path) != expect_stamp or (expect_stamp is not None and link_reason(path) is not None)
        ):
            raise ChangedWhileBuilding(path)
        # An unreadable destination must never count as an absent one.
        if check_missing and expect_stamp is None:
            create_only = True
        if create_only:
            staged()
            if before_create:
                before_create()
        if create_only and os.name != "nt":
            try:
                os.link(part, path)  # publish atomically without replacing an existing name
            except FileExistsError:
                raise
            except OSError as error:
                from core.paths import publish_new_file
                from core.server.mcp_files import _LINK_UNAVAILABLE

                if error.errno not in _LINK_UNAVAILABLE:
                    raise
                publish_new_file(Path(part), Path(path))
                created = None
                # A rename may round the write time on such a volume.
                actual = file_stamp(path)
                if actual is None or actual[1:] != stamp[1:]:
                    raise ChangedWhileBuilding(path)
                stamp = actual
        else:
            if create_only:
                os.rename(part, path)  # Windows rename fails if the target already exists
            else:
                from core.verified_download import replace_with_retry

                def still_ours() -> None:
                    """Whoever held the file during the wait may have written to it."""
                    now = file_stamp(path)
                    if expect_stamp is not None and now != expect_stamp and (
                        now is not None or not os.path.lexists(path)
                    ):
                        raise ChangedWhileBuilding(path)
                    staged()

                # A virus scanner or a player may hold the old file for a moment.
                replace_with_retry(Path(part), Path(path), attempts=10, delay=0.1, check_cancel=still_ours)
            created = None
        return stamp
    finally:
        if created is not None:
            try:
                left = Path(part).lstat()
                # A full share can report the whole length for a file it could not take.
                if (not written or left.st_size != len(data)) and os.path.samestat(created, left):
                    os.unlink(part)  # An unfinished write under a name nobody else uses.
                else:
                    retire_temporary(Path(part), staged(publishing=False), digest=expected)
            except ChangedWhileBuilding:
                pass
            except OSError as error:
                # A full disk has no room for the holding folder either.
                if error.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
                    try:
                        staged()
                        os.unlink(part)
                    except (OSError, ChangedWhileBuilding):
                        pass
        locks.close()


class _CannotCheck(Exception):
    """A writer failed while rebuilding a file to compare it."""


def _matching_audio_path(
    fmt: str, raw: bytes, segments: list[dict[str, Any]], media_path: str | None,
) -> str | None:
    """The ``audio_path`` with which writer ``fmt`` rebuilds ``raw`` exactly, else None."""
    wanted = signature(fmt, raw)
    if wanted is None:
        raise _CannotCheck(fmt)  # unreadable: not the same as "differs"
    render_error: Exception | None = None
    for audio_path in audio_path_candidates(fmt, raw, media_path):
        try:
            rendered = render_bytes(fmt, segments, audio_path)
            # A flat cue beside a wrapped transcript might be an older export
            # or a deliberate external edit. Only the saved layout proves a match.
            if signature(fmt, rendered) == wanted:
                return audio_path
            if fmt == "pdf":
                from core.writers import pdf_writer

                if signature(fmt, pdf_writer.write_bytes(segments, audio_path, old_count=True)) == wanted:
                    return audio_path
        except Exception as e:  # noqa: BLE001 - a writer bug must not block the viewer
            render_error = e
            continue
    if render_error is not None:
        logger.warning("Could not render %s: %s", fmt, render_error, exc_info=render_error)
        raise _CannotCheck(fmt) from render_error
    return None


class _DividedPlan(tuple):
    """A (writer, audio_path) plan of a subtitle that shows long segments in several cues."""

    layout: dict[tuple[float, float], Any]


def _matching_layout(fmt: str, raw: bytes, segments: list[dict[str, Any]]) -> dict[tuple[float, float], Any] | None:
    """How ``raw`` divides ``segments``, when that rebuilds it exactly, else None.

    Transcription divides long subtitles by word times the JSON may not hold.
    """
    from core import subtitle_split
    from core.convert import ConvertError, _parse_bytes

    def shown(row: dict[str, Any]) -> str:
        alone = render_bytes(fmt, [{"start": 0., "end": 9., "text": row["text"]}], "")
        return " ".join(cue["text"] for cue in _parse_bytes(alone, f"subtitle.{fmt}", keep_lines=True))

    try:
        cues = _parse_bytes(raw, f"subtitle.{fmt}", keep_lines=True)
        layout = subtitle_split.read_layout(segments, cues, shown)
        if any(layout.values()):
            rows, _kept = subtitle_split.apply_layout(segments, layout)
            if signature(fmt, render_bytes(fmt, rows, "")) == signature(fmt, raw):
                return layout
    except (ConvertError, ValueError, TypeError, OverflowError):
        logger.warning("Could not compare the cues of a %s file", fmt, exc_info=True)
    return None


@dataclass
class ScanResult:
    """Per export path: the stamp it matched with and how to rebuild it."""

    synced: dict[str, FileStamp | None] = field(default_factory=dict)
    plan: dict[str, tuple[str, str]] = field(default_factory=dict)  # path -> (writer, audio_path)
    unchecked: set[str] = field(default_factory=set)  # unreadable, or its writer failed
    # Unlike synced (which survives a failed rebuild for retry), this belongs to one Save.
    published: dict[str, FileStamp] | None = None
    source: str | None = None
    output_paths: tuple[str, ...] | None = None
    saved_json: tuple[str, FileStamp] | None = None


def _is_slow(formats: list[str]) -> bool:
    return all(fmt in _SLOW_FORMATS for fmt in formats)


def scan_exports(
    json_path: str,
    segments: list[dict[str, Any]],
    media_path: str | None,
    result: ScanResult | None = None,
    slow: bool | None = None,
) -> ScanResult:
    """Which exports next to the JSON equal a rebuild of ``segments`` (the saved transcript).

    ``slow`` picks the files: False the quick ones, True Word and PDF, None all. Results
    are added to ``result`` when given, so a quick pass can be shown before the slow one.
    """
    result = ScanResult() if result is None else result
    for path, formats in export_files(json_path, result.output_paths):
        if slow is not None and _is_slow(formats) != slow:
            continue
        raw = read_bytes(path)
        stamp = file_stamp(path, raw) if raw is not None else None
        if stamp is None or raw is None:
            result.unchecked.add(path)
            continue
        errored = False
        for fmt in formats:
            try:
                audio_path = _matching_audio_path(fmt, raw, segments, media_path)
            except _CannotCheck:
                errored = True
                continue
            if audio_path is not None:
                result.synced[path] = stamp
                result.plan[path] = (fmt, audio_path)
                break
            layout = _matching_layout(fmt, raw, segments) if fmt in {"srt", "vtt", "ass"} else None
            if layout is not None:
                plan = _DividedPlan((fmt, ""))
                plan.layout = layout
                result.synced[path] = stamp
                result.plan[path] = plan
                break
        else:
            if errored:
                result.unchecked.add(path)
    return result


@dataclass
class ExportReport:
    """What Save did to each export; every file next to the JSON is in exactly one list."""

    updated: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)  # does not match the last saved version
    unchecked: list[str] = field(default_factory=list)  # could not be read or compared
    linked: list[str] = field(default_factory=list)  # a symlink / hard link: not replaced
    raced: list[str] = field(default_factory=list)  # changed while being rebuilt
    failed: list[str] = field(default_factory=list)  # the writer or the disk failed
    unrebuildable: list[str] = field(default_factory=list)  # the SMTV document
    source_changed: list[str] = field(default_factory=list)
    missing_glyphs: bool = False

    def old_text_files(self) -> list[str]:
        """Every export that still holds the old text."""
        return (self.stale + self.unchecked + self.linked + self.raced + self.failed
                + self.unrebuildable + self.source_changed)


def update_exports(
    json_path: str,
    segments: list[dict[str, Any]],
    scan: ScanResult,
    fast_done: Callable[[], None] | None = None,
    wait_slow_scan: Callable[[], None] | None = None,
    progress: Callable[[str], None] | None = None,
) -> ExportReport:
    """Rebuild the matching exports from ``segments`` (the transcript just saved).

    The quick formats go first; ``fast_done`` is called when only the slow Word and PDF files are left,
    and ``wait_slow_scan`` (if given) is called before those are judged, because its check
    against the opened transcript may still be running. ``scan.synced`` gets the new stamp of
    each file written, so the next Save matches it. ``progress(path)`` is called after each
    file has been dealt with, whatever the outcome.
    """
    report = ExportReport()
    files = export_files(json_path, scan.output_paths)
    for slow in (False, True):
        if slow and wait_slow_scan is not None:
            if fast_done is not None:
                fast_done()
                fast_done = None
            wait_slow_scan()
        # isfile() can hide a matched sibling on a transient I/O error.
        # Retry it through the normal revision and deletion checks.
        listed = {path for path, _ in files}
        for path, (fmt, _) in list(scan.plan.items()):
            if (scan.output_paths is None and path not in listed and _is_slow([fmt]) == slow):
                files.append((path, [fmt]))
        for path, formats in files:
            if _is_slow(formats) == slow:
                _update_one(path, scan, segments, report)
                if progress is not None:
                    progress(path)
    if fast_done is not None:
        fast_done()
    if scan.output_paths is None:
        report.unrebuildable = unrebuildable_files(json_path)
    # In the log too: the window that would show the notices may be closed by now.
    for label, paths in (("not matching", report.stale), ("unreadable", report.unchecked),
                         ("links", report.linked), ("changed while rebuilding", report.raced),
                         ("failed", report.failed)):
        if paths:
            logger.warning("Exports left with the old text (%s) next to %s: %s",
                           label, os.path.basename(json_path), _names(paths))
    return report


def _update_one(
    path: str, scan: ScanResult, segments: list[dict[str, Any]], report: ExportReport,
) -> None:
    plan = scan.plan.get(path)
    if plan is None:
        (report.unchecked if path in scan.unchecked else report.stale).append(path)
        return
    stamp = file_stamp(path)
    if stamp is None:
        try:
            os.lstat(path)
        except FileNotFoundError:
            return
        except OSError:
            pass  # A second I/O error is not proof of deletion.
        report.unchecked.append(path)
        return
    if scan.synced.get(path) != stamp:
        report.stale.append(path)
        return
    try:
        linked = link_reason(path)
    except OSError:
        report.unchecked.append(path)
        return
    if linked is not None:
        report.linked.append(path)
        return
    fmt, audio_path = plan
    if scan.source and fmt in WRITERS_USING_AUDIO_PATH and audio_path != scan.source:
        # Search supplied a more specific recording after the opening scan.
        report.stale.append(path)
        return
    try:
        renewed = None
        if isinstance(plan, _DividedPlan):
            from core.subtitle_split import apply_layout

            segments, layout = apply_layout(segments, plan.layout)
            renewed = _DividedPlan(plan)
            renewed.layout = layout
        body = render_bytes(fmt, segments, audio_path)
        written_stamp = write_atomically(path, body, expect_stamp=stamp, source=scan.saved_json)
        report.missing_glyphs |= getattr(body, "missing_glyphs", False)
    except _SourceChanged:
        report.source_changed.append(path)
        return
    except ChangedWhileBuilding:
        report.raced.append(path)
        return
    except Exception:  # noqa: BLE001 - one broken writer must not stop the others
        logger.warning("Could not update %s", path, exc_info=True)
        report.failed.append(path)
        return
    scan.synced[path] = written_stamp
    if renewed is not None:
        scan.plan[path] = renewed
    if scan.published is not None:
        scan.published[path] = written_stamp
    report.updated.append(path)


def segments_from_json(text: str) -> list[dict[str, Any]]:
    """The segment dicts of a transcript JSON text, as the viewer loads them."""
    payload = json.loads(text)
    if not isinstance(payload, list):
        raise ValueError("a transcript JSON is a list of segments")
    segments = [item for item in payload if isinstance(item, dict)]
    if payload and not segments:
        raise ValueError("The transcript contains no segment records.")
    return segments


def _names(paths: list[str]) -> str:
    return ", ".join(os.path.basename(p) for p in paths)


def not_rebuilt_notice(json_path: str) -> str:
    """The files made on request that hold the old text after a Save; "" when there are none."""
    names = _names(other_files(json_path))
    return _("Not rebuilt by Save: {names} (made from the transcript "
             "on request; make it again to match the new text).", names=names) if names else ""


def report_notices(report: ExportReport, json_path: str) -> list[tuple[str, str]]:
    """The notices Save shows after the exports were handled: (text, kind)."""
    out: list[tuple[str, str]] = []
    json_name = os.path.basename(json_path)
    if report.updated:
        out.append((_("Updated {names} next to {json_name}.",
                      names=_names(report.updated), json_name=json_name), "success"))
    # Each warning is a whole sentence (or two); they are shown together in one notice.
    warn: list[str] = []
    if report.missing_glyphs:
        warn.append(font_warning())
    if report.failed:
        warn.append(_("Could not update {names}; it still holds the OLD text "
                      "(the details are in app.log).", names=_names(report.failed)))
    if report.source_changed:
        warn.append(_("Transcript changed on disk") + " (" + _names(report.source_changed) + ")")
    if report.raced:
        warn.append(_("Not updated: {names} changed while Save was rebuilding "
                      "it, so it was left as it is and still holds the old text; save again to retry.",
                      names=_names(report.raced)))
    if report.linked:
        warn.append(_("Not updated: {names} is a link to another file, which "
                      "Save never replaces; it still holds the old text.",
                      names=_names(report.linked)))
    if report.unchecked:
        warn.append(_("Not updated: {names} could not be read or checked "
                      "when the transcript was opened, so it still holds the old text.",
                      names=_names(report.unchecked)))
    if report.stale:
        warn.append(_("Not updated: {names} does not match this transcript's "
                      "last saved version (it was changed elsewhere, comes from another run "
                      "or was made by an earlier version of the app), "
                      "so it was left as it is and still holds the old text.",
                      names=_names(report.stale)))
    if report.unrebuildable:
        warn.append(_("Cannot rebuild {names} here; it still holds the old text.",
                      names=_names(report.unrebuildable)))
    if warn:
        out.append((" ".join(warn), "warning"))
    return out
