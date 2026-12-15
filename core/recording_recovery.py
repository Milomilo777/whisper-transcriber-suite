"""Ownership and read-only discovery of interrupted local captures."""
from __future__ import annotations

import logging
import os
import re
import stat
import struct
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Callable, Iterator

from ._checkpoint import _FSYNC_UNSUPPORTED, _flush_to_disk

logger = logging.getLogger(__name__)

MARKER = ".recording"
LIVE_AUDIO = "live-session.wav"
JOURNAL = "live-journal.txt"
# The RIFF length includes 36 bytes before the mono PCM16 samples.
MAX_PCM_BYTES = (0xFFFFFFFF - 36) & ~1
_ReportError = Callable[[OSError], None]


def has_marker(folder: Path) -> bool:
    """An access error cannot establish that a folder is free to use."""
    try:
        (folder / MARKER).lstat()
    except FileNotFoundError:
        return False
    return True


def sync_directory(folder: Path) -> None:
    """Persist new directory entries where the filesystem permits it."""
    if sys.platform == "win32":
        return
    try:
        fd = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError as error:
        if error.errno not in _FSYNC_UNSUPPORTED:
            raise
        # Some removable drives don't support directory sync.
        logger.warning("Could not sync recording folder %s: %s", folder, error)


def _lock(stream: IO[bytes]) -> None:
    """Never wait on a recorder or guess ownership from a PID or an age."""
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _info(path: Path, *, directory: bool = False) -> os.stat_result:
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not valid or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError(f"Unexpected recording entry: {path}")
    return info


class CaptureLease:
    """One new folder per capture. Only its creator can retire the marker."""

    def __init__(self, audio: Path):
        self.path = audio.with_name(MARKER)
        if os.path.lexists(audio) or os.path.lexists(audio.with_name(JOURNAL)):
            raise FileExistsError(str(audio.parent))
        stream = self.path.open("x+b")
        try:
            _lock(stream)
            # Hold the lock through reservation and publication. Keep the
            # file ID across restarts, even if another WAV takes its name.
            with audio.open("xb") as recording:
                self.audio_stamp = os.fstat(recording.fileno())
            stream.write(f"{audio.name}\n{self.audio_stamp.st_ino}".encode("ascii"))
            _flush_to_disk(stream)
            for folder in (audio.parent, audio.parent.parent, audio.parent.parent.parent):
                sync_directory(folder)
        except BaseException:
            stream.close()
            raise
        self._stream = stream

    def release(self) -> None:
        """Leave an interrupted capture discoverable once all writers exit."""
        self._stream.close()

    def owns(self, folder: Path) -> bool:
        """Only the still-open creator may save into a marked session."""
        return (not self._stream.closed and folder == self.path.parent
                and os.path.samestat(os.fstat(self._stream.fileno()), _info(self.path)))

    def finish(self) -> None:
        """A clean Stop retires only this marker, never a replacement file."""
        if self._stream.closed:
            return
        try:
            owned = os.fstat(self._stream.fileno())
            # A scanner between close and unlink must see a completed take.
            self._stream.truncate(0)
            _flush_to_disk(self._stream)
        except OSError as error:
            logger.warning("Could not retire recording marker %s: %s", self.path, error)
            return
        finally:
            self.release()
        try:
            if os.path.samestat(owned, _info(self.path)):
                self.path.unlink()
        except OSError:
            pass  # The empty marker is already retired.


@contextmanager
def _claim(folder: Path) -> Iterator[tuple[Path, os.stat_result, int]]:
    """Recheck the lock on every action and hold it for the entire read."""
    _info(folder.parent, directory=True)
    _info(folder, directory=True)
    path = folder / MARKER
    info = _info(path)
    if not 0 < info.st_size <= 64:
        raise OSError("No unfinished recording")
    # Some network filesystems need a writable handle for an exclusive
    # flock. A local read-only volume can still support the same lock.
    try:
        handle = path.open("r+b")
    except OSError:
        handle = path.open("rb")
    with handle as stream:
        try:
            _lock(stream)
        except PermissionError as error:
            # Windows reports lock contention as EACCES. Distinguish it
            # from access denied while inspecting or opening the marker.
            raise BlockingIOError("Recording in use") from error
        current = os.fstat(stream.fileno())
        if not os.path.samestat(info, current) or not os.path.samestat(current, _info(path)):
            raise OSError("Recording changed")
        name, _, inode = stream.read(65).partition(b"\n")
        if not inode.isdigit():
            raise OSError("Invalid recording identity")
        if folder.parent.name == "live":
            if name != LIVE_AUDIO.encode("ascii"):
                raise OSError("Invalid live recording")
        elif folder.parent.name != "voice_clone" or not re.fullmatch(rb"sample_[0-9]+\.wav", name):
            raise OSError("Invalid reference recording")
        yield folder / name.decode("ascii"), current, int(inode)


def _pcm(stream: IO[bytes]) -> tuple[int, int]:
    """Accept only the recorder's canonical mono PCM16 WAV layout.

    Either length field may be stale or torn. Count whole samples actually
    present after the fixed header, even if Stop never patched the lengths.
    """
    header = stream.read(44)
    if (len(header) != 44 or header[:4] != b"RIFF" or header[8:16] != b"WAVEfmt "
            or header[36:40] != b"data"):
        raise OSError("Incomplete WAV header")
    size, fmt, channels, rate, speed, align, bits = struct.unpack_from("<IHHIIHH", header, 16)
    if ((size, fmt, channels, speed, align, bits) != (16, 1, 1, 2 * rate, 2, 16)
            or not 1 <= rate <= 768000):
        raise OSError("Unexpected recording format")
    frames = (os.fstat(stream.fileno()).st_size - 44) // 2
    if frames <= 0:
        raise OSError("Empty recording")
    if frames * 2 > MAX_PCM_BYTES:
        raise OSError("Recording exceeds the WAV size limit")
    return rate, frames


def _identity(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _wav_blocks(stream: IO[bytes], frames: int) -> Iterator[bytes]:
    """Patch the two sizes in the copy, streaming even a multi-hour take."""
    remaining = frames * 2
    stream.seek(0)
    header = bytearray(stream.read(44))
    if len(header) != 44:
        raise OSError("Recording changed")
    struct.pack_into("<I", header, 4, remaining + 36)
    struct.pack_into("<I", header, 40, remaining)
    yield bytes(header)
    while remaining:
        block = stream.read(min(1 << 20, remaining))
        if not block:
            raise OSError("Recording changed")
        remaining -= len(block)
        yield block


@dataclass(frozen=True)
class Recording:
    folder: Path
    started: float
    seconds: float | None
    has_text: bool
    _marker_id: tuple[int, int, int, int]
    _audio_id: tuple[int, int, int, int] | None

    def local_stamp(self, pattern: str) -> str:
        """A filesystem timestamp can be outside the platform's local time range."""
        try:
            return time.strftime(pattern, time.localtime(self.started))
        except (OSError, OverflowError, ValueError):
            return ""

    @contextmanager
    def _claimed_audio(self) -> Iterator[Path]:
        with _claim(self.folder) as (audio, marker, _):
            if _identity(marker) != self._marker_id:
                raise OSError("Recording changed")
            yield audio

    def checked_folder(self) -> Path:
        with self._claimed_audio():
            return self.folder

    def save_copy(self, destination: Path) -> Path:
        """Save a new playable WAV, never editing or reusing a session file."""
        from .convert import _publish_staged_output, _stage_output_chunks

        with self._claimed_audio() as audio:
            if self.seconds is None or _identity(_info(audio)) != self._audio_id:
                raise OSError("Recording changed")
            if has_marker(destination):
                raise OSError("Choose a folder outside a recording session")
            stamp = self.local_stamp("-%Y%m%d-%H%M%S")
            target = str(destination / f"recording{stamp}.wav")
            with audio.open("rb") as stream:
                def blocks() -> Iterator[bytes]:
                    if _identity(os.fstat(stream.fileno())) != self._audio_id:
                        raise OSError("Recording changed")
                    _, frames = _pcm(stream)
                    yield from _wav_blocks(stream, frames)
                    if _identity(os.fstat(stream.fileno())) != self._audio_id:
                        raise OSError("Recording changed")

                staged = _stage_output_chunks(target, blocks())
                published = Path(_publish_staged_output(staged, target, require_atomic=True))
                sync_directory(published.parent)
                return published


def _report_failure(error: OSError, on_error: _ReportError | None) -> None:
    # Missing files are normal. Rejected formats and non-regular entries
    # have no system error number.
    if (on_error and not isinstance(error, FileNotFoundError)
            and (error.errno is not None or isinstance(error, PermissionError))):
        on_error(error)


def _has_journal(folder: Path, on_error: _ReportError | None) -> bool:
    # Save may have moved subsequent appends to a separate journal.
    for journal in (folder / JOURNAL, *folder.glob("live-journal-*.txt")):
        try:
            if _info(journal).st_size > 0:
                return True
        except OSError as error:
            _report_failure(error, on_error)
    return False


def _inspect(folder: Path, on_error: _ReportError | None = None) -> Recording | None:
    with _claim(folder) as (audio, marker, inode):
        has_text = audio.name == LIVE_AUDIO and _has_journal(folder, on_error)
        seconds = None
        audio_id = None
        try:
            info = _info(audio)
            if inode and info.st_ino != inode:
                raise OSError("Recording replaced")
        except OSError as error:
            _report_failure(error, on_error)
            if not has_text:
                return None
        else:
            if info.st_size <= 44 and not has_text:
                return None
            try:
                with audio.open("rb") as stream:
                    audio_id = _identity(os.fstat(stream.fileno()))
                    if audio_id != _identity(info):
                        raise OSError("Recording changed")
                    rate, frames = _pcm(stream)
                seconds = frames / rate
            except OSError as error:
                _report_failure(error, on_error)  # Still offer the folder.
        return Recording(folder, marker.st_mtime, seconds, has_text, _identity(marker), audio_id)


def find_recordings(cache: Path | None = None, *,
                    on_error: _ReportError | None = None) -> list[Recording]:
    if cache is None:
        from .config import user_cache_dir

        cache = user_cache_dir()
    found = []
    for root in (cache / "live", cache / "voice_clone"):
        try:
            _info(root, directory=True)
            for folder in root.iterdir():
                try:
                    item = _inspect(folder, on_error)
                except (FileNotFoundError, BlockingIOError):
                    continue  # Unmarked or still in use.
                except OSError as error:
                    _report_failure(error, on_error)
                    continue
                if item is not None:
                    found.append(item)
        except FileNotFoundError:
            continue  # First use.
        except OSError as error:
            if on_error:
                on_error(error)
    return sorted(found, key=lambda item: item.started, reverse=True)
