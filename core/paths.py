"""Resolve where bundled resources and the per-user cache live.

Three runtime contexts:

  * onefile pyinstaller exe  ->  sys._MEIPASS (a temp extract dir)
  * onedir  pyinstaller exe  ->  dirname(sys.executable)
  * python source            ->  repo root (parent of this file's parent)

Use ``resource_base()`` for anything that was bundled into the exe at
build time. Anything that has to *persist* between runs (user config,
history db, downloaded model cache) belongs under platformdirs, not
here.
"""
from __future__ import annotations

import errno
import functools
import hashlib
import logging
import os
import stat
import sys
import time
import unicodedata
from contextlib import ExitStack
from contextvars import ContextVar
from ntpath import normcase as _windows_normcase
from pathlib import Path
from typing import Any, Callable, Iterable

APP_NAME = "WhisperTranscriberSuite"
APP_AUTHOR = False  # platformdirs: omit author segment on Windows

# Override all per-user folders for an isolated profile, including at TLS startup.
PROFILE_ENV = "WTS_PROFILE_DIR"


def _darwin_mount_flags(path: Path) -> int:
    """Darwin statvfs omits MNT_LOCAL. Read statfs(2)'s native flags."""
    import ctypes
    import platform

    libc = ctypes.CDLL(None, use_errno=True)
    # macOS sys/mount.h, __DARWIN_STRUCT_STATFS64. Intel uses the
    # inode64 symbol, ARM64 has only the 64-bit ABI.
    machine = platform.machine()
    if machine not in ("arm64", "x86_64"):
        raise OSError("Unsupported Darwin ABI")
    statfs = getattr(libc, "statfs$INODE64" if machine == "x86_64" else "statfs")
    statfs.argtypes = (ctypes.c_char_p, ctypes.c_void_p)
    buf = ctypes.create_string_buffer(4096)
    if statfs(os.fsencode(path), buf) != 0:
        raise OSError(ctypes.get_errno(), "statfs failed", str(path))
    # Two uint32s, five uint64s, fsid_t (8 bytes), uid_t and f_type.
    return ctypes.c_uint32.from_buffer(buf, 64).value


def darwin_local_volume(path: Path) -> bool:
    try:
        return bool(_darwin_mount_flags(path) & 0x1000)  # MNT_LOCAL
    except (AttributeError, OSError):
        return False


def save_suggestion(stem: str, ending: str) -> str:
    """Leave room for numbering or a clip extension, even after macOS decomposition."""
    def size(text: str) -> int:
        return len(unicodedata.normalize("NFD", text).encode("utf8", "surrogatepass"))

    remaining = 240 - size(ending)
    for i, char in enumerate(stem):
        remaining -= size(char)
        if remaining < 0:
            # Keep combining marks and joined emoji together.
            while i and (unicodedata.category(stem[i]).startswith("M")
                         or "\u200d" in stem[i - 1:i + 1] or "🏻" <= stem[i] <= "🏿"):
                i -= 1
            return (stem[:i] or "_") + ending
    return stem + ending


def profile_root() -> Path | None:
    raw = os.environ.get(PROFILE_ENV, "").strip()
    return Path(raw) if raw else None


def user_cache_dir() -> Path:
    root = profile_root()
    if root is not None:
        return root / "cache"
    import platformdirs

    return Path(platformdirs.user_cache_dir(APP_NAME, APP_AUTHOR))


def _published_audio_render(path: str) -> bool:
    """Only the app's atomically published cache entries get LRU touches."""
    entry = Path(path)
    key, _, suffix = entry.name.partition("_")
    if len(key) != 32 or any(ch not in "0123456789abcdef" for ch in key):
        return False
    if suffix == "denoised.wav":
        from .denoise import cache_dir
    elif suffix == "vocals.wav":
        from .separator import cache_dir
    else:
        return False
    return entry.parent == cache_dir()


_audio_readers: ContextVar[ExitStack | None] = ContextVar("audio_readers", default=None)


def track_audio_readers(stack: ExitStack) -> None:
    """Keep processed audio available across lazy decoding and later re-reads."""
    stack.callback(_audio_readers.reset, _audio_readers.set(stack))


def _lock_audio(fd: int, *, exclusive: bool) -> None:
    if os.name == "nt":
        return  # The open handle already denies deletion.
    import fcntl

    try:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except OSError as exc:
        # On mounts without flock (NFS reports ENOLCK), keep the existing age and identity
        # checks. Contention and unexpected errors must still stop us.
        if exc.errno not in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOLCK):
            raise


def retain_audio(path: str | Path) -> None:
    """Pin a shared render or repair for this job, including across pauses."""
    stack = _audio_readers.get()
    if stack is None:
        return
    # A Windows read handle denies deletion. On Unix the reaper cooperates
    # with a shared advisory lock. Both are released even on worker exit.
    stream = stack.enter_context(open(path, "rb"))
    _lock_audio(stream.fileno(), exclusive=False)
    if os.name != "nt":
        if not os.path.samestat(os.fstat(stream.fileno()), os.stat(path)):
            raise AudioInputChanged(unverified=False)


def remove_idle_audio(path: Path) -> bool:
    """Skip a busy or unverifiable entry. Age alone cannot prove it is idle."""
    try:
        if os.name == "nt":
            path.unlink()
        else:
            if path.is_symlink() or not path.is_file():
                return False
            with path.open("rb") as stream:
                _lock_audio(stream.fileno(), exclusive=True)
                if not os.path.samestat(os.fstat(stream.fileno()), path.stat()):
                    return False
                path.unlink()
        return True
    except OSError:
        return False


SOURCE_CHANGED = "the source file changed"
SOURCE_GROWING = "the source file changed: it is not complete yet"


class AudioInputChanged(OSError):
    """The decoder cannot safely reopen its original input."""

    def __init__(self, *, unverified: bool, growing: bool = False) -> None:
        self.unverified = unverified
        super().__init__("the source file could not be verified" if unverified
                         else SOURCE_GROWING if growing else SOURCE_CHANGED)


InputStamp = tuple[int, int, int, int, int]
# Elsewhere than on Windows (creation time), new rights, tags and hard links move ctime too.
_CTIME_MOVES_WITH_ATTRIBUTES = os.name != "nt"
_DRIVE_WAIT_S = 0.5
_DRIVE_TRIES = 8


def change_time(path: Path, entry: os.stat_result) -> int:
    """On Windows st_ctime can be the creation time even after an in-place edit."""
    if sys.platform != "win32":
        return entry.st_ctime_ns
    import ctypes
    from ctypes import wintypes
    import msvcrt

    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    # FileBasicInfo: four 64-bit times followed by attributes and padding.
    info = (ctypes.c_int64 * 5)()
    with path.open("rb") as stream:
        if not os.path.samestat(entry, os.fstat(stream.fileno())):
            return 0
        if not query(msvcrt.get_osfhandle(stream.fileno()), 0, info, ctypes.sizeof(info)):
            return 0
    return info[3]


def input_stamp(info: os.stat_result) -> InputStamp:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def input_sample(path: str) -> str:
    """The content behind a stamp, for :func:`same_input`; empty when it cannot be read."""
    from .media_audio import content_sample

    return content_sample(path)


def same_input(before: InputStamp, now: InputStamp, sample: str, read_sample: Callable[[], str]) -> bool:
    """Whether two stamps are of one content. When only times moved, the samples decide: a copier
    sets the time at the end, a mark of the web or a sync program moves it, and so does an edit."""
    return before == now or (before[:3] == now[:3] and (_CTIME_MOVES_WITH_ATTRIBUTES or before[4] == now[4])
                             and bool(sample) and read_sample() == sample)


def input_head(path: str, size: int) -> str:
    """The beginning of a file of ``size`` bytes, for :func:`input_growing`; empty when it cannot be read."""
    try:
        with open(path, "rb") as stream:
            return hashlib.sha256(stream.read(min(size, 64 * 1024))).hexdigest()
    except OSError:
        return ""


def input_growing(before: InputStamp, now: InputStamp, head: str, path: str) -> bool:
    """Whether the file is still being written: it got longer and ``head``, its beginning at the
    time of ``before``, is still there. Else longer content was put in its place."""
    return (before[:2] == now[:2] and now[2] > before[2]
            and bool(head) and input_head(path, before[2]) == head)


def stat_when_ready(path: str) -> os.stat_result:
    """``os.stat`` that waits up to 4 s for a network drive that is away for a moment.

    Not for Tk's thread. A cancelled job does not wait."""
    from .media_audio import job_cancelled

    for _try in range(_DRIVE_TRIES):
        try:
            return os.stat(path)
        except OSError:
            if job_cancelled.get()():
                raise
            time.sleep(_DRIVE_WAIT_S)
    return os.stat(path)


def audio_input_guard(path: str, *, require_stamp: bool = False, repair: bool = False) -> Callable[[], None]:
    """Check that a later read still refers to the same decoder input. Nobody but the app writes
    a ``repair``: there a new write time always counts as a change."""
    # Before the stamp: a change between the two reads then stops the job instead of passing.
    sample = input_sample(path)
    try:
        original = input_stamp(os.stat(path))
    except OSError:
        original = None
    head = input_head(path, original[2]) if original else ""

    def check() -> None:
        nonlocal original
        # Preserve the OS error when a previously readable path disappears.
        if require_stamp or original is not None:
            current = input_stamp(stat_when_ready(path))
        else:
            try:
                current = input_stamp(os.stat(path))
            except OSError:
                return
        if (original and (not repair or original[3] == current[3])
                and same_input(original, current, sample, lambda: input_sample(path))):
            original = current
            return
        # A second reader refreshes mtime. New renders replace the whole file.
        if (original and original[1] and current[:3] == original[:3]
                and _published_audio_render(path)):
            return
        raise AudioInputChanged(unverified=original is None,
                                growing=original is not None and input_growing(original, current, head, path))

    return check


def truncated_wave(path: Path) -> bool:
    """Reject a WAV shorter than its declared RIFF size without decoding it."""
    with path.open("rb") as stream:
        header = stream.read(12)
        if header[:4] != b"RIFF" or header[8:] != b"WAVE":
            return False
        size = int.from_bytes(header[4:8], "little")
        # Streaming writers can leave the length unspecified.
        return size != 0xFFFFFFFF and size + 8 > os.fstat(stream.fileno()).st_size


def audio_cache_key(source: str, option: str) -> str:
    """Identify a source generation without reading a multi-GB recording.

    A composed and decomposed spelling may name different files. Only
    normalize alongside a file ID. Without trustworthy metadata, render
    into a fresh, normally evictable slot instead of trusting a hit.
    """
    try:
        st = os.stat(source)
    except OSError:
        return ""
    if not st.st_ino or st.st_mtime_ns is None:
        return ""  # The renderer supplies a unique, non-reusable name.
    path = unicodedata.normalize("NFC", os.path.abspath(source))
    identity = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns)
    token = (path, identity, st.st_size, option)
    return hashlib.blake2b(ascii(token).encode("ascii"), digest_size=16).hexdigest()


def resource_base() -> str:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return str(meipass)
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return str(Path(__file__).resolve().parent.parent)


def path_key(path: str) -> str:
    """One dict/set key per file name, whatever case the caller spelled it in.

    ``os.path.normcase`` folds case only on Windows, but macOS volumes (APFS, the
    default) ignore case too, so ``T.JSON`` and ``t.json`` are one file there. Linux stays
    case-sensitive. ``lower()``, not ``casefold()``: full case folding is wider than the
    volumes' own (it turns the German sharp s into "ss"), which merged two different files.
    Prefer :func:`same_file` when both paths exist.
    """
    resolved = os.path.realpath(path)
    if sys.platform == "win32":
        # Windows' own mapping can keep letters distinct that lower() merges.
        return _windows_normcase(resolved)
    return resolved.lower() if sys.platform == "darwin" else os.path.normcase(resolved)


def names_alias_unicode_forms() -> bool:
    """True where one file may reach the app under two spellings, composed (NFC) or decomposed (NFD).

    macOS gives the app NFD from the file system and NFC from typed or pasted text, and its volumes
    treat both as one file. Windows and Linux file systems store them as two different files, so
    nothing may be merged there.
    """
    return sys.platform == "darwin"


def is_other_form(a: str, b: str) -> bool:
    """True when two path keys differ only in Unicode normal form (macOS), never anywhere else."""
    return (names_alias_unicode_forms() and a != b
            and unicodedata.normalize("NFC", a) == unicodedata.normalize("NFC", b))


def unique_other_form_key(key: str, stored: Iterable[str]) -> str | None:
    """The one stored key that is *key* spelled in another Unicode normal form, else None.

    For a lookup that already missed on the exact key: stored keys are never rewritten (a global
    NFC would strand them and could join two names that a normalisation-sensitive volume keeps
    apart), so the other form is tried on the miss only, and an answer needs exactly one candidate.
    Two stored names that normalise equal give None.
    """
    found = {name for name in stored if is_other_form(key, name)}
    return next(iter(found)) if len(found) == 1 else None


def same_existing_file(a: str, b: str) -> bool:
    """Compare existing files, propagating errors to the caller.

    Some volumes report zero for every file ID. There only trust identical
    resolved names, without guessing at case or Unicode aliases.
    """
    first, second = os.stat(a), os.stat(b)
    if not first.st_ino or not second.st_ino:
        return os.path.realpath(a, strict=True) == os.path.realpath(b, strict=True)
    return os.path.samestat(first, second)


def same_file(a: str, b: str, *, protect_existing: bool = False) -> bool:
    """True when *a* and *b* name the same file (``b`` may not exist yet).

    For overwrite guards, keep treating uncertain hard links as possible
    aliases. The key comparison covers a name not on disk.
    """
    try:
        if protect_existing:
            return os.path.samefile(a, b)
        return same_existing_file(a, b)
    except OSError:
        pass
    return path_key(a) == path_key(b)


def keeps_file_identity(path: str) -> bool:
    """True only where a file surely keeps its ID across a rename.

    FAT32 and exFAT derive the ID from the directory entry, so a rename changes it, and round the
    write time when the writer closes. Shares and unknown mounts can do the same and may name any
    file system, so only local NTFS/ReFS and the POSIX system and home volumes are trusted.
    """
    folder = os.path.dirname(os.path.abspath(path))
    if os.name != "nt":
        try:
            volume = os.stat(folder).st_dev
            return any(os.stat(known).st_dev == volume for known in ("/", os.path.expanduser("~")))
        except OSError:
            return False
    import ctypes

    kernel = ctypes.windll.kernel32
    root, name = ctypes.create_unicode_buffer(32768), ctypes.create_unicode_buffer(64)
    drive_fixed, drive_removable = 3, 2
    return bool(
        kernel.GetVolumePathNameW(ctypes.c_wchar_p(folder), root, len(root))
        and kernel.GetDriveTypeW(root) in (drive_fixed, drive_removable)
        and kernel.GetVolumeInformationW(root, None, 0, None, None, None, name, len(name))
        and name.value.upper() in ("NTFS", "REFS")
    )


# FAT stores write times in steps of two seconds.
_COARSE_TIME_NS = 2_000_000_000


def saved_device(device: Any) -> Any:
    """The volume number in the form that is saved and compared across program runs.

    Python 3.12 widened ``st_dev`` on Windows; its low half is the number Python 3.11
    reports. Without this, what one build saved looks like another file to the next.
    """
    if os.name == "nt" and isinstance(device, int) and not isinstance(device, bool):
        return device & 0xFFFFFFFF
    return device


def saved_stamp(stamp: Any) -> Any:
    """A saved ``[st_dev, ...]`` list with its volume number in today's form; anything else as it is."""
    return [saved_device(stamp[0]), *stamp[1:]] if isinstance(stamp, list) and stamp else stamp


def settled_stat(path: str, before: os.stat_result) -> os.stat_result | None:
    """Stat *path* after a rename or a close; None if it is not the file seen as *before*.

    The answer, not *before*, describes the file from now on: see :func:`keeps_file_identity`.
    Without a lasting ID the size and the write time decide; compare content too where it is known.
    """
    now = os.lstat(path)
    if not stat.S_ISREG(now.st_mode) or now.st_size != before.st_size:
        return None
    if os.path.samestat(before, now) and now.st_mtime_ns == before.st_mtime_ns:
        return now
    if abs(now.st_mtime_ns - before.st_mtime_ns) > _COARSE_TIME_NS or keeps_file_identity(path):
        return None
    return now


def _name_units(name: str) -> int:
    """The length Windows (UTF-16 units) or another system (UTF-8 bytes) counts."""
    return len(name.encode("utf-16-le", "surrogatepass")) // 2 if os.name == "nt" else len(os.fsencode(name))


def _long_paths_enabled() -> bool:
    """Whether this process may use paths over 259 characters. Windows ships with that switched off."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        enabled = ctypes.WinDLL("ntdll").RtlAreLongPathsEnabled
        enabled.restype = ctypes.c_ubyte  # a one-byte BOOLEAN, the rest of the register is garbage
        return bool(enabled())
    except (OSError, AttributeError):
        return False


def name_excess(path: str) -> int:
    """How much the file name of *path* must lose to be usable in its folder."""
    name = os.path.basename(path)
    units = _name_units(name)
    excess = max(0, units - 255)
    if not path.startswith("\\\\?\\") and not _long_paths_enabled():
        over = _name_units(os.path.abspath(path)) - 259
        # A folder that is itself too deep is not helped by a crippled name.
        if excess < over <= units // 2:
            excess = over
    return excess


def shorten_stem(path: str, excess: int) -> str:
    """Cut *excess* units (see :func:`name_excess`) from the end of the stem, never inside a character."""
    if excess <= 0:
        return path
    folder, name = os.path.split(path)
    stem, ext = os.path.splitext(name)
    fits = _name_units(name) - excess
    while len(stem) > 1 and _name_units(stem + ext) > fits:
        stem = stem[:-1]
    # Windows drops a trailing space or dot; a lone joiner or accent start would look broken.
    while len(stem) > 1 and (stem[-1] in " .\u200c\u200d" or unicodedata.combining(name[len(stem)])):
        stem = stem[:-1]
    return os.path.join(folder, stem + ext)


def output_claim_path(path: str) -> str:
    """The writer keeps this reservation until the complete set is published."""
    import hashlib

    name = os.path.normcase(os.path.basename(path))
    key = hashlib.blake2b(os.fsencode(name), digest_size=16).hexdigest()
    return windows_io_path(os.path.join(os.path.dirname(path), f".wts-{key}.claim"))


def typed_folder(raw: str) -> str:
    """The absolute folder a person typed; ``FileNotFoundError`` when it is not one.

    A relative name (``Videos``, or on Windows ``\\Videos`` and ``D:Videos``) would depend on the
    folder the app was started from, so it is refused. ``~`` and environment variables
    (``%USERPROFILE%\\Videos``) are expanded; a path that is already absolute is kept as typed.
    """
    text = raw.strip().strip('"').strip()
    for path in (text, os.path.expandvars(os.path.expanduser(text))):
        # Python 3.12 on Windows calls a path absolute that starts with a backslash but has no drive.
        if os.path.isabs(path) and (os.name != "nt" or os.path.splitdrive(path)[0]):
            return path
    raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), text)


def windows_io_path(path: str) -> str:
    """Use an extended path for long Windows file operations only.

    The directory limit can be lower than MAX_PATH. Count UTF-16 units,
    including both halves of supplementary characters. Resolve relative
    segments before entering the extended namespace.
    """
    if os.name != "nt" or path.startswith(("\\\\?\\", "\\\\.\\")):
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith(("\\\\?\\", "\\\\.\\")):
        return absolute
    if len(absolute.encode("utf-16-le", "surrogatepass")) < 248 * 2:
        return path
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def too_long_for_windows(path: str) -> bool:
    """Whether ``path`` exists but opens only in its extended form: 260 characters or more on a
    Windows with long paths off."""
    extended = windows_io_path(path)
    return extended != path and not os.path.exists(path) and os.path.exists(extended)


_NO_HARD_LINKS = frozenset({errno.EPERM, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP})


def _rename_onto_reserved_name(part: Path, final: Path) -> None:
    """Take the free name with an empty file, which is exclusive everywhere, and rename over it.

    Two copies of this app never replace each other's file. Another program that does not
    create exclusively can still lose a file it puts there within the moment before the rename.
    """
    os.close(os.open(final, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))
    try:
        if os.lstat(final).st_size:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(final))
        os.rename(part, final)
    except BaseException:
        try:
            now = os.lstat(final)
            if os.path.lexists(part) and stat.S_ISREG(now.st_mode) and not now.st_size:
                os.unlink(final)
        except OSError:
            logging.getLogger(__name__).warning("Could not remove an empty output: %s", final)
        raise


def publish_new_file(part: Path, final: Path) -> None:
    """Publish a complete file without exposing a partial or replacing another file."""
    if os.name == "nt":
        os.rename(part, final)  # Refuses existing targets on Windows.
        return
    # Prefer a single exclusive rename even on drives without hard links.
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(part), os.fsencode(final)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        result = None
    if result == 0:
        return
    if result is not None:
        error = ctypes.get_errno()
        if error not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
            raise OSError(error, os.strerror(error), final)
    try:
        os.link(part, final)
    except OSError as failure:
        if failure.errno not in _NO_HARD_LINKS:
            raise
        # exFAT disks and network drives on a Mac have neither.
        _rename_onto_reserved_name(part, final)
        return
    try:
        part.unlink()
    except OSError:
        logging.getLogger(__name__).warning("Could not remove temporary link: %s", part)


def bin_dir() -> str:
    return os.path.join(resource_base(), "bin")


def bundled_binary(name: str) -> str:
    """Absolute path to a bundled binary; falls back to PATH lookup name."""
    exe = f"{name}.exe" if os.name == "nt" else name
    candidate = os.path.join(bin_dir(), exe)
    if not os.path.isfile(candidate):
        return name
    if os.name != "nt":
        _ensure_executable(candidate)
    return candidate


def prepend_worker_tools() -> None:
    # stable-ts and Whisper launch bare tools. Resolve every bundled
    # executable first so POSIX bundles also recover lost execute bits.
    tools = [bundled_binary(name) for name in ("ffmpeg", "ffprobe", "yt-dlp", "deno")]
    folder = next((os.path.dirname(tool) for tool in tools if os.path.isabs(tool)), "")
    if folder:
        path = os.environ.get("PATH", "")
        os.environ["PATH"] = folder + (os.pathsep + path if path else "")


def clear_bundled_quarantine() -> None:
    """macOS app: drop ``com.apple.quarantine`` from the bundled bin/ tools.

    A .dmg downloaded with a browser tags every file in the app with the
    quarantine flag, the bundled yt-dlp/ffmpeg/deno included. Gatekeeper
    then holds a still-quarantined tool ("can't be opened because Apple
    cannot check it") and kills it -- e.g. when the bundled yt-dlp is run
    from Terminal; verified on macOS 10.15 (held 5 min, then SIGKILL). The
    user already chose to open this app, so its own helpers need no second
    check. Called once at startup; never raises. A read-only (translocated)
    bundle simply keeps the flag. Folder-style tools (yt-dlp's onedir build:
    an executable plus its libraries) are cleared recursively, since every
    file in them carries its own flag.
    """
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return
    base = bin_dir()
    try:
        names = os.listdir(base)
    except OSError:
        return
    for name in names:
        # Contents/MacOS/bin entries are symlinks into Contents/Frameworks/bin;
        # removexattr follows them, so the real files are cleared.
        path = os.path.join(base, name)
        _remove_quarantine_xattr(path)
        if os.path.isdir(path):
            # os.walk does not descend into symlinked dirs, so no loops.
            for root, dirs, files in os.walk(os.path.realpath(path)):
                for entry in dirs + files:
                    _remove_quarantine_xattr(os.path.join(root, entry))


@functools.lru_cache(maxsize=1)
def _libc():  # loaded once: the onedir yt-dlp alone has ~270 entries
    import ctypes

    return ctypes.CDLL(None, use_errno=True)


def _remove_quarantine_xattr(path: str) -> None:
    try:
        # removexattr(path, name, options); options 0 follows symlinks.
        _libc().removexattr(os.fsencode(path), b"com.apple.quarantine", 0)
    except Exception:  # noqa: BLE001
        pass


def _ensure_executable(path: str) -> None:
    """Best-effort ``chmod +x`` for a bundled POSIX binary.

    PyInstaller's ``datas`` copy (used to bundle ``bin/`` into the macOS
    .app via ``whisper_project_mac.spec``) does not reliably preserve the
    source files' executable bit through COLLECT/BUNDLE on every PyInstaller
    version. A bundled ffmpeg/ffprobe/ffplay/yt-dlp that lost +x would make
    every ``subprocess`` call against it fail with "Permission denied" —
    so re-assert +x here, once per resolved path. Never raises: a read-only
    bundle (the common case once installed) simply keeps whatever bit it
    already has, and chmod failing there is harmless.
    """
    try:
        st = os.stat(path)
        if not (st.st_mode & 0o111):
            os.chmod(path, st.st_mode | 0o111)
    except OSError:
        pass


def render_filename_template(
    template: str,
    *,
    base: str,
    ext: str,
    lang: str = "",
    speaker_count: int = 0,
    date: str | None = None,
) -> str:
    """Expand the ``output_filename_template`` config string.

    Tokens supported: ``{base}``, ``{ext}``, ``{lang}``, ``{date}``,
    ``{speaker_count}``. Missing tokens silently render as empty. Any
    other ``{name}`` token is preserved verbatim so a typo doesn't
    yield a confusing FileNotFound at write time.

    Safety:
      * Positional ``{0}`` (or any IndexError-raising shape) falls
        back to the legacy ``"{base}.{ext}"`` layout.
      * Malformed templates (unbalanced braces, attribute access)
        fall back to the legacy layout — a corrupt config never
        blocks a write.
      * Path-traversal is rejected after render: the resolved
        absolute path must stay under the directory of ``base``.
        ``../etc/passwd.srt`` and similar escapes fall back to the
        legacy layout.

    ``base`` is the input-file stem *with* its directory prefix. That
    keeps writes next to the source media by default; the user can
    still pull files into a sibling folder by prefixing with e.g.
    ``"transcripts/{base}.{ext}"`` — split paths are honoured by the
    later ``os.makedirs(dirname, exist_ok=True)``. Only the first
    ``{base}`` carries that folder: ``"{base}/{base}.{ext}"`` gives every
    recording a folder of its own.
    """
    import datetime as _dt

    fields: dict[str, str] = {
        "base": base,
        "ext": ext,
        "lang": (lang or "").strip(),
        "speaker_count": str(int(speaker_count)) if speaker_count else "",
        "date": date if date is not None else _dt.date.today().isoformat(),
    }

    class _Fmt(dict):
        def __missing__(self, key: str) -> str:
            # Preserve unknown tokens verbatim so the user can see the
            # typo rather than getting a silent ENOENT.
            return "{" + key + "}"

    legacy = f"{base}.{ext}"
    try:
        # A relative prefix belongs under the source folder. Leading
        # {base} and absolute layouts already supply their own directory.
        separators = os.sep + (os.altsep or "")
        relative_prefix = ("{base}" in template and not template.startswith("{base}")
                           and not template.startswith(tuple(separators)) and not os.path.splitdrive(template)[0])
        lead = ""
        if template.startswith("{base}"):
            # The first {base} brings the source folder; a later one is only the name.
            lead, template = base, template[len("{base}"):]
        if relative_prefix or lead:
            fields["base"] = os.path.basename(base)
        rendered = lead + template.format_map(_Fmt(fields))
        if relative_prefix:
            # An empty leading language or speaker count leaves a separator.
            rel = rendered.lstrip(separators)
            if os.altsep:
                rel = rel.replace(os.altsep, os.sep)
            rendered = os.path.join(os.path.dirname(base), rel)
    except (IndexError, KeyError, ValueError, TypeError, AttributeError):
        # Malformed template (unbalanced braces, positional `{0}`,
        # attribute access in a token, etc.). Fall back to the safe
        # legacy layout so a corrupt config never blocks a write.
        return legacy

    leaf = os.path.basename(template).replace("{{", "")
    if "{ext}" not in leaf and not rendered.lower().endswith("." + ext.lower()):
        rendered = rendered + "." + ext

    # Path-traversal guard. ``base`` always has a directory prefix
    # (the source media's folder); a rendered path that resolves
    # outside that root means the template tried to escape via
    # ``../`` segments. Reject and fall back rather than write into
    # an unintended location.
    try:
        base_dir = os.path.dirname(os.path.abspath(base)) or os.path.abspath(".")
        rendered_abs = os.path.abspath(rendered)
        # On Windows os.path.commonpath rejects mixed-drive args; in
        # that case the template is clearly escaping (different drive
        # letter than base) — fall back.
        try:
            common = os.path.commonpath([base_dir, rendered_abs])
        except ValueError:
            return legacy
        if os.path.normcase(common) != os.path.normcase(base_dir):
            return legacy
        if relative_prefix:
            # A configured subfolder may itself be a link outside the source.
            root = os.path.realpath(base_dir)
            resolved = os.path.realpath(rendered)
            if os.path.normcase(os.path.commonpath([root, resolved])) != os.path.normcase(root):
                return legacy
    except (OSError, ValueError):
        return legacy

    return rendered
