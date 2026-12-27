"""Add a selectable text track to a new MP4 without re-encoding."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from threading import Event
from typing import Callable

from . import burn_subs, convert, embedded_subtitles as sub
from .media_audio import repair_identity


def layout(streams: list[dict]) -> tuple[int, list[int]]:
    video, audio = [], []
    for i, stream in enumerate(streams):
        kind = stream["codec_type"], stream["codec_name"]
        if kind == ("video", "h264") and not stream.get("disposition", {}).get("attached_pic"):
            video.append(stream.get("index", i))
        elif kind == ("audio", "aac"):
            audio.append(stream.get("index", i))
        else:
            raise ValueError
    if len(video) != 1:
        raise ValueError
    return video[0], audio


def cues(path: Path) -> list[dict]:
    rows = convert.parse_to_segments(str(path), keep_lines=True)
    end = 0
    for row in rows:
        if not end <= row["start"] < row["end"] or not row["text"].strip():
            raise ValueError
        end = row["end"]
    if not rows:
        raise ValueError
    return rows


def save(video: Path, subtitle: Path, target: Path, approved: bytes, *,
         verify: Callable[[], None] = lambda: None, cancel: Event | None = None) -> str:
    if os.path.lexists(target):
        raise FileExistsError
    if video.suffix.lower() != ".mp4" or target.suffix.lower() != ".mp4":
        raise ValueError
    stop = cancel or Event()
    identity = repair_identity(video)
    original = repair_identity(subtitle)

    def check() -> None:
        verify()
        if (repair_identity(video) != identity or repair_identity(subtitle) != original
                or subtitle.read_bytes() != approved):
            raise ValueError
        if stop.is_set():
            raise InterruptedError

    check()
    before = sub.probe(video, stop, 15)
    index, audio = layout(before["streams"])
    duration = float(before["format"]["duration"])
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        stage = Path(folder) / "video.mp4"
        text = Path(folder) / "track.srt"
        text.write_bytes(approved.decode("utf-8-sig").encode("utf8"))
        rows = cues(text)
        if not 0 < duration or rows[-1]["end"] > duration + 0.1:
            raise ValueError
        maps = [arg for i in [index, *audio] for arg in ("-map", f"0:{i}")]
        sub.run("ffmpeg", ["-nostdin", "-xerror", *sub.source(video),
                           "-protocol_whitelist", "file", "-f", "srt", "-i", str(text),
                           *maps, "-map", "1:0", "-map_metadata", "0", "-map_chapters", "0",
                           "-c", "copy", "-c:s", "mov_text", "-disposition:s:0", "0", str(stage)],
                burn_subs.burn_timeout(duration), stop)
        after = sub.probe(stage, stop, 15)
        streams = after["streams"]
        tracks = sub.tracks(streams)
        if (len(tracks) != 1 or tracks[0].codec != "mov_text"
                or layout(streams[:-1]) != (0, list(range(1, len(audio) + 1)))
                or not abs(float(after["format"]["duration"]) - duration) <= 0.1):
            raise ValueError
        actual = sub.read_track(stage, tracks[0].index, stop)
        if len(actual) != len(rows) or any(
            a["text"] != b["text"] or any(abs(a[k] - b[k]) > 0.0011 for k in ("start", "end"))
            for a, b in zip(actual, rows)
        ):
            raise ValueError
        check()
        reserved = burn_subs.reserve_output_path(str(target))
        try:
            return burn_subs._publish_burn(str(stage), reserved, automatic=True)
        finally:
            burn_subs.release_reserved_path(reserved)
