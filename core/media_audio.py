"""Probe container audio tracks and prepare audio on the source timeline."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import wave
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, BinaryIO, Literal

from . import speech_collect
from .paths import bundled_binary

if TYPE_CHECKING:
    from .task import TranscriptionTask

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AudioTrack:
    ordinal: int
    language: str
    title: str
    channels: int
    default: bool


def audio_ordinal(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _number(value: object) -> float | None:
    try:
        number = float(str(value))
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


_INVALID_DATA = "Invalid data found when processing input"


def _probe(source: str, timeout: float) -> dict:
    result = subprocess.run(
        [bundled_binary("ffprobe"), "-v", "error", "-protocol_whitelist", "file",
         "-select_streams", "a",
         "-show_entries", "format=duration,start_time,format_name:stream=channels,duration:stream_tags=language,title:stream_disposition=default",
         "-of", "json", "-i", os.path.abspath(source)],
        stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=timeout,
        encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return json.loads(result.stdout)


#: Seconds. Codec priming and container rounding stay below this.
AUDIO_DELAY_MIN = 0.1


def audio_delay(source: str, *, timeout: float = 60) -> float | None:
    """Seconds from the start of the media to its first audio packet; None when unknown.

    Decoders that read samples only (PyAV) drop this gap. The stream's own start
    time does not tell: FFprobe reports 0 for a late track in a Matroska file.
    """
    try:
        result = subprocess.run(
            [bundled_binary("ffprobe"), "-v", "error", "-protocol_whitelist", "file",
             "-select_streams", "a:0", "-read_intervals", "%+#1",
             "-show_entries", "packet=pts_time:format=start_time", "-of", "json",
             "-i", os.path.abspath(source)],
            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=timeout,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        media = json.loads(result.stdout)
        first = float(media["packets"][0]["pts_time"])
        begin = float(media.get("format", {}).get("start_time") or 0)
    except (OSError, ValueError, LookupError, subprocess.SubprocessError):
        return None
    delay = first - begin
    return max(0.0, delay) if math.isfinite(delay) else None


def audio_after(
    source: str, seconds: float, *, limit: float | None = None, timeout: float = 1800,
    cancelled: Callable[[], bool] | None = None,
) -> float:
    """Seconds of sound that decode after ``seconds``, counted up to ``limit``.

    A recorder that was stopped hard, or a file without a finished header, can
    announce less audio than it holds. 0.0 also when it cannot be measured.
    """
    command = [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
               "-ss", f"{seconds:.3f}", "-i", os.path.abspath(source), "-map", "0:a:0",
               *(["-t", f"{limit:.3f}"] if limit is not None else []),
               "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"]
    size = 0
    try:
        with subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            watchdog = threading.Timer(timeout, process.kill)
            watchdog.daemon = True
            watchdog.start()
            try:
                assert process.stdout is not None
                while block := process.stdout.read(1024 * 1024):
                    size += len(block)
                    if cancelled is not None and cancelled():
                        break
            finally:
                watchdog.cancel()
                process.kill()
    except OSError as error:
        logger.warning("Could not check for audio after the announced end: %s", error)
        return 0.0
    return size / 32000


#: Less than this after the announced end is codec padding, not speech.
EXTRA_AUDIO_MIN = 0.5


def probe_audio_tracks(source: str, *, timeout: float = 5) -> list[AudioTrack]:
    return check_audio(source, timeout=timeout)[1]


def check_audio(
    source: str, *, timeout: float = 5, task: TranscriptionTask | None = None,
) -> tuple[Literal["ok", "unreadable", "no_audio"], list[AudioTrack]]:
    """The audio tracks, and whether the file certainly holds nothing to transcribe.

    Only FFprobe's own verdict counts. A probe that could not run or finish (a slow
    share, a permission, a file in use) is "ok": the decoder reports the real error.
    """
    try:
        if not os.path.isfile(source):
            return "ok", []
        if os.path.getsize(source) == 0:
            return "unreadable", []
        data = _probe(source, timeout)
        streams = data.get("streams")
        # FFprobe already supplied this for the track picker. No second process.
        if task is not None and isinstance(data.get("format"), dict):
            task.media_seconds = _number(data["format"].get("duration"))
    except subprocess.CalledProcessError as exc:
        invalid = exc.returncode > 0 and (exc.stderr or "").rstrip().endswith(_INVALID_DATA)
        return ("unreadable" if invalid else "ok"), []
    except (OSError, ValueError, subprocess.SubprocessError):
        return "ok", []
    if not streams:
        return ("no_audio" if streams is not None else "ok"), []
    return "ok", _tracks(streams)


def _tracks(streams: list[dict]) -> list[AudioTrack]:
    return [
        AudioTrack(
            ordinal, str(stream.get("tags", {}).get("language") or ""),
            str(stream.get("tags", {}).get("title") or ""),
            stream.get("channels") or 0, stream.get("disposition", {}).get("default") == 1,
        )
        for ordinal, stream in enumerate(streams)
    ]


def track_to_decode(source: str) -> int | None:
    return track_and_duration(source)[0]


def probe_stamp(source: str) -> tuple[int, ...] | None:
    """Include Windows change time even if a writer restores the modification time."""
    from .paths import change_time, input_stamp

    try:
        info = os.stat(source)
        changed = change_time(Path(source), info)
        if info.st_ino and changed:
            return (*input_stamp(info), changed)
    except OSError:
        pass
    return None


def track_and_duration(source: str) -> tuple[int | None, float | None]:
    """The default track of a file with several, or a short single stream's duration.

    Raises when FFprobe gives no answer: that is not the same as one track.
    The limit suits a slow network folder, unlike the short one of the picker.
    """
    data = _probe(source, 60)
    streams = data.get("streams") or []
    if len(streams) > 1:
        return default_audio_track(_tracks(streams)), None
    # Standalone recordings only. A playlist can change behind an unchanged file.
    # MP3 without a header and AAC have no length: FFprobe guesses it from the first bit rate.
    fmt = data.get("format")
    if streams and isinstance(fmt, dict) and fmt.get("format_name") in ("wav", "flac", "ogg"):
        seconds = _number(fmt.get("duration"))
        if seconds and seconds <= 30:
            return None, seconds
    return None, None


def check_added_files(tasks: Iterable[TranscriptionTask]) -> None:
    """Remember the answer on each task, so the track picker need not probe again."""
    def probe(batch: Iterable[TranscriptionTask]) -> None:
        for task in batch:
            task.audio_check = check_audio(task.file_path, task=task)

    # Overlap two independent probes for large drops. The existing
    # background checker handles half, keeping order and bounding processes.
    if not isinstance(tasks, list) or len(tasks) < 8:
        probe(tasks)
        return
    from concurrent.futures import Future

    completed: Future[None] = Future()

    def other_half() -> None:
        try:
            probe(tasks[1::2])
        except BaseException as exc:
            completed.set_exception(exc)
        else:
            completed.set_result(None)

    try:
        threading.Thread(target=other_half, name="audio-probe", daemon=True).start()
    except RuntimeError:
        probe(tasks)
        return
    probe(tasks[::2])
    completed.result()


def probe_replacement_audio(
    source: str, ordinal: int | None,
) -> tuple[Literal["ok", "unreadable", "missing_track"], float | None]:
    """Check that the replacement opens and contains the requested audio stream."""
    if not os.path.isfile(source):
        return "unreadable", None
    try:
        media = _probe(source, 5)
        streams = media.get("streams", [])
        index = ordinal if ordinal is not None else 0
        if not streams:
            return "unreadable", None
        if not 0 <= index < len(streams):
            return "missing_track", None
        return "ok", _number(media.get("format", {}).get("duration")) or _number(
            streams[index].get("duration")
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unreadable", None


def default_audio_track(tracks: list[AudioTrack]) -> int:
    return next((track.ordinal for track in tracks if track.default), tracks[0].ordinal)


class AudioPreparationError(RuntimeError):
    """The chosen stream could not be turned into a usable audio file."""


class AudioPreparationCancelled(Exception):
    pass


class RepairSpaceError(OSError):
    pass


@dataclass(frozen=True)
class RepairedAudio:
    path: Path
    recovered: float
    expected: float | None
    identity: tuple[int, int, int] = field(init=False)
    digest: str = field(init=False)
    original: tuple[int, int, int] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "identity", repair_identity(self.path))
        object.__setattr__(self, "digest", recording_digest(self.path))

    def unchanged(self) -> bool:
        try:
            return not self.path.is_symlink() and repair_identity(self.path) == self.identity
        except OSError:
            return False


REPAIR_NAME = re.compile(r"repaired-audio-(?P<pid>[1-9][0-9]*)-[a-z0-9_]{8}\.wav")
PREPARED_NAME = re.compile(r"audio-copy-(?P<pid>[1-9][0-9]*)-[a-z0-9_]{8}\.wav")


def _mp4_parts(file: BinaryIO, size: int) -> bool:
    """Whether a second complete recording follows the first one in an MP4."""
    at, parts, begun = 0, 0, False
    while at + 8 <= size:
        file.seek(at)
        head = file.read(16)
        length, kind = int.from_bytes(head[:4], "big"), head[4:8]
        if length == 1:
            length = int.from_bytes(head[8:16], "big")
        if kind == b"moof":
            return False  # fragments: a second header can belong to the same recording
        if kind == b"moov" and begun:
            parts += 1
            if parts == 2:
                return True
        begun = kind == b"ftyp" or (begun and kind != b"moov")
        if length < 8:
            return False
        at += length
    return False


def _matroska_parts(file: BinaryIO, size: int) -> bool:
    """Whether more than two recordings follow each other; FFmpeg reads two."""
    at, parts = 0, 0
    while at + 5 <= size:
        file.seek(at)
        head = file.read(12)
        width = 9 - head[4].bit_length()
        length = int.from_bytes(head[4:4 + width], "big") & ((1 << 7 * width) - 1)
        if head[:4] == b"\x1a\x45\xdf\xa3":
            parts += 1
            if parts == 3:
                return True
        elif head[:4] != b"\x18\x53\x80\x67" or length == (1 << 7 * width) - 1:
            return False  # not a segment, or one of unknown length (a live recording)
        at += 4 + width + length
    return False


def _asf_parts(file: BinaryIO, size: int) -> bool:
    header = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
    at = 0
    while at + 24 <= size:
        file.seek(at)
        head = file.read(24)
        if at and head[:16] == header:
            return True
        length = int.from_bytes(head[16:24], "little")
        if length < 24:
            return False
        at += length
    return False


def _wave_parts(file: BinaryIO, size: int) -> bool:
    file.seek(4)
    at = 8 + int.from_bytes(file.read(4), "little")
    file.seek(at + at % 2)
    head = file.read(12)
    return head[:4] == b"RIFF" and head[8:12] == b"WAVE"


def joined_past_reach(path: str) -> bool:
    """True for files put end to end of which the decoder reads only the first ones.

    Looks at the outer structure alone (a few short reads); False when in doubt.
    """
    try:
        with open(path, "rb") as file:
            size = file.seek(0, os.SEEK_END)
            file.seek(0)
            head = file.read(16)
            if head[4:8] == b"ftyp":
                return _mp4_parts(file, size)
            if head[:4] == b"\x1a\x45\xdf\xa3":
                return _matroska_parts(file, size)
            if head[:4] == b"\x30\x26\xb2\x75":
                return _asf_parts(file, size)
            return head[:4] == b"RIFF" and head[8:12] == b"WAVE" and _wave_parts(file, size)
    except OSError:
        return False


def repair_input(folder: Path, name: object) -> Path | None:
    if not isinstance(name, str) or not REPAIR_NAME.fullmatch(name):
        return None
    path = folder / name
    return path if not path.is_symlink() and path.is_file() else None


def repair_identity(path: Path) -> tuple[int, int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


_BLOCK = 1024 * 1024
_FULL_DIGEST_LIMIT = 3 * _BLOCK


def recording_digest(path: Path) -> str:
    """Fingerprint small recordings in full and large ones at beginning, middle and end."""
    try:
        with path.open("rb") as stream:
            return stream_digest(stream)
    except OSError:
        return ""


def stream_digest(stream: BinaryIO) -> str:
    """:func:`recording_digest` of an open file; moves its position."""
    before = os.fstat(stream.fileno())
    size = before.st_size
    stream.seek(0)
    if size <= _FULL_DIGEST_LIMIT:
        digest = hashlib.sha256()
        while block := stream.read(_BLOCK):
            digest.update(block)
    else:
        digest = hashlib.sha256(size.to_bytes(8, "big"))
        for offset in (0, (size - _BLOCK) // 2, size - _BLOCK):
            stream.seek(offset)
            block = stream.read(_BLOCK)
            if len(block) != _BLOCK:
                return ""
            digest.update(block)
    after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns):
        return digest.hexdigest()
    return ""


_SAMPLE_BLOCK = 4 * 1024
_SAMPLE_BLOCKS = 257


def content_sample(path: str | Path) -> str:
    """Tell whether a file whose times moved still has its content. Small files count in full; of
    large ones 257 blocks (1 MB) over the whole length: a rewritten piece of 0.4 % shows, 7 s in 30 min.
    Unlike :func:`recording_digest` it may clear a changed write time. Empty when the file cannot
    be read or is being written."""
    try:
        with open(path, "rb") as stream:
            for _try in range(2):  # a mark of another program can come just now
                before = os.fstat(stream.fileno())
                size = before.st_size
                digest = hashlib.sha256(size.to_bytes(8, "big"))
                step = 1 if size <= _FULL_DIGEST_LIMIT else _SAMPLE_BLOCKS - 1
                length = size if step == 1 else _SAMPLE_BLOCK
                for index in range(1 if step == 1 else _SAMPLE_BLOCKS):
                    stream.seek((size - length) * index // step)
                    digest.update(stream.read(length))
                after = os.fstat(stream.fileno())
                if (size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns):
                    return digest.hexdigest()
    except OSError:
        pass
    return ""


def selected_digest(path: Path, selected: tuple[int, int, int],
                    read: Callable[[Path], str] | None = None) -> str:
    """Do not attach evidence from a replacement to the original selection."""
    try:
        if repair_identity(path) == selected:
            digest = (read or recording_digest)(path)
            if digest and repair_identity(path) == selected:
                return digest
    except OSError:
        pass
    return ""


def sample_recordings(tasks: list[TranscriptionTask]) -> None:
    for task in tasks:
        if task.source_identity and not task.source_digest:
            task.source_digest = selected_digest(Path(task.file_path), task.source_identity)


def export_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _observe_recordings(tasks: list[TranscriptionTask]) -> None:
    from .paths import input_head

    for task in tasks:
        if task.source_identity and not task.source_head:
            size = task.source_identity[0]
            task.source_head = selected_digest(
                Path(task.file_path), task.source_identity, lambda path: input_head(str(path), size)
            )
    sample_recordings(tasks)
    for task in tasks:
        if task.source_identity and not task.source_sample:
            task.source_sample = selected_digest(Path(task.file_path), task.source_identity, content_sample)
            # Keep modest viewer copies portable without changing stored job digests.
            if getattr(task, "export_digest", None) == "" and _FULL_DIGEST_LIMIT < task.source_identity[0] <= 16 * _BLOCK:
                task.export_digest = selected_digest(Path(task.file_path), task.source_identity, export_digest)


def start_recording_samples(tasks: list[TranscriptionTask]) -> None:
    """Overlap sampling with media checks. Never join a slow reader."""
    try:
        threading.Thread(target=_observe_recordings, args=(tasks,), name="recording-samples", daemon=True).start()
    except RuntimeError:
        logger.warning("Could not start recording checks")


def recording_changed(
    path: Path, selected: tuple[int, int, int], current: tuple[int, int, int], digest: str,
    *, quick: bool = False, require_stamp: bool = True,
) -> bool:
    """A sample can identify a moved file, but cannot clear a changed write time."""
    from .paths import keeps_file_identity

    if current[0] != selected[0]:
        return True
    if current[1] != selected[1]:
        # Only a complete comparison can establish that the contents
        # survived a touch. Don't assume the background sampler finished.
        if current[0] > _FULL_DIGEST_LIMIT or (require_stamp and not digest):
            return True
    if digest:
        if quick:
            return False  # Dispatch runs on Tk. Verify the bytes in the worker.
        return selected_digest(path, current) != digest
    return bool(current[2] and selected[2] and current[2] != selected[2] and keeps_file_identity(str(path)))


def _decode(
    source: str, target: Path, ordinal: int | None, limit: int, cancelled: Callable[[], bool],
) -> None:
    """Save what FFmpeg can read of a file that the speech decoder refused."""
    if cancelled():
        raise AudioPreparationCancelled
    mapping = f"0:a:{ordinal}" if ordinal is not None else "0:a:0"
    with subprocess.Popen(
        [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-y",
         "-protocol_whitelist", "file", "-fflags", "+discardcorrupt", "-err_detect", "ignore_err",
         "-i", os.path.abspath(source),
         "-map", mapping, "-af", "aresample=16000:async=1:first_pts=0",
         "-ac", "1", "-c:a", "pcm_s16le", "-fs", str(limit), str(target)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as process:
        try:
            while True:
                if cancelled():
                    raise AudioPreparationCancelled
                try:
                    process.wait(timeout=0.15)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def _new_copy(folder: Path, *, repair: bool = False) -> tuple[Path, int]:
    from .storage import ensure_directory
    ensure_directory(folder)
    reserve = 64 * 1024**2
    limit = min(4 * 1024**3 - reserve, shutil.disk_usage(folder).free - reserve)
    if limit < 1024**2:
        raise RepairSpaceError("Not enough free space for temporary audio.")
    kind = "repaired-audio" if repair else "audio-copy"
    prefix = f"{kind}-{os.getpid()}-"
    descriptor, name = tempfile.mkstemp(prefix=prefix, suffix=".wav", dir=folder)
    os.close(descriptor)
    return Path(name), limit


_decoded_copies: dict[speech_collect.ChannelKey | str, str] = {}
_copies_lock = threading.Lock()
#: Whether the job of this thread was cancelled; its steps may read the whole recording.
job_cancelled: ContextVar[Callable[[], bool]] = ContextVar("job_cancelled", default=lambda: False)


def check_job() -> None:
    if job_cancelled.get()():
        raise AudioPreparationCancelled("cancelled")


def slice_source(path: str, partial: bool,
                 key: speech_collect.ChannelKey | None) -> tuple[str, bool | None]:
    """For a partial seek, defer the stereo check until FFmpeg has cut the pair."""
    from av.error import FFmpegError

    if not partial or speech_collect.has_own_clock(path, check_job):
        return cut_source(path), False
    try:
        return path, speech_collect.known_channel(path, key)
    except MemoryError:
        raise
    except (FFmpegError, OSError, ValueError, IndexError):
        return path, False  # Keep the same FFmpeg fallback as cut_source.


def cut_source(path: str) -> str:
    """The file FFmpeg may read and seek in for ``path``.

    That is ``path``, or its decoded copy when its clock starts again: FFmpeg
    would cut such a file at other places and leave sound out.
    """
    from av.error import FFmpegError

    if speech_collect.has_own_clock(path, check_job):
        return _decoded_copy(path)
    try:
        first = speech_collect.use_first_channel(path, check_job)
    except MemoryError:
        raise
    except (FFmpegError, OSError, ValueError, IndexError):
        return path  # Keep FFmpeg's fallback for files PyAV cannot open.
    return _decoded_copy(path) if first else path


def timeline_jumps(path: str) -> bool:
    return speech_collect.has_own_clock(path, check_job) or speech_collect.has_gaps(path, check_job)


def timeline_source(path: str) -> str:
    """``path`` for a reader that joins the sound around a gap: a decoded copy keeps the silence."""
    return _decoded_copy(path) if timeline_jumps(path) else path


def _decoded_copy(path: str) -> str:
    from ._checkpoint import scratch_dir

    # A replacement can need the same repair but contain different speech.
    key = speech_collect._channel_key(path) or os.path.abspath(path)
    with _copies_lock:
        if key not in _decoded_copies:
            _decoded_copies[key] = str(prepare_audio_track(path, 0, scratch_dir(), job_cancelled.get()))
        return _decoded_copies[key]


def drop_decoded_copies() -> None:
    while _decoded_copies:
        Path(_decoded_copies.popitem()[1]).unlink(missing_ok=True)
    speech_collect.forget()


def prepare_audio_track(
    source: str, ordinal: int, folder: Path, cancelled: Callable[[], bool],
    *, stereo: bool = False,
) -> Path:
    """Decode one track onto the media's timeline, as the speech decoder does, past damaged packets."""
    from av.error import FFmpegError

    def check() -> None:
        if cancelled():
            raise AudioPreparationCancelled("cancelled")

    target, limit = _new_copy(folder)
    try:
        check()
        try:
            speech_collect.write_decoded(source, str(target), ordinal=ordinal, limit=limit - 65536,
                                         check=check, stereo=stereo)
        except (FFmpegError, IndexError) as error:
            if isinstance(error, OSError):
                raise  # a missing or locked file, not a damaged one
            raise AudioPreparationError(str(error)) from error
        if target.stat().st_size <= 128:
            raise AudioPreparationError("The selected audio track could not be decoded.")
        return target
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def repair_audio(
    source: str, ordinal: int | None, folder: Path, cancelled: Callable[[], bool],
) -> RepairedAudio | None:
    """Salvage the chosen audio into an owned copy, even if decoding stops early.

    The speech decoder reads on past damage and through joined files, where FFmpeg's
    filter leaves sound out; FFmpeg is for what that decoder refuses.
    """
    from av.error import FFmpegError

    original = repair_identity(Path(source))
    target, limit = _new_copy(folder, repair=True)
    keep = False
    try:
        try:
            probe = _probe(source, 3)
            streams = probe.get("streams", [])
            if ordinal is None and streams:
                ordinal = default_audio_track(_tracks(streams))
            index = ordinal if ordinal is not None else 0
            selected = streams[index] if index < len(streams) else {}
            expected = _number(selected.get("duration")) or _number(probe.get("format", {}).get("duration"))
        except (OSError, ValueError, subprocess.SubprocessError):
            expected = None
        if expected and expected > (limit - 65536) / 32000:
            raise RepairSpaceError("Not enough free space for the expected audio duration.")
        def check() -> None:
            if cancelled():
                raise AudioPreparationCancelled

        check()
        try:
            speech_collect.write_decoded(source, str(target), ordinal=ordinal or 0, limit=limit - 65536, check=check)
        except (FFmpegError, IndexError, OSError, ImportError):
            logger.info("The speech decoder could not read the recording to its end; FFmpeg tries", exc_info=True)
            _decode(source, target, ordinal, limit, cancelled)
        check()
        if target.stat().st_size >= limit - 65536:
            raise RepairSpaceError("Not enough free space for recovered audio.")
        try:
            with wave.open(str(target), "rb") as audio:
                frames = audio.getnframes()
                if frames == 0:
                    return None
                audio.setpos(frames - 1)
                if len(audio.readframes(1)) != audio.getsampwidth() * audio.getnchannels():
                    return None
                recovered = frames / audio.getframerate()
        except (EOFError, wave.Error):
            return None
        if original != repair_identity(Path(source)):
            raise OSError("The source changed while the copy was being made.")
        if expected and recovered > expected + 1:
            expected = None  # the file names the length of its first part only
        keep = True
        return RepairedAudio(target, recovered, expected, original=original)
    finally:
        if not keep:
            target.unlink(missing_ok=True)


def _pcm_stereo(stream: BinaryIO) -> bool:
    """Check exact bit depth. wave rounds the format's bit count up to whole bytes."""
    header = stream.read(12)
    if header[:4] != b"RIFF" or header[8:] != b"WAVE":
        return False
    for _ in range(256):
        chunk = stream.read(8)
        if len(chunk) != 8:
            return False
        size = int.from_bytes(chunk[4:], "little")
        if chunk[:4] == b"fmt ":
            fmt = stream.read(16)
            stream.seek(0)
            return (size >= 16 and fmt[:4] == b"\x01\x00\x02\x00"
                    and fmt[12:] == b"\x04\x00\x10\x00")
        stream.seek(size + size % 2, 1)
    return False


def channel_sides(source: str, cues: list[dict], cancelled: Callable[[], bool]) -> list[int | None]:
    """Return the dominant microphone per cue, or no result for an invalid recording."""
    import numpy as np

    try:
        with open(source, "rb") as stream, wave.open(stream, "rb") as audio:
            offset = stream.tell()
            stream.seek(0)
            if not _pcm_stereo(stream):
                return []
            stream.seek(offset)
            rate, frames = audio.getframerate(), audio.getnframes()
            if rate <= 0:
                return []

            def frame(t: float) -> int:
                nearest = round(t * rate)
                return nearest if t == nearest / rate else math.ceil(t * rate)

            bounds = []
            last = 0
            for cue in cues:
                a, b = cue["start"], cue["end"]
                if not last <= a < b <= frames / rate:
                    return []
                # Frame n belongs to [a, b) precisely when a <= n/rate < b.
                start, end = frame(a), frame(b)
                if start >= end or end > frames:
                    return []
                bounds.append((start, end))
                last = b
            labels: list[int | None] = []
            left = right = pos = 0
            while pos < frames:
                if cancelled():
                    return []
                count = min(65536, frames - pos)
                data = audio.readframes(count)
                if len(data) != count * 4:
                    return []
                # Widen before abs so that full negative peaks count as 32768.
                samples = np.abs(np.frombuffer(data, dtype="<i2").astype(np.int32).reshape(-1, 2))
                while len(labels) < len(bounds):
                    start, end = bounds[len(labels)]
                    if start >= pos + count:
                        break
                    sums = samples[max(start - pos, 0):end - pos].sum(axis=0, dtype=np.int64)
                    left += int(sums[0])
                    right += int(sums[1])
                    if end > pos + count:
                        break
                    peak = max(left, right)
                    clear = peak * 200 >= 32768 * (end - start) and peak >= 4 * min(left, right)
                    labels.append(int(right > left) if clear else None)
                    left = right = 0
                pos += count
            return labels
    except (OSError, EOFError, wave.Error, TypeError, KeyError, ValueError, OverflowError):
        return []
