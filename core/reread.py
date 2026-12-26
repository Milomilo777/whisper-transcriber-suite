"""One local, short, word-timed reading. No task, session or history writes."""
from __future__ import annotations

from bisect import bisect_right
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from typing import Any

from . import hardware
from ._proc import kill_process_tree, new_session_kwargs, python_command
from .hallucination import detect_repetition
from .loop_guard import repeat_tokens
from .paths import bundled_binary

Cues = list[dict[str, Any]]
Word = tuple[float, float, str]


def fits(slug: str) -> bool:
    free = hardware.available_ram_mb()
    peak = hardware.estimate_model_ram_mb(slug) or hardware.estimate_model_ram_mb("large-v3")
    return free is not None and peak is not None and free >= peak + 2048


def _at(cue: dict[str, Any], field: str) -> float:
    value = cue.get(field)
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not 0 <= value < 2**53 / 1000):
        raise ValueError
    return float(value)


def _loop(text: str) -> bool:
    words = repeat_tokens(text)
    if detect_repetition(text):
        return True
    # Also catch a longer phrase repeated as a whole, and scripts without spaces.
    units = words if len(words) > 1 else "".join(words)
    for count in range(3, len(units) + 1):
        width, tail = divmod(len(units), count)
        if not tail and units == units[:width] * count:
            return True
    return False


def _edge(cue: dict[str, Any], index: int) -> str:
    tokens = repeat_tokens(str(cue.get("text") or ""))
    return tokens[index] if tokens else ""


def _belongs(token: str, inside: str, outside: str, midpoint_inside: bool) -> bool:
    """Resolve only straddling words with an unambiguous old edge.

    A clipped first word can start at the beginning of the padding. Its
    estimated middle then lands in the previous sentence. Prefer an explicit
    match, including a short inflection change, over that noisy estimate.
    """
    parts = repeat_tokens(token)
    if len(parts) == 1:
        word = parts[0]
        if inside != outside and word in (inside, outside):
            return word == inside
        if len(word) >= 3 and inside.startswith(word) != outside.startswith(word):
            return inside.startswith(word)
    return midpoint_inside


class Selection:
    """Half-open outer edges. Divide pauses between adjacent selected cues."""

    def __init__(self, cues: Cues, lines: list[int]):
        lines = sorted(lines)
        if (not lines or lines[0] < 0 or lines[-1] >= len(cues)
                or lines != list(range(lines[0], lines[-1] + 1))):
            raise ValueError
        self.original = cues
        self.first, self.last = lines[0], lines[-1] + 1
        self.rows = cues[self.first:self.last]
        self.start = _at(self.rows[0], "start")
        self.end = _at(self.rows[-1], "end")
        if self.end - self.start > 300:
            raise ValueError
        if self.first and _at(cues[self.first-1], "end") > self.start:
            raise ValueError
        if self.last < len(cues) and _at(cues[self.last], "start") < self.end:
            raise ValueError
        self.cuts: list[float] = []
        previous = None
        for row in self.rows:
            start, end = _at(row, "start"), _at(row, "end")
            if start >= end or (previous is not None and previous > start):
                raise ValueError
            if previous is not None:
                self.cuts.append((previous + start) / 2)
            previous = end
        padding = min(1., (300 - (self.end - self.start)) / 2)
        self.offset = max(0., self.start - padding)
        self.stop = min(self.offset + 300, self.end + padding)

    def preview(self, words: list[Word]) -> list[str]:
        buckets: list[list[str]] = [[] for _ in self.rows]
        previous = -1.
        left = _edge(self.original[self.first - 1], -1) if self.first else ""
        right = _edge(self.original[self.last], 0) if self.last < len(self.original) else ""
        for a, b, token in words:
            middle = (a + b) / 2
            if not 0 <= a <= b or not previous <= middle < math.inf:
                raise ValueError
            previous = middle
            keep = self.start <= middle < self.end
            if a < self.start < b <= self.end and left:
                keep = _belongs(token, _edge(self.rows[0], 0), left, keep)
            elif self.start <= a < self.end < b and right:
                keep = _belongs(token, _edge(self.rows[-1], -1), right, keep)
            if keep:
                buckets[bisect_right(self.cuts, middle)].append(token)
        texts = ["".join(parts).strip() for parts in buckets]
        if any(not any(c.isalnum() for c in text) or _loop(text) for text in texts):
            raise ValueError
        if len(texts) > 1 and _loop(" ".join(texts)):
            raise ValueError
        return texts

    def replace(self, cues: Cues, texts: list[str]) -> Cues:
        if cues is not self.original or len(texts) != len(self.rows):
            raise ValueError
        result = cues.copy()
        for i, (old, text) in enumerate(zip(self.rows, texts), self.first):
            if cues[i] is not old:
                raise ValueError
            if text != old.get("text"):
                row = result[i] = dict(old, text=text)
                for field in ("words", "unspaced_break", "hangul_continuation"):
                    row.pop(field, None)
        return result


def audio_slice(path: str, track: int, offset: float, stop: float, indexed: bool) -> Any:
    """Keep only the requested samples, on the same clock as the player."""
    if not (0 <= offset < stop and stop - offset <= 300):
        raise ValueError
    import numpy as np

    rate = 16000
    length = round((stop - offset) * rate)
    if indexed:
        cmd = [bundled_binary("ffmpeg"), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
               "-ss", str(offset), "-i", path, "-map", f"0:a:{track}", "-vn", "-t", str(stop - offset),
               "-ac", "1", "-ar", str(rate), "-f", "s16le", "pipe:1"]
        pcm = subprocess.check_output(cmd, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        samples = np.frombuffer(pcm, "<i2", count=min(length, len(pcm)//2)).astype("float32") / 32768.
        if samples.size and np.max(np.abs(samples)) >= .01:
            return samples
    # Unchecked clocks can contain gaps or restarts. The speech decoder
    # accounts for these. Keep both channels in case the mono mix cancels.
    import av
    from .speech_collect import Decoding, _sound

    start = round(offset * rate)
    at = filled = 0
    pair = np.zeros((length, 2), dtype=np.int16)
    with av.open(path, metadata_errors="ignore", options={"protocol_whitelist": "file"}) as container:
        for block in _sound(av, container, rate, Decoding(), track, stereo=True):
            count = block if isinstance(block, int) else block.samples
            skip = max(0, start - at)
            at += count
            take = min(count - skip, length - filled)
            if take <= 0:
                continue
            if not isinstance(block, int):
                pair[filled:filled+take] = block.to_ndarray().reshape(-1, 2)[skip:skip+take]
            filled += take
            if filled == length:
                break
    if not filled:
        raise ValueError
    channels = pair[:filled].astype("float32") / 32768.
    mixed = channels.mean(axis=1)
    if np.max(np.abs(mixed)) < .01 and np.sum(channels[:, 0] ** 2) > 100 * np.sum(mixed ** 2):
        return channels[:, 0].copy()
    return mixed


def recognize(path: str, track: int, offset: float, stop: float, model: str,
              language: str | None, indexed: bool = False) -> list[Word]:
    """Child only. Consume a bounded slice of the same track as the player."""
    if not Path(model).is_dir():
        raise ValueError
    from faster_whisper import WhisperModel

    samples = audio_slice(path, track, offset, stop, indexed)
    decoder = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=2,
                           local_files_only=True)
    segments, _ = decoder.transcribe(samples,
                                     language=language, beam_size=5, word_timestamps=True,
                                     condition_on_previous_text=False)
    words = []
    for segment in segments:
        if segment.text.strip() and not segment.words:
            raise ValueError
        for word in segment.words or ():
            words.append((float(word.start) + offset, float(word.end) + offset, word.word))
    return words


def run(request: dict[str, Any], cancel: Event) -> list[Word]:
    """Background thread. Always reap our private child, even during model load."""
    command = ([sys.executable, "--reread-worker"] if getattr(sys, "frozen", False)
               else [*python_command(), "-m", "core.reread"])
    if cancel.is_set():
        raise InterruptedError
    with subprocess.Popen[bytes](command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, cwd=Path(__file__).resolve().parent.parent,
                          **new_session_kwargs()) as process:
        payload = json.dumps(request).encode("ascii")
        try:
            while not cancel.is_set():
                try:
                    data, _ = process.communicate(payload, timeout=.15)
                    if process.returncode:
                        raise ValueError
                    return json.loads(data)
                except subprocess.TimeoutExpired:
                    payload = None
            raise InterruptedError
        finally:
            if process.poll() is None:
                kill_process_tree(process, force=True, timeout=2)
                if process.poll() is None:
                    process.kill()


def main() -> int:
    if sys.stdin is None or sys.stdout is None:
        from .sound_player import _restore_windows_pipes
        _restore_windows_pipes()
    if sys.stdin is None or sys.stdout is None:
        return 1
    os.environ["HF_HUB_OFFLINE"] = "1"
    request = json.load(sys.stdin)
    json.dump(recognize(**request), sys.stdout, ensure_ascii=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
