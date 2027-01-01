"""Local sample-accurate rough cuts on the selected audio's decoded clock."""
from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from .paths import bundled_binary

Cuts = list[tuple[float, float]]
_AUDIO = {
    ".wav": ["pcm_s16le", "-rf64", "auto"], ".flac": ["flac"],
    ".mp3": ["libmp3lame", "-q:a", "1"], ".opus": ["libopus", "-b:a", "160k"],
    ".ogg": ["libvorbis", "-q:a", "6"], ".m4a": ["aac", "-b:a", "256k"],
}


@dataclass(frozen=True)
class Info:
    duration: float
    suffix: str
    tracks: int
    rate: int
    channels: int
    video: bool
    start: float
    frame: float
    video_end: float
    ordinal: int = 0


def _check(cancel: threading.Event) -> None:
    if cancel.is_set():
        raise InterruptedError("Cancelled")


@contextmanager
def _process(args: list[str], cancel: threading.Event, timeout: float, *,
             writing: bool = False) -> Iterator[subprocess.Popen[bytes]]:
    """Interrupt a pipe read or write blocked on a long GOP."""
    _check(cancel)
    with subprocess.Popen(
        args, stdin=subprocess.PIPE if writing else subprocess.DEVNULL,
        stdout=subprocess.DEVNULL if writing else subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as proc:
        done = threading.Event()
        deadline = time.monotonic() + timeout

        def watch() -> None:
            while not done.wait(.1):
                if cancel.is_set() or time.monotonic() >= deadline:
                    proc.kill()
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        try:
            yield proc
            if proc.stdin:
                proc.stdin.close()
            status = proc.wait()
            _check(cancel)
            if status:
                raise RuntimeError("Media processing failed")
        except OSError:
            _check(cancel)
            raise
        finally:
            done.set()
            watcher.join()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdin:
                with suppress(OSError):
                    proc.stdin.close()


def _input(source: Path) -> list[str]:
    if not source.is_file():
        raise FileNotFoundError(source)
    return ["-protocol_whitelist", "file", "-i", str(source.absolute())]


def probe(source: Path, track: int | None, cancel: threading.Event) -> Info:
    args = [bundled_binary("ffprobe"), "-v", "error", "-of", "json", "-show_entries",
            "format=duration,start_time:stream=codec_type,sample_rate,channels,start_time,duration,"
            "avg_frame_rate,r_frame_rate:stream_tags=DURATION:stream_disposition=attached_pic,default",
            *_input(source)]
    with _process(args, cancel, 60) as proc:
        assert proc.stdout
        raw = proc.stdout.read(1_000_001)
        if len(raw) > 1_000_000:
            raise ValueError("Too many streams")
    meta = json.loads(raw)
    for stream in meta["streams"]:
        # Matroska and WebM keep the length of a stream in a tag, counted from the start of the file.
        clock = str(stream.get("tags", {}).get("DURATION", "")).split(":")
        if "duration" not in stream and len(clock) == 3:
            end = int(clock[0]) * 3600 + int(clock[1]) * 60 + float(clock[2])
            stream["duration"] = end - float(stream.get("start_time", 0))
    audio = [s for s in meta["streams"] if s["codec_type"] == "audio"]
    if track is None:
        track = next((i for i, stream in enumerate(audio)
                      if stream.get("disposition", {}).get("default")), 0)
    if not 0 <= track < len(audio):
        raise ValueError("Missing audio track")
    sound = audio[track]
    rate, channels = int(sound["sample_rate"]), int(sound["channels"])
    container = meta.get("format", {})
    start = float(container.get("start_time", 0))
    delay = float(sound.get("start_time", start)) - start
    duration = float(sound["duration"]) + delay if "duration" in sound else float(container.get("duration", 0))
    if not (0 < rate <= 768000 and 0 < channels <= 64 and 0 < duration < math.inf
            and math.isfinite(start)):
        raise ValueError("Unsupported audio clock")
    video = next((s for s in meta["streams"] if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    frame = video_end = 0.
    ext = source.suffix.lower()
    if video:
        fps = video.get("avg_frame_rate")
        frame = float(1 / Fraction(fps if fps and fps != "0/0" else video["r_frame_rate"]))
        video_end = float(video.get("duration", duration)) + float(video.get("start_time", 0)) - start
        ext = ".mp4"
    elif ext == ".aac":
        # ADTS estimates duration from bitrate, too imprecise for a long edit.
        ext = ".m4a"
    elif ext not in _AUDIO or (channels > 2 and ext == ".mp3"):
        ext = ".wav"
    return Info(duration, ext, len(audio), rate, channels, bool(video), start, frame, video_end, track)


def _merge(cuts: Cuts, duration: float) -> Cuts:
    merged: Cuts = []
    for a, b in sorted(cuts):
        if not 0 <= a < b <= duration:
            raise ValueError("Invalid cut")
        if merged and a <= merged[-1][1]:
            a, b = merged[-1][0], max(b, merged[-1][1])
            merged.pop()
        merged.append((a, b))
    if merged == [(0, duration)]:
        raise ValueError("Nothing left")
    return merged


def _ffmpeg() -> list[str]:
    return [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-xerror", "-n",
            "-filter_threads", "1"]


def _blocks(source: Path, track: int, info: Info, rate: int,
            cancel: threading.Event) -> Iterator[tuple[int, Any]]:
    import numpy as np

    args = [*_ffmpeg(), *_input(source), "-map", f"0:a:{track}",
            "-af", f"aresample={rate}:async=1:first_pts=0", "-ar", str(rate),
            "-ac", str(info.channels), "-f", "f32le", "pipe:1"]
    count = 0
    with _process(args, cancel, max(300, 20 * info.duration)) as proc:
        assert proc.stdout
        while raw := proc.stdout.read(4 * info.channels * 32768):
            _check(cancel)
            samples = np.frombuffer(raw, "<f4").reshape(-1, info.channels)
            yield count, samples
            count += len(samples)
    if not count or abs(count / rate - info.duration) > .1:
        raise ValueError("Unsupported audio clock")


def snap(source: Path, track: int, cuts: Cuts, cancel: threading.Event) -> Cuts:
    """Find the quietest 4 ms in ±35 ms. Sum channel energy to avoid phase cancellation."""
    import numpy as np

    info = probe(source, track, cancel)
    cuts = _merge(cuts, info.duration)
    rate, radius, half = 8000, 280, 16
    margin = radius + half
    points = [t for cut in cuts for t in cut]
    index = 0
    tail = np.empty(0)
    for offset, block in _blocks(source, track, info, rate, cancel):
        energy = np.concatenate((tail, np.sum(block.astype(float) ** 2, axis=1)))
        start = offset - len(tail)
        while index < len(points):
            t = points[index]
            center = round(t * rate) - start
            if center + margin > len(energy):
                break
            if center >= margin:
                sums = np.cumsum(np.r_[0., energy[center-margin:center+margin]])
                scores = sums[2*half:] - sums[:-2*half]
                candidates = np.flatnonzero(scores <= scores.min() + 1e-12) - radius
                points[index] = (round(t * rate) + int(candidates[np.argmin(abs(candidates))])) / rate
            index += 1
        tail = energy[-2*margin:]
    return _merge([(a, b) if a < b else original
                   for a, b, original in zip(points[::2], points[1::2], cuts)], info.duration)


def _video_filter(cuts: Cuts, start: float) -> str:
    # A balanced expression avoids both FFmpeg's recursion limit and a linear
    # search per frame. Compare integer microseconds on the source clock.
    offsets = [0]
    for a, b in cuts:
        offsets.append(offsets[-1] + round(b * 1e6) - round(a * 1e6))

    def tree(lo: int, hi: int, keep: bool) -> str:
        if lo == hi:
            return "1" if keep else f"PTS-{offsets[lo]}"
        i = (lo + hi) // 2
        a, b = cuts[i]
        left, right = tree(lo, i, keep), tree(i + 1, hi, keep)
        if keep:
            right = f"if(lt(pts,{round(b * 1e6)}),0,{right})"
        return f"if(lt({'pts' if keep else 'PTS'},{round(a * 1e6)}),{left},{right})"

    return (f"settb=AVTB,setpts=PTS-({round(start * 1e6)}),select='{tree(0, len(cuts), True)}',"
            f"setpts='{tree(0, len(cuts), False)}',pad=ceil(iw/2)*2:ceil(ih/2)*2")


def _encode(source: Path, track: int, info: Info, cuts: Cuts, args: list[str],
            cancel: threading.Event, progress: Callable[[float], None]) -> None:
    import numpy as np

    rate = info.rate
    # Round absolute sample positions once, never the length of a retained interval.
    runs = [(round(a * rate), round(b * rate))
            for a, b in zip([0.] + [b for _, b in cuts], [a for a, _ in cuts] + [info.duration])]
    fade = max(1, round(rate * .005))
    i = 0
    with _process(args, cancel, max(300, 20 * info.duration), writing=True) as proc:
        assert proc.stdin
        for offset, block in _blocks(source, track, info, rate, cancel):
            while i < len(runs):
                a, b = runs[i]
                lo, hi = max(a, offset), min(b, offset + len(block))
                if hi > lo:
                    samples = block[lo-offset:hi-offset]
                    if (a and lo < a + fade) or (i < len(cuts) and hi > b - fade):
                        pos = np.arange(lo, hi)
                        gain = np.minimum(1., (pos - a) / fade) if a else np.ones(hi - lo)
                        if i < len(cuts):
                            gain = np.minimum(gain, (b - 1 - pos) / fade)
                        samples = (samples * gain[:, None]).astype("<f4")
                    proc.stdin.write(samples.tobytes())
                if b > offset + len(block):
                    break
                i += 1
            progress(min(.99, (offset + len(block)) / rate / info.duration))
            _check(cancel)


def render(source: Path, track: int, cuts: Cuts, output: Path, cancel: threading.Event,
           progress: Callable[[float], None]) -> None:
    """Write and re-probe a new private stage. The caller owns cleanup and publication."""
    if os.path.lexists(output):
        raise FileExistsError(output)
    info = probe(source, track, cancel)
    cuts = _merge(cuts, info.duration)
    # The same exact sample boundaries drive the picture clock and verification.
    cuts = [(round(a * info.rate) / info.rate, round(b * info.rate) / info.rate)
            for a, b in cuts]
    duration = info.duration - math.fsum(b - a for a, b in cuts)
    # Picture and sound of one recording rarely end together. Keep that difference.
    picture = info.video_end - math.fsum(max(0., min(b, info.video_end) - a) for a, b in cuts)
    ext = output.suffix.lower()
    if ext not in (info.suffix, ".wav"):
        raise ValueError("Output format mismatch")
    args = [*_ffmpeg(), "-f", "f32le", "-ar", str(info.rate), "-ac", str(info.channels),
            "-i", "pipe:0"]
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        if ext == ".mp4":
            graph = _video_filter(cuts, info.start)
            vf = ["-vf", graph]
            if len(graph) > 20000:
                script = Path(work) / "video.txt"
                script.write_text(graph, encoding="ascii")
                vf = ["-/filter:v", str(script)]
            args += ["-copyts", "-threads", "2", *_input(source), "-map", "1:V:0", *vf,
                     "-fps_mode", "vfr", "-enc_time_base:v", "1:90000", "-c:v", "libx264",
                     "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "17",
                     "-threads:v", "2", "-x264-params", "rc-lookahead=4:sync-lookahead=0",
                     "-movflags", "+faststart"]
        args += ["-map", "0:a:0", "-map_metadata", "-1", "-map_chapters", "-1",
                 "-c:a", *_AUDIO[".m4a" if ext == ".mp4" else ext], str(output.absolute())]
        _encode(source, track, info, cuts, args, cancel, progress)
    result = probe(output, 0, cancel)
    if (result.tracks != 1 or result.video != (ext == ".mp4")
            or abs(result.duration - duration) > .1
            or (result.video and abs(result.video_end - picture) > 2 * info.frame + .05)):
        raise ValueError("Output duration mismatch")
    _check(cancel)
    progress(1.)
