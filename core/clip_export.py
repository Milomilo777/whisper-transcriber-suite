"""Cut one part of a recording into a new MP3 or MP4 file with the bundled ffmpeg.

``export_clip`` blocks until ffmpeg ends, so callers run it on a background thread. The part is
encoded again: a stream copy can only start at a key frame, seconds away from the wanted place.

It shares the running-job list, the hidden partial file and the publishing step of
``core.burn_subs``. So closing the app stops the job and removes the partial, the watched folder
does not transcribe the clip, and a taken name gets the next free number.
"""
from __future__ import annotations

import logging
import math
import os
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from . import _checkpoint, burn_subs, media_audio, speech_collect
from ._proc import kill_process_tree, new_session_kwargs
from .paths import bundled_binary

logger = logging.getLogger(__name__)

# Room before the first and after the last word: a line's times often touch the speech itself.
MARGIN_S = 0.1

ClipCancelled = burn_subs.BurnCancelled


def _stop_check(stopped: Callable[[], bool]) -> Callable[[], None]:
    def check() -> None:
        if stopped():
            raise ClipCancelled("cancelled")
    return check


def formats_for(
    source: str, *, cancel_check: Callable[[], bool] = lambda: False,
    progress_cb: Callable[[float], None] | None = None,
) -> tuple[str, ...]:
    """The formats a clip of *source* can have: ``("mp4", "mp3")`` for a video, else MP3 only.

    Call it on a background thread: except for an MP4 it reads the whole video, to see whether
    its clock starts again (joined recordings). No picture can be placed then.
    Raises ``ClipCancelled`` after a cancel.
    """
    if burn_subs.probe_media(source).has_video and not _clock_restarts(source, _stop_check(cancel_check), progress_cb):
        return ("mp4", "mp3")
    return ("mp3",)


def _clock_restarts(
    source: str, check: Callable[[], None], progress_cb: Callable[[float], None] | None,
) -> bool:
    from faster_whisper import audio

    av: Any = getattr(audio, "av")
    try:
        with av.open(source, mode="r", metadata_errors="ignore") as container:
            # An MP4 keeps one clock in its index.
            if "mp4" in container.format.name:
                return False
    except av.error.FFmpegError as error:
        logger.warning("Could not check the clock of the recording: %s", type(error).__name__)
    return speech_collect.has_own_clock(source, check, progress_cb)


def clip_command(
    ffmpeg: str, source: str, out_path: str, start: float, end: float, audio_track: int | None,
) -> list[str]:
    """The ffmpeg call for ``start``..``end`` seconds of *source*, margins included."""
    begin = max(0.0, start - MARGIN_S)
    cmd = [
        ffmpeg, "-y", "-protocol_whitelist", "file",
        # Before -i: ffmpeg jumps close to the place, then drops what is before it.
        "-ss", f"{begin:.3f}", "-i", source, "-t", f"{end + MARGIN_S - begin:.3f}",
        "-map_chapters", "-1", "-sn", "-dn", "-progress", "pipe:1", "-nostats",
    ]
    if out_path.lower().endswith(".mp4"):
        # H.264 in 4:2:0 plays everywhere and needs an even width and height.
        # Uppercase V skips cover art.
        cmd += ["-map", "0:V:0", "-map", f"0:a:{audio_track or 0}",
                "-vf", "crop=trunc(iw/2)*2:trunc(ih/2)*2", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-movflags", "+faststart"]
    else:
        cmd += ["-map", f"0:a:{audio_track or 0}", "-vn", "-c:a", "libmp3lame", "-q:a", "2"]
    return [*cmd, out_path]


def _decoded_timeline_copy(source: str, check: Callable[[], None]) -> Path | None:
    """A copy of the sound on the transcript's timeline when FFmpeg may seek elsewhere in *source*.

    Joined recordings restart their clock and damaged packets have no length, so
    FFmpeg's ``-ss`` does not land where the transcriber heard the words.
    """
    if not (speech_collect.has_own_clock(source, check) or speech_collect.has_gaps(source, check)):
        return None
    copy, _limit = media_audio._new_copy(_checkpoint.scratch_dir())
    try:
        speech_collect.write_decoded(source, str(copy), check=check)
    except BaseException:
        copy.unlink(missing_ok=True)
        raise
    return copy


def export_clip(
    source: str,
    out_path: str,
    start: float,
    end: float,
    *,
    audio_track: int | None = None,
    progress_cb: Callable[[float], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    verify_source: Callable[[], None] | None = None,
) -> str:
    """Write ``start``..``end`` (seconds) of *source* to a new ``.mp3`` or ``.mp4`` file.

    ``audio_track`` is the zero-based audio stream, or None for the first. Returns the path of the
    clip: ``name (2).mp3`` when ``out_path`` is taken, because no file is ever replaced.

    Raises ``ClipCancelled`` after a cancel (also when the app closes), ``FileNotFoundError``,
    ``ValueError`` for an empty part, and ``RuntimeError`` with ffmpeg's own words when it fails.
    Nothing is left behind in any of these cases.
    """
    if not os.path.isfile(source):
        raise FileNotFoundError(source)
    if not (math.isfinite(start) and math.isfinite(end) and end > start):
        raise ValueError(f"no part to cut: {start} to {end}")
    source, out_path = os.path.abspath(source), os.path.abspath(out_path)
    ext = os.path.splitext(out_path)[1].lower()
    if ext not in (".mp3", ".mp4"):
        raise ValueError(f"not a clip format: {ext}")

    def command(media: str, staged: str) -> list[str]:
        return clip_command(bundled_binary("ffmpeg"), media, staged, start, end, audio_track)

    if verify_source is not None:
        verify_source()
    with staged_encoding(
        source, os.path.dirname(out_path), ext, audio_track, end - start + 2 * MARGIN_S,
        command, progress_cb, cancel_check,
    ) as (staged, publish):
        if verify_source is not None:
            verify_source()
        publish()
        return burn_subs._publish_burn(
            staged, out_path, automatic=False, manual_target=burn_subs.ManualTarget(None))


@contextmanager
def staged_encoding(
    source: str, folder: str, ext: str, audio_track: int | None, length: float,
    command: Callable[[str, str], list[str]], progress_cb: Callable[[float], None] | None,
    cancel_check: Callable[[], bool] | None, *, decode_selected: bool = False,
) -> Iterator[tuple[str, Callable[[], None]]]:
    """Keep an encode registered until its clip or page is published.

    Call the second value immediately before installing the finished file.
    A cancel wins until then. After that point app exit waits for publication.
    """
    entry = burn_subs._ActiveBurn("", "")
    with burn_subs._active_lock:
        burn_subs._active.append(entry)

    def stopped() -> bool:
        return (entry.abandoned.is_set() or burn_subs._closing.is_set()
                or (cancel_check is not None and cancel_check()))

    def on_process(proc: Any) -> None:
        entry.proc = proc
        if stopped():
            kill_process_tree(proc, force=True)

    def publish() -> None:
        with burn_subs._active_lock:
            if stopped():
                raise ClipCancelled("cancelled")
            entry.publication = threading.Event()

    staged = ""
    decoded: Path | None = None
    try:
        if stopped():
            raise ClipCancelled("cancelled")
        staged = entry.tmp_out = burn_subs._create_burn_temp(folder, ext)
        burn_subs._journal_write(entry)
        # The packet clock probe only sees stream zero. A selected track can
        # start late or have its own gaps. Decode it as for transcription.
        if decode_selected and audio_track is not None:
            try:
                decoded = media_audio.prepare_audio_track(source, audio_track, _checkpoint.scratch_dir(), stopped)
            except media_audio.AudioPreparationCancelled as exc:
                raise ClipCancelled("cancelled") from exc
        elif audio_track is None and ext == ".mp3":
            decoded = _decoded_timeline_copy(source, _stop_check(stopped))
        if stopped():
            raise ClipCancelled("cancelled")
        cmd = command(str(decoded or source), staged)
        try:
            burn_subs._run_ffmpeg(
                cmd, timeout=burn_subs.burn_timeout(length), duration_s=length,
                progress_cb=progress_cb, cancel_check=stopped, on_process=on_process,
                **new_session_kwargs(),
            )
        except subprocess.CalledProcessError as e:
            raise RuntimeError(burn_subs._stderr_tail(e)) from e
        except subprocess.TimeoutExpired as e:
            raise RuntimeError("ffmpeg ran out of time") from e
        # A start after the end of the recording gives an empty file and no error.
        if burn_subs.probe_media(staged).duration <= 0:
            raise RuntimeError("the recording has nothing at this place")
        if stopped():
            raise ClipCancelled("cancelled")
        yield staged, publish
    finally:
        with burn_subs._active_lock:
            if entry in burn_subs._active:
                burn_subs._active.remove(entry)
            if entry.publication is not None:
                entry.publication.set()
        if staged:
            with burn_subs._encoding_lock:
                burn_subs._encoding.pop(burn_subs._output_key(staged), None)
            burn_subs._remove_leftovers("", staged, "", patience=2.0)
        burn_subs._journal_remove_if_clean(entry)
        if decoded is not None:
            try:
                decoded.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove the decoded copy %s", decoded)
