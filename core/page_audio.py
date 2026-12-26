"""Offline listening copy for one self-contained transcript page."""
from __future__ import annotations

import base64
import os
import subprocess
from collections.abc import Callable, Iterator

from .writers.base import coerce_seconds

DEFAULT_BYTES = 17_000_000
MAX_BYTES = 200_000_000
PREFIX = "data:audio/mpeg;base64,"
_BIT_RATE = 32000


def duration(segments: list[dict]) -> float:
    return max((coerce_seconds(s.get("end"), 0) for s in segments if isinstance(s, dict)), default=0)


def covers_recording(segments: list[dict], seconds: float) -> bool:
    """Only default to sound when timed text covers the whole recording."""
    covered = 0.0
    for row in segments:
        if not isinstance(row, dict) or not str(row.get("text") or "").strip():
            continue
        if not 0 <= coerce_seconds(row.get("start"), -1) <= covered:
            return False
        covered = max(covered, coerce_seconds(row.get("end")))
    return 0 < seconds <= covered


def recording_seconds(source: str) -> float:
    """Read the entire recording's duration, even for a partial transcript."""
    from . import media_audio

    try:
        info = media_audio._probe(source, timeout=4)
        return coerce_seconds((info.get("format") or {}).get("duration"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0.0


def estimate_bytes(seconds: float, markup: int = 12000) -> int:
    """Mono speech at a fixed rate plus MP3 frame padding and base64 expansion."""
    seconds = min(MAX_BYTES, max(seconds, 0))
    return markup + 4 * ((int(seconds * _BIT_RATE / 8) + 512 + 2) // 3)


def _track(segments: list[dict]) -> int | None:
    from . import media_audio

    selected = None
    for row in segments:
        if not isinstance(row, dict) or row.get("audio_track") is None:
            continue
        track = media_audio.audio_ordinal(row["audio_track"])
        if track is None or (selected is not None and track != selected):
            raise ValueError("The transcript does not identify a single soundtrack.")
        selected = track
    return selected


def write(
    segments: list[dict], source: str, target: str, page: str, repaired: bool,
    progress_cb: Callable[[float], None] | None, cancel_check: Callable[[], bool] | None,
) -> None:
    """Encode in scratch, then stream into the real player attribute, never a text marker."""
    from . import _checkpoint, burn_subs, clip_export, convert, storage
    from .paths import bundled_binary

    seconds = duration(segments)
    # Literal tags cannot occur inside escaped titles, speaker names or cues.
    before, marker, after = page.partition(f' src="{PREFIX}"')
    if not marker or not segments:
        raise ValueError("No player or transcript to embed.")
    if os.path.lexists(target):
        raise FileExistsError(target)
    if not os.path.isfile(source):
        raise FileNotFoundError(source)
    head = (before + marker[:-1]).encode("utf-8")
    tail = ('"' + after).encode("utf-8")
    markup = len(head) + len(tail)
    if estimate_bytes(seconds, markup) > MAX_BYTES:
        raise ValueError("The page would be over 200 MB.")
    track = _track(segments)
    if repaired:
        track = 0  # the managed audio copy already holds the selected track
    elif track is None and any(isinstance(s, dict) and s.get("audio_repaired") is True for s in segments):
        raise ValueError("The transcript does not identify a single soundtrack.")

    def command(media: str, mp3: str) -> list[str]:
        return [
            bundled_binary("ffmpeg"), "-y", "-protocol_whitelist", "file", "-i", media,
            "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_chapters", "-1",
            "-map_metadata", "-1", "-map_metadata:s:a", "-1", "-id3v2_version", "0",
            "-ac", "1", "-ar", "24000", "-c:a", "libmp3lame", "-b:a", str(_BIT_RATE),
            # A short transcript can belong to a much longer recording. Do not
            # fill scratch space. Any encode reaching this stop fails below.
            "-fs", str(MAX_BYTES * 3 // 4 + 1), "-progress", "pipe:1", "-nostats", mp3,
        ]

    def progress(percent: float) -> None:
        if progress_cb:
            progress_cb(percent)

    def chunks(path: str) -> Iterator[bytes]:
        with open(path, "rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            if markup + 4 * ((size + 2) // 3) > MAX_BYTES:
                raise ValueError("The page would be over 200 MB.")
            yield head
            # Every non-final block must be a multiple of three (no padding).
            while block := stream.read(3 * 65536):
                if burn_subs._closing.is_set() or (cancel_check and cancel_check()):
                    raise burn_subs.BurnCancelled("cancelled")
                yield base64.b64encode(block)
                progress(90 + 9 * stream.tell() / size)
            yield tail

    scratch = _checkpoint.scratch_dir()
    storage.ensure_directory(scratch)
    with clip_export.staged_encoding(
        os.path.abspath(source), str(scratch), ".mp3", track, seconds,
        command, lambda pct: progress(pct * 0.9), cancel_check,
        decode_selected=not repaired,
    ) as (mp3, publish):
        staged = convert._stage_output_chunks(target, chunks(mp3))
        moved = False
        try:
            publish()
            moved = convert._install_new_output(staged, target)
        finally:
            if not moved:
                convert._remove_staging(staged)
    progress(100)
