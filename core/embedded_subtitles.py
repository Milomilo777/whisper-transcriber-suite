"""Read local text tracks without starting a transcription."""
from __future__ import annotations

import json
import locale
import os
import stat
import subprocess
import sys
import tempfile
import time
from collections import Counter
from itertools import islice
from pathlib import Path
from threading import Event
from typing import Any, NamedTuple

from . import convert
from .language_prior import normalize_whisper_language
from .media_audio import repair_identity
from .paths import bundled_binary, darwin_local_volume, keeps_file_identity

FORMATS = {".mp4": "mov", ".mov": "mov", ".m4v": "mov", ".mkv": "matroska", ".webm": "matroska",
           ".m2ts": "mpegts", ".mts": "mpegts", ".ts": "mpegts", ".vob": "mpeg"}


class Track(NamedTuple):
    index: int
    language: str
    codec: str


def tracks(streams: list[dict[str, Any]]) -> list[Track]:
    return [Track(s["index"], s.get("tags", {}).get("language", "")[:32], s["codec_name"])
            for s in streams if s.get("codec_type") == "subtitle"
            and s.get("codec_name") in {"subrip", "ass", "ssa", "mov_text", "webvtt"}
            and not any(s.get("disposition", {}).get(k) for k in ("forced", "attached_pic"))]


def run(tool: str, args: list[str], timeout: float, stop: Event) -> bytes:
    deadline = time.monotonic() + timeout
    if stop.is_set():
        raise InterruptedError
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen([bundled_binary(tool), "-v", "error", *args], stdin=subprocess.DEVNULL,
                              stdout=output, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
            try:
                while proc.poll() is None:
                    if stop.wait(0.03):
                        raise InterruptedError
                    if time.monotonic() >= deadline:
                        raise TimeoutError
            finally:
                if proc.poll() is None:
                    proc.kill()
        if proc.returncode or output.tell() > 4_000_000:
            raise ValueError("Media command failed")
        output.seek(0)
        return output.read()


def source(path: Path) -> list[str]:
    return ["-protocol_whitelist", "file", "-f", FORMATS[path.suffix.lower()], "-i", str(path.absolute())]


def probe(path: Path, stop: Event, timeout: float = 1) -> dict[str, Any]:
    return json.loads(run("ffprobe", ["-show_entries", "format=duration:stream=index,codec_type,codec_name:"
                                     "stream_tags=language:stream_disposition=forced,attached_pic,default",
                                     "-of", "json", *source(path)], timeout, stop))


def timed_rows(path: Path) -> list[dict]:
    with convert.track_skipped_entries() as skipped:
        rows = convert.parse_to_segments(str(path), keep_lines=True)
    timing_lines = sum(convert._timing(line) is not None
                       for line in path.read_text(encoding="utf-8-sig").splitlines())
    if (skipped.count or not rows or timing_lines != len(rows)
            or any(not r["text"].strip() or not 0 <= r["start"] < r["end"] for r in rows)):
        raise ValueError
    return rows


def read_track(path: Path, index: int, stop: Event) -> list[dict]:
    with tempfile.TemporaryDirectory() as folder:
        stage = Path(folder) / "track.srt"
        run("ffmpeg", ["-nostdin", "-xerror", *source(path), "-map", f"0:{index}",
                       "-c:s", "srt", "-f", "srt", str(stage)], 120, stop)
        if not 0 < stage.stat().st_size <= 32_000_000:
            raise ValueError
        return timed_rows(stage)


def save(path: Path, identity: tuple[int, int, int], track: Track, stop: Event) -> str:
    if repair_identity(path) != identity or track not in tracks(probe(path, stop)["streams"]):
        raise ValueError
    rows = read_track(path, track.index, stop)
    if repair_identity(path) != identity or stop.is_set():
        raise InterruptedError
    return convert.convert_file(str(path), "srt", segments=rows)


_TAGS = {v.lower().replace("_", "-") for v in locale.windows_locale.values()}
_TAGS.update({"zh-hans", "zh-hant", "es-419", "sr-latn", "sr-cyrl"})


def _plain(path: Path) -> os.stat_result:
    info = path.lstat()
    # OneDrive marks its folders and resident files as reparse points too. Refuse only links and junctions.
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) & 0x20000000:
        raise ValueError
    return info


def local_video_or_subtitle(path: Path, *, directory: bool = False) -> bool:
    if str(path).startswith(("//", "\\\\")):
        return False
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.absolute().anchor) not in (2, 3):
            return False
    for parent in reversed(path.absolute().parents):
        _plain(parent)
    info = _plain(path)
    if not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
        return False
    if sys.platform == "darwin":
        return darwin_local_volume(path)
    if sys.platform == "linux":
        # Btrfs subvolumes can report a different device from their mount.
        # Keep the descriptor open so the mount ID cannot be recycled.
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(info, os.fstat(fd)):
                return False
            with open(f"/proc/self/fdinfo/{fd}", "rb") as details:
                mount_id = next((line[7:].strip() for line in details if line.startswith(b"mnt_id:")), b"")
            if not mount_id.isdigit():
                return False
            with open("/proc/self/mountinfo", "rb") as mounts:
                return any(line.startswith(mount_id + b" ") and line.partition(b" - ")[2].partition(b" ")[0] in {
                    b"ext2", b"ext3", b"ext4", b"xfs", b"btrfs", b"tmpfs", b"overlay",
                    b"vfat", b"exfat", b"ntfs3", b"zfs", b"f2fs",
                } for line in mounts)
        finally:
            os.close(fd)
    return True


class Subtitle(NamedTuple):
    path: Path
    info: os.stat_result

    def current(self) -> bool:
        try:
            if not local_video_or_subtitle(self.path):
                return False
            now = _plain(self.path)
            return (os.path.samestat(now, self.info) and now.st_nlink == 1
                    and now.st_size == self.info.st_size and now.st_mtime_ns == self.info.st_mtime_ns)
        except (OSError, ValueError):
            return False


def _rank(video: Path, file: Path, target: str | None) -> int | None:
    title = video.stem
    stem = file.stem
    if file.suffix.lower() not in (".srt", ".vtt"):
        return None
    if stem[:len(title)] != title:
        # Ask the volume whether the alternate spelling names this video.
        alias = video.with_name(stem[:len(title)] + video.suffix)
        if stem[:len(title)].lower() != title.lower() or not os.path.samestat(_plain(alias), video.stat()):
            return None
    tail = stem[len(title):].lower()
    if not tail:
        return 2
    if not tail.startswith("."):
        return None
    tag, dot, modifier = tail[1:].partition(".")
    if dot and modifier not in ("sdh", "cc"):
        return None
    if not tag.isascii() or not (tag.isalpha() or tag in _TAGS):
        return None
    language = normalize_whisper_language(tag)
    # Additional codes supported by the subtitle picker in automatic mode.
    if not target and tag in {"ceb", "co", "eo", "fy", "hmn", "ig", "ga", "ku",
                              "ky", "ny", "sm", "gd", "st", "xh", "zu"}:
        return 1
    if not language or target and language != target:
        return None
    return 0 if tag == target else 1


def _readable(item: Subtitle) -> bool:
    if not 0 < item.info.st_size <= 8 * 1024 * 1024 or item.info.st_nlink != 1:
        return False
    with item.path.open("rb") as stream:
        if not os.path.samestat(os.fstat(stream.fileno()), item.info):
            return False
        raw = stream.read(item.info.st_size + 1)
    if len(raw) != item.info.st_size:
        return False
    from . import subtitle_qc, subtitle_translate

    rows = subtitle_translate._read(item.path, raw, require_order=True)
    return bool(rows) and all(0 <= r["start"] < r["end"] <= 1e12
                              and subtitle_qc.has_visible_text(r["text"]) for r in rows)



def siblings(video: Path, target: str | None, stop: Event) -> list[Subtitle]:
    deadline = time.monotonic() + 1
    target = normalize_whisper_language(target)
    try:
        if (stop.is_set() or not local_video_or_subtitle(video)
                or (sys.platform == "darwin" and not keeps_file_identity(str(video)))
                or video.stem.lower().split(".")[-1] in ("sample", "forced")):
            return []
        names = []
        with os.scandir(video.parent) as entries:
            for entry in islice(entries, 2000):
                if stop.is_set() or time.monotonic() >= deadline:
                    return []
                names.append(entry.name)
        if len(names) == 2000:  # An unseen case variant could make any hit ambiguous.
            return []
        counts = Counter(name.lower() for name in names)
        hits: list[tuple[int, str, Subtitle]] = []
        for name in names:
            if stop.is_set() or time.monotonic() >= deadline:
                return []
            file = video.with_name(name)
            try:
                rank = _rank(video, file, target)
                if rank is not None and counts[name.lower()] == 1:
                    item = Subtitle(file, _plain(file))
                    if stat.S_ISREG(item.info.st_mode) and _readable(item):
                        hits.append((rank, name.lower(), item))
            except (OSError, ValueError):
                continue
        return [] if stop.is_set() or time.monotonic() >= deadline else [h[2] for h in sorted(hits)]
    except (OSError, ValueError):
        return []
