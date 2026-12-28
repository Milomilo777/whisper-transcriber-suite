"""Speech timing from the local playback track, in recording seconds."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import threading
from typing import IO, Callable

from core import media_audio, subtitle_sync
from core.paths import bundled_binary


#: Speech is found with 0.1 s of room around it: a correct transcript measured 0.13 s off.
_MATCHES = .2


def stamp(path: str) -> tuple[int, int, int, int]:
    from core.history import _on_windows_share

    file = Path(path)
    if (not file.is_absolute() or path.replace("\\", "/").startswith("//")
            or _on_windows_share(file) or _on_windows_share(file.resolve()) or not file.is_file()):
        raise ValueError
    st = file.stat()
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


def blocks(stream: IO[bytes], duration: float, cancel: threading.Event,
           detect: Callable) -> list[tuple[float, float]]:
    import numpy as np

    spans: list[tuple[float, float]] = []
    second = 32000
    start = 0
    carry = b""
    while True:
        if cancel.is_set():
            raise InterruptedError
        before = min(start, second)
        data = carry + stream.read(61 * second + before - len(carry))
        size = min(len(data) - before, 60 * second)
        if not size:
            break
        if start + size > 14400 * second or len(data) % 2:
            raise ValueError
        pcm = np.frombuffer(data, "<i2").astype(np.float32) / 32768.
        for hit in detect(pcm, threshold=.50, neg_threshold=.35, min_speech_duration_ms=250,
                          min_silence_duration_ms=300, speech_pad_ms=100):
            a = start + max(0, 2 * int(hit["start"]) - before)
            b = start + min(size, 2 * int(hit["end"]) - before)
            if b > a:
                if spans and spans[-1][1] >= a / second:
                    spans[-1] = spans[-1][0], max(spans[-1][1], b / second)
                else:
                    spans.append((a / second, b / second))
        start += size
        if size < 60 * second:
            break
        carry = data[before + size - second:]
    if abs(start / second - duration) > .1:
        raise ValueError
    return spans


def _watch(proc: subprocess.Popen, cancel: threading.Event, done: threading.Event) -> None:
    import time

    deadline = time.monotonic() + 1800
    while not done.wait(.1):
        if cancel.is_set() or time.monotonic() >= deadline:
            try:
                proc.kill()
            except OSError:
                pass
            return


def scan(path: str, track: int | None, cancel: threading.Event) -> tuple[list[tuple[float, float]], float]:
    from faster_whisper.vad import get_speech_timestamps

    info = media_audio._probe(path, 10)
    streams = info["streams"]
    if track is None and len(streams) == 1:
        track = 0
    if track is None or not 0 <= track < len(streams):
        raise ValueError
    fmt = info["format"]
    duration = float(fmt["duration"])
    if not 0 < duration <= 14400 or ("start_time" not in fmt and fmt["format_name"] not in ("wav", "flac")):
        raise ValueError
    # As in media_audio._decode, fill timestamp gaps. Fail on decode
    # errors instead of attempting the repair path's partial recovery.
    cmd = [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-xerror",
           "-protocol_whitelist", "file", "-i", os.path.abspath(path), "-map", f"0:a:{track}",
           "-af", "aresample=16000:async=1:first_pts=0", "-ac", "1", "-f", "s16le", "pipe:1"]
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        assert proc.stdout is not None
        done = threading.Event()
        watchdog = threading.Thread(target=_watch, args=(proc, cancel, done))
        watchdog.daemon = True
        watchdog.start()
        try:
            spans = blocks(proc.stdout, duration, cancel, get_speech_timestamps)
            if proc.wait(timeout=5):
                raise ValueError
            return spans, duration
        finally:
            done.set()
            if proc.poll() is None:
                proc.kill()


def match(rows: list[dict], spans: list[tuple[float, float]], duration: float = 14400,
          cancelled: Callable[[], bool] = lambda: False) -> subtitle_sync.Fit | None:
    kept = tuple((a, b) for a, b in spans if b - a >= .5)
    if not kept:
        return None
    reference = subtitle_sync.Clocks(kept, kept[0][0], kept[-1][1])
    current = subtitle_sync.snapshot(rows)
    dialogue = tuple(span for row, span in zip(rows, current.spans)
                     if not subtitle_sync.sound_label(row.get("text") or ""))
    result = subtitle_sync.fit_speech(current._replace(spans=dialogue), reference, cancelled)
    if result and len(dialogue) != len(rows):
        full = subtitle_sync.fit_speech(current, reference, cancelled)
        if full and any(abs((full.ratio-result.ratio)*t + full.delay-result.delay) > .200000001
                        for t in (0., max(end for _, end in current.spans))):
            return None
    if result is None or current.latest * result.ratio + result.delay > duration:
        return None
    if result.ratio == 1 and abs(result.delay) <= _MATCHES:
        return subtitle_sync.Fit(1., 0.)
    return result
