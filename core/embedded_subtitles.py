"""Read local text tracks without starting a transcription."""
from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path
from threading import Event
from typing import Any, NamedTuple

from . import convert
from .media_audio import repair_identity
from .paths import bundled_binary

FORMATS = {".mp4": "mov", ".mov": "mov", ".m4v": "mov", ".mkv": "matroska", ".webm": "matroska"}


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
