"""Download one pinned file: resumable, cancellable, checked before it lands.

The shared helper for files whose exact size and SHA-256 the app knows in
advance (the llama.cpp runtime archive of ``core.llama_runtime``; later the
models). ``download_verified`` guarantees:

* Work offline refuses the download before any request is sent;
* a free-space check before the first byte;
* bytes go to ``<dest>.part``; a cut connection or a cancel keeps that file,
  and the next call resumes it with an HTTP ``Range`` request (a server that
  ignores the range is detected and the download restarts from zero);
* if a partial's file identity cannot be verified, a fresh transfer uses a
  separate private file and preserves the saved bytes; its scratch folder is
  removed afterwards (on a drive without file IDs, by the marker it carries);
* the destination appears only after the byte count AND the SHA-256 match,
  with one ``os.replace`` -- so a half or forged file is never seen under
  the real name; a mismatching ``.part`` is deleted, never resumed;
* one download per destination across threads and processes (an OS file lock
  next to the file, dropped by the OS when its process dies).

Stdlib only (``urllib``), Tk-free; safe to import from the worker, the
server and the UI.
"""
from __future__ import annotations

import contextlib
import glob
import hashlib
import http.client
import io
import itertools
import json
import logging
import os
import re
import secrets
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, BinaryIO, Callable, Generator, Iterable

from . import offline
from .keep_awake import keep_awake

logger = logging.getLogger(__name__)

_USER_AGENT = "WhisperTranscriberSuite"
# Kept free beyond the file itself, so a download never fills the disk.
_FREE_SPACE_MARGIN = 64 * 1024 * 1024
# How many times one call starts over after the server ignored or refused
# the resume range.
_MAX_RESTARTS = 1
_PART_WINDOWS = os.name == "nt"
_PartFingerprint = tuple[int, int, int, int]


class DownloadError(RuntimeError):
    """A download failed; the message is readable as-is."""


class DownloadCancelled(DownloadError):
    """The cancel event was set; the ``.part`` file is kept for a resume."""


class PartIdentityError(DownloadError):
    """The shared partial cannot safely be reused on this attempt."""

    restoration: tuple[_PartFingerprint, _PartFingerprint] | None = None

    def retirement_fingerprint(self, saved: _PartFingerprint | None) -> _PartFingerprint | None:
        """Carry forward the ID recorded when the original partial was restored."""
        if self.restoration is not None and self.restoration[0] == saved:
            return self.restoration[1]
        return saved


def raise_if_cancelled(event: threading.Event | None, what: str) -> None:
    """Honor cancellation at a safe download or installation boundary."""
    if event is not None and event.is_set():
        raise DownloadCancelled(f"Cancelled {what}; it resumes next time.")


ProgressCallback = Callable[[int, int], None]


def part_path(dest: Path) -> Path:
    """Where the bytes of ``dest`` collect until they are verified."""
    return dest.with_name(dest.name + ".part")


def file_sha256(path: Path, chunk_size: int = 1 << 20, *,
                check_cancel: Callable[[], None] | None = None) -> str:
    """Hash a file, checking cancellation between bounded read blocks."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            if check_cancel is not None:
                check_cancel()
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    if check_cancel is not None:
        check_cancel()
    return h.hexdigest()


def is_verified(path: Path, size: int, sha256: str, *,
                check_cancel: Callable[[], None] | None = None) -> bool:
    """True when ``path`` is a file of exactly ``size`` bytes with that SHA-256."""
    try:
        if not path.is_file() or path.stat().st_size != size:
            return False
        return file_sha256(path, check_cancel=check_cancel) == sha256.lower()
    except OSError:
        return False


@contextlib.contextmanager
def exclusive_lock(path: Path, busy_message: str, *, strict: bool = False) -> Generator[None]:
    """Hold ``path`` (a lock file) against other threads and processes.

    Non-blocking: a held lock raises :class:`DownloadError` with
    ``busy_message`` at once, since the other holder is doing the same work
    right now. The OS drops the lock when its process dies, so a crash never
    leaves it held. A file system without locks (some network drives) goes
    on without one, logged, unless ``strict`` requires confirmed ownership.
    """
    from .config import _lock_is_contended

    fh = open(path, "a+b")
    locked = False
    try:
        try:
            if sys.platform == "win32":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as e:
            if _lock_is_contended(e):
                raise DownloadError(busy_message) from e
            if strict:
                raise DownloadError(f"Could not lock model publication: {e}") from e
            logger.warning("Could not lock %s (%s); going on without the lock", path, e)
        try:
            yield
        finally:
            if locked:
                try:
                    if sys.platform == "win32":
                        import msvcrt
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
    finally:
        fh.close()


def part_stat(path: Path, *, recover: bool = False) -> os.stat_result | None:
    """Inspect a partial without following aliases into another file."""
    if recover:
        _sweep_private_parts(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        raise DownloadError("The saved partial is not a private regular file; use another download folder.")
    return info


def _part_identity(info: os.stat_result) -> tuple[int, int]:
    if not stat.S_ISREG(info.st_mode) or not info.st_ino:
        raise PartIdentityError("The partial file identity could not be verified.")
    return info.st_dev, info.st_ino


def _open_partial_reader(path: Path) -> BinaryIO:
    if os.name != "nt":
        return path.open("rb")

    import msvcrt
    from _winapi import CloseHandle, CreateFile, FILE_GENERIC_READ

    # Keep a reference to the file across rename on Windows. Do not follow a
    # reparse point that appeared after the path check.
    share_read_write_delete = 7
    open_existing = 3
    open_reparse_point = 0x00200000
    handle = CreateFile(str(path), FILE_GENERIC_READ, share_read_write_delete, 0,
                        open_existing, open_reparse_point, 0)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        CloseHandle(handle)
        raise
    try:
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _same_open_partial(reader: BinaryIO, path: Path) -> bool:
    """Confirm continuity by comparing two open file handles after the rename."""
    try:
        with _open_partial_reader(path) as entry:
            original = os.fstat(reader.fileno())
            current = os.fstat(entry.fileno())
            return (_part_identity(original) == _part_identity(current)
                    and current.st_nlink == 1)
    except (OSError, DownloadError):
        return False


def _fresh_part_prefix(part: Path, lock_name: str) -> str:
    # File and manifest downloads can use different locks in the same folder.
    key = os.fsencode(lock_name) + b"\0" + os.fsencode(part.name)
    return f".wts-download-{hashlib.sha256(key).hexdigest()[:24]}-"


def _plain_dir_stat(folder: Path) -> os.stat_result | None:
    try:
        info = folder.lstat()
    except OSError:
        return None
    if (stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        return info
    return None


def _same_plain_dir(folder: Path, expected: os.stat_result | None) -> bool:
    if expected is None or not expected.st_ino:
        return False
    current = _plain_dir_stat(folder)
    return current is not None and os.path.samestat(current, expected)


# Some FAT/exFAT and network drives report inode 0 for everything, so a file ID cannot say whether a
# scratch folder is still the one this app made. On such a volume the app writes this marker into the
# folder at creation: the folder's own name and a random token (kept in memory while the download
# runs). Cleanup then needs the same plain folder, an intact marker and nothing else but the payload.
_SCRATCH_MARKER = "owner.json"


def _write_scratch_marker(folder: Path) -> str | None:
    token = secrets.token_hex(16)
    try:
        with open(folder / _SCRATCH_MARKER, "x", encoding="utf-8") as marker:
            json.dump({"name": folder.name, "token": token}, marker)
            marker.flush()
            os.fsync(marker.fileno())
    except OSError as exc:
        logger.debug("Could not mark download scratch %s: %s", folder, exc)
        return None
    return token


def _scratch_token(folder: Path) -> str | None:
    """The token in *folder*'s marker, when that is a small plain file written for this very folder."""
    marker = folder / _SCRATCH_MARKER
    try:
        info = marker.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_size > 512
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            return None
        record = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    token = record.get("token") if isinstance(record, dict) else None
    if (isinstance(record, dict) and record.get("name") == folder.name and isinstance(token, str)
            and re.fullmatch(r"[0-9a-f]{32}", token)):
        return token
    return None


def _owns_scratch(folder: Path, expected: os.stat_result | None, token: str | None) -> bool:
    """True while *folder* is still the plain directory this app made."""
    if expected is None:
        return False
    if expected.st_ino:
        return _same_plain_dir(folder, expected)
    current = _plain_dir_stat(folder)
    return (token is not None and current is not None and not current.st_ino
            and current.st_dev == expected.st_dev and _scratch_token(folder) == token)


def _same_scratch_payload(saved: os.stat_result, latest: os.stat_result, *, file_ids: bool) -> bool:
    if file_ids:
        return bool(saved.st_ino) and os.path.samestat(latest, saved)
    # No IDs to compare: a rewritten or replaced file still changes its size or write time.
    return ((saved.st_dev, saved.st_ino, saved.st_size, saved.st_mtime_ns)
            == (latest.st_dev, latest.st_ino, latest.st_size, latest.st_mtime_ns))


def _clean_fresh_folder(folder: Path, expected: os.stat_result | None, token: str | None = None) -> None:
    """Remove a scratch folder this app made, and only that; *token* is its marker's on a volume without IDs."""
    try:
        file_ids = bool(expected is not None and expected.st_ino)
        if not _owns_scratch(folder, expected, token):
            return
        names = {child.name for child in folder.iterdir()}
        if names - {"payload"} - (set() if file_ids else {_SCRATCH_MARKER}):
            return
        payload = folder / "payload"
        saved = part_stat(payload) if "payload" in names else None
        if not _owns_scratch(folder, expected, token):
            return
        if saved is not None:
            latest = part_stat(payload)
            if (latest is None or not _same_scratch_payload(saved, latest, file_ids=file_ids)
                    or not _owns_scratch(folder, expected, token)):
                return
            payload.unlink()
        if _SCRATCH_MARKER in names and not file_ids:
            if not _owns_scratch(folder, expected, token):
                return
            (folder / _SCRATCH_MARKER).unlink()
        folder.rmdir()
    except (OSError, DownloadError) as exc:
        logger.debug("Could not clean fresh download scratch %s: %s", folder, exc)


def sweep_fresh_parts(part: Path, *, lock_name: str = "") -> None:
    """Remove abandoned private transfers while holding the destination lock."""
    prefix = _fresh_part_prefix(part, lock_name)
    for folder in part.parent.glob(prefix + "*"):
        # Match the suffix emitted by mkdtemp as well as the destination key.
        if re.fullmatch(r"[a-z0-9_]{8}", folder.name.removeprefix(prefix)):
            info = _plain_dir_stat(folder)
            # A crashed run on a volume without IDs left only its marker to go by.
            token = _scratch_token(folder) if info is not None and not info.st_ino else None
            _clean_fresh_folder(folder, info, token)


@contextlib.contextmanager
def fresh_part(part: Path, reason: DownloadError, *, lock_name: str = "") -> Generator[Path]:
    """Keep the saved partial and put the new file on the same volume."""
    logger.warning("%s Preserving saved bytes and starting a fresh download for %s.", reason, part.name)
    folder = Path(tempfile.mkdtemp(prefix=_fresh_part_prefix(part, lock_name), dir=part.parent))
    created = _plain_dir_stat(folder)
    token = _write_scratch_marker(folder) if created is not None and not created.st_ino else None
    try:
        yield folder / "payload"
    finally:
        _clean_fresh_folder(folder, created, token)


def partial_fingerprint(path: Path) -> _PartFingerprint | None:
    """Remember a safely identified partial before attempting to resume it."""
    try:
        info = part_stat(path)
        if info is not None:
            return _stat_fingerprint(info)
    except (OSError, DownloadError):
        pass
    return None


def _stat_fingerprint(info: os.stat_result) -> _PartFingerprint:
    return (*_part_identity(info), info.st_size, info.st_mtime_ns)


@contextlib.contextmanager
def retire_part(path: Path, expected: _PartFingerprint | None, *,
                rename: Callable[[Path, Path], None] | None = None) -> Generator[None]:
    """Move the shared partial aside, reclaiming it only after publication."""
    if not os.path.lexists(path):
        yield
        return
    folder = Path(tempfile.mkdtemp(prefix=f".{path.name[:64]}.saved-", dir=path.parent))
    created = _plain_dir_stat(folder)
    previous = folder / "previous"
    retired = None
    try:
        with contextlib.ExitStack() as stack:
            reader = None
            if expected is not None and partial_fingerprint(path) == expected:
                try:
                    opened = stack.enter_context(_open_partial_reader(path))
                    if _stat_fingerprint(os.fstat(opened.fileno())) == expected:
                        reader = opened
                except (OSError, DownloadError):
                    pass  # Still keep the earlier entry aside if its identity is uncertain.
            try:
                (rename or os.rename)(path, previous)
            except FileNotFoundError:
                pass
            else:
                if reader is not None and expected is not None and _same_plain_dir(folder, created):
                    candidate = partial_fingerprint(previous)
                    # Path IDs can change across rename. Equal metadata alone
                    # cannot justify deleting a raced-in file.
                    if (candidate is not None and candidate[2:] == expected[2:]
                            and _same_open_partial(reader, previous)):
                        retired = candidate
        yield
        if (retired is not None and _same_plain_dir(folder, created) and partial_fingerprint(previous) == retired
                and _same_plain_dir(folder, created)):
            _unlink(previous)
    finally:
        if not _same_plain_dir(folder, created) or os.path.lexists(previous):
            logger.warning("The earlier saved partial is retained at %s", previous)
        else:
            with contextlib.suppress(OSError):
                folder.rmdir()


def _copy_prefix(source: BinaryIO, target: BinaryIO, size: int,
                 check_cancel: Callable[[], None]) -> None:
    while size:
        check_cancel()
        chunk = source.read(min(size, 1 << 20))
        if not chunk:
            raise DownloadError("The saved prefix changed while it was copied.")
        target.write(chunk)
        size -= len(chunk)
    target.flush()
    os.fsync(target.fileno())


def _publish_part_exclusive(source: Path, target: Path,
                            check_cancel: Callable[[], None], *,
                            record_created: Callable[[tuple[int, int]], None] = lambda _: None,
                            ) -> tuple[int, int]:
    """Publish without replacing a file another writer inserted at target."""
    identity = _part_identity(source.stat())
    if _PART_WINDOWS:
        os.rename(source, target)  # Windows rename refuses an existing target.
    else:
        try:
            os.link(source, target)
        except FileExistsError:
            raise
        except OSError:
            # Filesystems without hardlinks still get exclusive publication.
            size = source.stat().st_size
            _check_free_space(target.parent, size)
            with open(source, "rb") as reader, open(target, "x+b") as writer:
                identity = _part_identity(os.fstat(writer.fileno()))
                record_created(identity)
                _copy_prefix(reader, writer, size, check_cancel)
        source.unlink()
    return identity


def _record_private_state(folder: Path, record: dict) -> None:
    # A forced exit must leave either the old or the complete new record.
    pending = folder / "state.next"
    with open(pending, "x", encoding="utf-8") as state:
        json.dump(record, state)
        state.flush()
        os.fsync(state.fileno())
    os.replace(pending, folder / "state.json")


def _sweep_private_parts(path: Path) -> None:
    """Recover or remove at most 32 confirmed, unlocked preparation records."""
    pattern = glob.escape(f".{path.name[:64]}.private-") + "*"
    for folder in itertools.islice(path.parent.glob(pattern), 32):
        remove_folder = False
        try:
            info = folder.lstat()
            if (not stat.S_ISDIR(info.st_mode) or folder.is_symlink()
                    or getattr(info, "st_file_attributes", 0)
                    & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                continue
            pending = folder / "state.next"
            state = pending if os.path.lexists(pending) else folder / "state.json"
            if state.is_symlink() or state.stat().st_size > 4096:
                continue
            record = json.loads(state.read_text(encoding="utf-8"))
            if (not isinstance(record, dict) or record.get("schema") != 1
                    or record.get("part") != str(path.absolute())
                    or type(record.get("offset")) is not int or record["offset"] < 0):
                continue
            old, private = tuple(record["old"]), tuple(record["private"])
            published = tuple(record.get("published", private))
            if any(len(value) != 2 or any(type(n) is not int for n in value)
                   for value in (old, private, published)):
                continue
            lease = folder / "lease"
            if lease.is_symlink():
                continue
            with exclusive_lock(lease, "Partial preparation is still active", strict=True):
                if {p.name for p in folder.iterdir()} - {"prefix", "previous", "state.json", "state.next", "lease"}:
                    continue
                previous, prefix = folder / "previous", folder / "prefix"
                files = [(p, expected) for p, expected in ((previous, old), (prefix, private))
                         if os.path.lexists(p)]
                if any(p.is_symlink() or _part_identity(p.lstat()) != expected for p, expected in files):
                    continue
                try:
                    current = path.lstat()
                except FileNotFoundError:
                    current = None
                if current is not None and (not stat.S_ISREG(current.st_mode)
                        or getattr(current, "st_file_attributes", 0)
                        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
                    continue
                if current is None and previous.exists():
                    def record_created(created: tuple[int, int]) -> None:
                        record["published"] = created
                        _record_private_state(folder, record)
                    restored = _publish_part_exclusive(previous, path, lambda: None,
                                                       record_created=record_created)
                    current = part_stat(path)
                    if current is None or _part_identity(current) != restored:
                        continue
                    old = restored
                if current is None:
                    continue
                current_id = _part_identity(current)
                if current_id not in (old, private, published):
                    continue
                if current_id == published and current.st_size < record["offset"]:
                    # A no-hardlink filesystem can die during exclusive copy.
                    # Only this recorded new inode may be repaired in place.
                    saved = prefix if prefix.exists() else previous
                    if not saved.exists() or saved.stat().st_size < record["offset"]:
                        continue
                    with open(saved, "rb") as reader, open(path, "r+b") as writer:
                        if (_part_identity(os.fstat(writer.fileno())) != published
                                or _part_identity(path.lstat()) != published):
                            continue
                        _copy_prefix(reader, writer, record["offset"], lambda: None)
                for p, _ in files:
                    p.unlink(missing_ok=True)
                (folder / "state.json").unlink(missing_ok=True)
                pending.unlink(missing_ok=True)
                remove_folder = True
            if remove_folder:
                lease.unlink()
                folder.rmdir()
        except (OSError, ValueError, TypeError, KeyError, DownloadError):
            # Unknown data and live leases are never cleanup permission.
            continue


def _local_prefix(path: Path, before: os.stat_result) -> bool:
    """Only trust single-link counts on known local volumes, never SMB."""
    from .paths import keeps_file_identity

    try:
        resolved = path.resolve(strict=True)
        if sys.platform == "linux":
            # Includes mounted ext4 volumes outside the system/home drive.
            local = Path(f"/sys/dev/block/{os.major(before.st_dev)}:{os.minor(before.st_dev)}").exists()
        elif sys.platform == "darwin":
            from .paths import darwin_local_volume
            local = darwin_local_volume(resolved)
        else:
            local = os.name == "nt" and keeps_file_identity(str(resolved))
        if local:
            with _open_partial_reader(path) as reader:
                opened = os.fstat(reader.fileno())
                return opened.st_nlink == 1 and _stat_fingerprint(opened) == _stat_fingerprint(before)
    except OSError:
        pass
    return False


def prepare_part(path: Path, offset: int, *,
                 check_cancel: Callable[[], None] = lambda: None) -> tuple[int, int] | None:
    """Detach an existing prefix before network I/O; link counts may lie."""
    if offset < 0:
        raise DownloadError("The saved partial has an invalid resume offset.")
    _sweep_private_parts(path)
    before = part_stat(path)
    if offset and (before is None or before.st_size < offset):
        raise PartIdentityError("The saved partial changed before it could be resumed.")
    check_cancel()
    if before is None:
        return None
    identity = _part_identity(before)
    original = (*identity, before.st_size, before.st_mtime_ns)
    try:
        _check_free_space(path.parent, offset)
    except DownloadError:
        # Append only, never truncate an existing suffix. open_part rechecks
        # the handle and path before writing. The final digest is mandatory.
        if offset == before.st_size and _local_prefix(path, before):
            return identity
        raise
    scratch = Path(tempfile.mkdtemp(prefix=f".{path.name[:64]}.private-", dir=path.parent))
    created = _plain_dir_stat(scratch)
    snapshot, previous = scratch / "prefix", scratch / "previous"
    moved = keep = False
    detached = None
    reader = None
    lease = exclusive_lock(scratch / "lease", "Partial preparation is already active", strict=True)
    lease.__enter__()
    try:
        try:
            reader = _open_partial_reader(path)
        except OSError as exc:
            raise PartIdentityError("The saved partial could not be opened for verification.") from exc
        with open(snapshot, "x+b") as writer:
            opened = os.fstat(reader.fileno())
            current = part_stat(path)
            if (current is None or _part_identity(opened) != identity
                    or _part_identity(current) != identity):
                raise PartIdentityError("The saved partial changed before it could be copied.")
            record = {"schema": 1, "part": str(path.absolute()), "old": identity,
                      "private": _part_identity(os.fstat(writer.fileno())), "offset": offset}
            _record_private_state(scratch, record)
            def record_created(created: tuple[int, int]) -> None:
                record["published"] = created
                _record_private_state(scratch, record)
            _copy_prefix(reader, writer, offset, check_cancel)
            after = os.fstat(reader.fileno())
            if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                raise DownloadError("The saved partial changed while it was copied.")
        if offset == before.st_size:
            os.utime(snapshot, ns=(before.st_atime_ns, before.st_mtime_ns))
        check_cancel()
        current = part_stat(path)
        if current is None or _part_identity(current) != identity:
            raise PartIdentityError("The saved partial changed before it could be detached.")
        # Claim the old entry rather than overwriting it. A raced-in file is
        # retained and restored without ever opening it for modification.
        os.rename(path, previous)
        moved = True
        if _same_plain_dir(scratch, created) and _same_open_partial(reader, previous):
            detached = partial_fingerprint(previous)
        if detached != original:
            raise PartIdentityError("The saved partial changed while it was detached.")
        private = _publish_part_exclusive(snapshot, path, check_cancel, record_created=record_created)
        current = part_stat(path)
        if current is None or _part_identity(current) != private:
            raise PartIdentityError("The private partial changed before it could be opened.")
        return private
    except BaseException as exc:
        if moved:
            # Recovery itself can fail; preserve the claimed bytes first.
            keep = True
            if _same_plain_dir(scratch, created) and not os.path.lexists(path):
                try:
                    unchanged = (detached is not None and detached[2:] == original[2:]
                                 and partial_fingerprint(previous) == detached)
                    _publish_part_exclusive(previous, path, lambda: None, record_created=record_created)
                    if (unchanged and reader is not None and isinstance(exc, PartIdentityError)
                            and _same_open_partial(reader, path)):
                        restored = partial_fingerprint(path)
                        if restored is not None and restored[2:] == original[2:]:
                            exc.restoration = original, restored
                except Exception:  # noqa: BLE001 - never erase a failed recovery
                    pass
            keep = os.path.lexists(previous)
        raise
    finally:
        if not _same_plain_dir(scratch, created):
            keep = True
        elif not keep and os.path.lexists(previous):
            keep = (reader is None or detached is None or partial_fingerprint(previous) != detached
                    or not _same_open_partial(reader, previous) or not _same_plain_dir(scratch, created))
        if reader is not None:
            reader.close()
        lease.__exit__(None, None, None)
        if keep:
            logger.warning("The earlier saved partial is retained at %s", previous)
        else:
            for owned in (snapshot, previous, scratch / "state.json", scratch / "state.next", scratch / "lease"):
                try:
                    owned.unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                scratch.rmdir()
            except OSError:
                pass


@contextlib.contextmanager
def open_part(path: Path, offset: int, *,
              prepared: tuple[int, int] | None = None) -> Generator[BinaryIO, None, None]:
    """Recheck the prepared identity and length before appending."""
    identity = prepared if prepared is not None else prepare_part(path, offset)
    with open(path, "r+b" if identity is not None else "x+b") as stream:
        opened = os.fstat(stream.fileno())
        current = part_stat(path)
        opened_identity = _part_identity(opened)
        if opened.st_nlink != 1 or current is None:
            raise DownloadError("The saved partial changed before it could be written.")
        if identity is not None and opened_identity != identity:
            raise PartIdentityError("The prepared partial reports a different file identity.")
        if opened_identity != _part_identity(current):
            raise PartIdentityError("The partial file handle and path report different identities.")
        if opened.st_size != offset:
            raise DownloadError("The saved partial changed before it could be written.")
        stream.seek(offset)
        yield stream


def replace_with_retry(src: Path, dst: Path, attempts: int = 10, delay: float = 0.5, *,
                       check_cancel: Callable[[], None] | None = None) -> None:
    """``os.replace`` that waits out a Windows virus scanner holding a fresh file.

    Windows refuses to rename a file (or a folder holding one) that another
    program has open, and scanners open every new DLL and archive for a
    moment. Other errors, and the last refusal, are raised.
    """
    _move_with_retry(os.replace, src, dst, attempts, delay, check_cancel=check_cancel)


def rename_with_retry(src: Path, dst: Path) -> None:
    """:func:`replace_with_retry` for a new name: Windows refuses an existing one."""
    _move_with_retry(os.rename, src, dst)


def adopt_verified_part(parts: Iterable[Path], dest: Path, *, size: int, sha256: str,
                        check_cancel: Callable[[], None] | None = None) -> bool:
    """Install a finished download that an earlier try could not rename.

    True when one of ``parts`` matches the pin and is now ``dest``. A rename
    that is refused again raises, and the finished file stays for next time.
    """
    for part in parts:
        if not is_verified(part, size, sha256, check_cancel=check_cancel):
            continue
        with exclusive_lock(dest.with_name(dest.name + ".lock"),
                            "The model is being published by another download. Try again shortly.",
                            strict=True):
            try:
                replace_with_retry(part, dest, check_cancel=check_cancel)
            except FileNotFoundError:
                continue  # its own download has just installed or removed it
        return True
    return False


def _move_with_retry(move: Callable[[Path, Path], None], src: Path, dst: Path,
                     attempts: int = 10, delay: float = 0.5, *,
                     check_cancel: Callable[[], None] | None = None) -> None:
    for attempt in range(attempts):
        if check_cancel is not None:
            check_cancel()
        try:
            move(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


class _ReadContext:
    """Own only this verified request's responses, including failed redirects."""

    def __init__(self, check_cancel: Callable[[], None], timeout: float):
        self.check_cancel = check_cancel
        self.timeout = timeout
        self.readers: dict[_PollingReader, http.client.HTTPResponse] = {}

    def __enter__(self) -> _ReadContext:
        return self

    def __exit__(self, *_args: Any) -> None:
        # open() can fail before yielding a response. Do not let a stored
        # traceback retain its socket, or a cleanup error hide cancellation.
        for reader, response in tuple(self.readers.items()):
            # urllib can fail while draining a redirect body, before returning
            # the response to its caller. Close it while its buffer is live.
            with contextlib.suppress(Exception):
                response.close()
            with contextlib.suppress(Exception):
                reader.close()
            with contextlib.suppress(Exception):
                reader.sock.close()


class _PollingReader(io.RawIOBase):
    """Poll recv directly; retrying a timed-out SocketIO would poison it."""

    def __init__(self, sock: Any, context: _ReadContext):
        self.sock = sock
        self.context = context
        # Keep the transport alive when urllib closes its connection object.
        # Never read through this SocketIO; it owns only a socket reference.
        self.holder = sock.makefile("rb", buffering=0)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        if self.closed:
            raise ValueError("read of closed download")
        if not len(buffer):
            return 0
        previous = self.sock.gettimeout()
        deadline = time.monotonic() + self.context.timeout
        try:
            while True:
                self.context.check_cancel()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("timed out waiting for download bytes")
                self.sock.settimeout(min(0.1, remaining))
                try:
                    return self.sock.recv_into(buffer)
                except socket.timeout:
                    continue
        finally:
            # CONNECT's temporary response must leave the following TLS
            # handshake with the original timeout, not our polling interval.
            with contextlib.suppress(OSError):
                self.sock.settimeout(previous)

    def close(self) -> None:
        if self.closed:
            return
        try:
            self.holder.close()
        finally:
            self.context.readers.pop(self, None)
            super().close()


def _download_connection(base: Any, req: urllib.request.Request) -> Any:
    context = getattr(req, "_verified_download_context", None)
    if context is None:
        return base  # Best-effort config/stats requests retain stdlib behavior.

    class Response(http.client.HTTPResponse):
        def __init__(self, sock: Any, *args: Any, **kwargs: Any):
            super().__init__(sock, *args, **kwargs)
            original = self.fp
            raw = None
            try:
                raw = _PollingReader(sock, context)
                self.fp = io.BufferedReader(raw)
                context.readers[raw] = self
            except BaseException:
                with contextlib.suppress(Exception):
                    self.close()
                if raw is not None:
                    with contextlib.suppress(Exception):
                        raw.close()
                raise
            finally:
                if original is not None:
                    original.close()

    def connection(host: str, **kwargs: Any) -> http.client.HTTPConnection:
        conn = base(host, **kwargs)
        conn.response_class = Response
        return conn

    return connection


class _DownloadHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):  # noqa: ANN001
        return self.do_open(_download_connection(http.client.HTTPConnection, req), req)


class _DownloadHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):  # noqa: ANN001
        # Preserve the supplied trust context and stdlib proxy/CONNECT path.
        kwargs: dict[str, Any] = {"context": getattr(self, "_context")}
        if hasattr(self, "_check_hostname"):  # Removed by Python 3.12.
            kwargs["check_hostname"] = getattr(self, "_check_hostname")
        return self.do_open(_download_connection(http.client.HTTPSConnection, req), req, **kwargs)


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but never from https to anything else."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        if req.full_url.lower().startswith("https:") and not newurl.lower().startswith("https:"):
            raise urllib.error.HTTPError(
                newurl, code, f"refused a redirect away from https to {newurl}", headers, fp)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        context = getattr(req, "_verified_download_context", None)
        if redirected is not None and context is not None:
            setattr(redirected, "_verified_download_context", context)
        return redirected


class _DownloadOpener:
    def open(self, req: urllib.request.Request, timeout: float) -> Any:
        # ProxyHandler snapshots system and environment settings at construction.
        opener = urllib.request.build_opener(_HttpsOnlyRedirects, _DownloadHTTPHandler, _DownloadHTTPSHandler)
        return opener.open(req, timeout=timeout)


_opener = _DownloadOpener()


def urlopen_https_only(req, timeout: float):  # noqa: ANN001
    """``urllib.request.urlopen`` that never follows a redirect from https to
    another scheme (what the request carries would travel in clear).

    Used for the small best-effort fetches and posts (online config, update
    check, usage statistics, problem report). A replaced
    ``urllib.request.urlopen`` (a test double) is honoured as it is.
    """
    stdlib = getattr(urllib.request.urlopen, "__module__", "") == "urllib.request"
    if not stdlib:
        return urllib.request.urlopen(req, timeout=timeout)
    return _opener.open(req, timeout=timeout)


def _check_free_space(folder: Path, needed: int) -> None:
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return  # unknown: let the write itself fail if the disk is full
    if free < needed + _FREE_SPACE_MARGIN:
        raise DownloadError(
            f"Not enough free disk space in {folder}: the download needs "
            f"{(needed + _FREE_SPACE_MARGIN) / 1e6:.0f} MB, {free / 1e6:.0f} MB are free."
        )


_CONTENT_RANGE_RE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.IGNORECASE)


def _resume_offset(response: object, offset: int) -> int:
    """Where the body of ``response`` starts: ``offset`` for a matching 206, else 0.

    A 200 means the server ignored the range and sends the whole file; a 206
    for a different range is treated the same way (start over).
    """
    status = getattr(response, "status", 200)
    if offset and status == 206:
        m = _CONTENT_RANGE_RE.match(response.headers.get("Content-Range") or "")  # type: ignore[attr-defined]
        if m and int(m.group(1)) == offset:
            return offset
    return 0


def download_verified(
    url: str,
    dest: Path,
    *,
    size: int,
    sha256: str,
    what: str,
    progress_cb: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    chunk_size: int = 1 << 18,
    timeout: float = 60.0,
) -> Path:
    """Download ``url`` to ``dest`` if it is not there yet; return ``dest``.

    ``size`` and ``sha256`` are the pinned values the file must match.
    ``what`` names the action for the Work offline refusal ("downloading
    ..."). ``progress_cb(done_bytes, total_bytes)`` is called as bytes
    arrive (from this thread). Raises :class:`DownloadCancelled` when
    ``cancel_event`` is set, :class:`DownloadError` on any other failure,
    and ``core.offline.OfflineModeError`` while Work offline is on.
    """
    def check_cancel() -> None:
        raise_if_cancelled(cancel_event, what)
    check_cancel()
    sha256 = sha256.lower()
    if is_verified(dest, size, sha256, check_cancel=check_cancel):
        check_cancel()
        return dest
    offline.require_online(what)
    from .storage import ensure_directory
    ensure_directory(dest.parent)
    busy = ("This file is already being downloaded (another window of the app?); "
            "wait for that download to finish.")
    with exclusive_lock(dest.with_name(dest.name + ".lock"), busy, strict=True), contextlib.ExitStack() as stack:
        check_cancel()
        if is_verified(dest, size, sha256, check_cancel=check_cancel):  # the prior holder finished it
            check_cancel()
            return dest
        stack.enter_context(keep_awake())
        shared_part = part = part_path(dest)
        sweep_fresh_parts(part)
        restarted = False

        def restart(prefix: _PartFingerprint | None) -> Path:
            # Keep the prepared prefix until a complete replacement verifies.
            nonlocal part, saved, restarted
            check_cancel()
            saved = prefix
            restarted = True
            try:
                part = stack.enter_context(fresh_part(shared_part, DownloadError("Resume range refused.")))
            except OSError as exc:
                raise DownloadError(f"Could not restart the download for {what}: {exc}") from exc
            return part

        def fetch_whole_file() -> None:
            for _attempt in range(_MAX_RESTARTS + 1):
                if _fetch(url, part, size=size, what=what, progress_cb=progress_cb,
                          cancel_event=cancel_event, chunk_size=chunk_size, timeout=timeout,
                          fresh=part != shared_part, restart=restart):
                    return
            raise DownloadError(f"Could not download {what}: the server kept refusing the resume.")

        saved = partial_fingerprint(part)
        resumed = part.is_file()
        try:
            fetch_whole_file()
            check_cancel()
            if resumed and part == shared_part and file_sha256(part, check_cancel=check_cancel) != sha256:
                # The kept prefix may be from another pin. Give the server one clean transfer.
                logger.info("Resumed %s does not verify; downloading it again from the start", dest.name)
                _unlink(part)
                fetch_whole_file()
        except PartIdentityError as exc:
            check_cancel()
            saved = exc.retirement_fingerprint(saved)
            part = stack.enter_context(fresh_part(part, exc))
            fetch_whole_file()
        check_cancel()
        checksum = file_sha256(part, check_cancel=check_cancel)
        check_cancel()
        if checksum != sha256:
            _unlink(part)
            raise DownloadError(
                f"The file for {what} does not match its pinned checksum; it was deleted, "
                "not installed. Try again later."
            )
        def rename(src: Path, dst: Path) -> None:
            _move_with_retry(os.rename, src, dst, check_cancel=check_cancel)

        retirement = (retire_part(shared_part, saved, rename=rename)
                      if part != shared_part and not restarted else contextlib.nullcontext())
        try:
            with retirement:
                replace_with_retry(part, dest, check_cancel=check_cancel)
        except OSError as e:
            raise DownloadError(f"Could not save the file for {what}: {e}") from e
        # A refused range leaves a usable prefix. Retire it only after the
        # verified replacement lands, so a failed install still resumes.
        if restarted and saved is not None and partial_fingerprint(shared_part) == saved:
            try:
                with retire_part(shared_part, saved):
                    pass
            except (OSError, DownloadError):
                logger.warning("Could not remove the old partial for %s", dest.name, exc_info=True)
    logger.info("Downloaded and verified %s (%d bytes)", dest, size)
    return dest


def _fetch(
    url: str,
    part: Path,
    *,
    size: int,
    what: str,
    progress_cb: ProgressCallback | None,
    cancel_event: threading.Event | None,
    chunk_size: int,
    timeout: float,
    restart: Callable[[_PartFingerprint | None], Path],
    fresh: bool = False,
) -> bool:
    """Bring ``part`` to ``size`` bytes. False = start over (the range was refused)."""
    info = None if fresh else part_stat(part, recover=True)
    offset = info.st_size if info is not None else 0
    if offset > size:
        _unlink(part)
        offset = 0
    if not fresh and offset == size:
        return True
    def check_cancel() -> None:
        raise_if_cancelled(cancel_event, what)
    prepared = None if fresh else prepare_part(part, offset, check_cancel=check_cancel)
    # Prefix copying has its own check. Measure the remaining transfer after
    # that temporary peak, when any retained alias is reflected in free space.
    _check_free_space(part.parent, size - offset)
    # prepare_part may have changed the inode. Capture it before any network
    # wait so retirement cannot mistake a concurrent replacement for ours.
    prefix = partial_fingerprint(part) if offset else None
    if prefix is not None and prefix[:2] != prepared:
        prefix = None
    headers = {"User-Agent": _USER_AGENT}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    req = urllib.request.Request(url, headers=headers)
    context = _ReadContext(check_cancel, timeout)
    setattr(req, "_verified_download_context", context)
    try:
        # Preparing a saved prefix or restarting after HTTP 416 can take
        # long enough for Work offline or cancellation to change.
        check_cancel()
        offline.require_online(what)
        check_cancel()
        with context, _opener.open(req, timeout=timeout) as r:
            if r.headers.get("Content-Type", "").partition(";")[0].strip().lower() == "text/html":
                raise DownloadError(f"Could not download {what}: received an HTML page instead of file data.")
            start = _resume_offset(r, offset)
            if offset and not start:
                _check_free_space(part.parent, size)
                part = restart(prefix)
                fresh = True
            done = start
            last_pct = -1
            # Return available payload before waiting for a full chunk, so a
            # cancelled read keeps the prefix already received. Simple injected
            # response doubles may only implement read().
            read_chunk = getattr(r, "read1", r.read)
            writer = part.open("xb") if fresh else open_part(part, start, prepared=prepared)
            with writer as f:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise DownloadCancelled(f"Cancelled {what}; it resumes next time.")
                    chunk = read_chunk(chunk_size)
                    if not chunk:
                        break
                    if done + len(chunk) > size:
                        f.close()
                        _unlink(part)
                        raise DownloadError(
                            f"The file for {what} is larger than expected; it was deleted."
                        )
                    f.write(chunk)
                    done += len(chunk)
                    if progress_cb is not None:
                        pct = done * 100 // size if size else 100
                        if pct != last_pct:
                            last_pct = pct
                            progress_cb(done, size)
                f.flush()
                os.fsync(f.fileno())
    except DownloadError:
        raise
    except offline.OfflineModeError:
        raise
    except urllib.error.HTTPError as e:
        if e.code == 416 and offset:  # the range is past the server's end
            restart(prefix)
            return False
        raise DownloadError(f"Could not download {what}: {e}") from e
    except Exception as e:  # noqa: BLE001 -- network drops, timeouts, cut streams
        raise DownloadError(
            f"Could not download {what}: {e}. Try again; it resumes where it stopped."
        ) from e
    if done < size:
        raise DownloadError(
            f"The download for {what} stopped early ({done} of {size} bytes). "
            "Try again; it resumes where it stopped."
        )
    return True


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.warning("Could not delete %s: %s", path, e)
