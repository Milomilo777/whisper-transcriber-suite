"""One local, short, word-timed reading. No task, session or history writes."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from itertools import groupby
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from typing import Any, cast

from . import hardware
from ._proc import kill_process_tree, new_session_kwargs, python_command
from .corrections import _is_spaceless
from .hallucination import detect_repetition
from .loop_guard import repeat_tokens
from .paths import bundled_binary

Cues = list[dict[str, Any]]
Word = tuple[float, float, str] | tuple[float, float, str, float]


@dataclass
class Reading:
    """Empty text means keep the original and mark it for review."""
    text: str
    words: list[dict[str, Any]]
    loop: bool = False
    uncertain: bool = False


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


def _mark_cross_line_loops(lines: list[Reading]) -> None:
    """Keep good lines outside a run, even if the loop crosses cue boundaries."""
    for valid, group in groupby(lines, key=lambda line: bool(line.text)):
        if not valid:
            continue
        run = list(group)
        if len(run) < 2 or not _loop(" ".join(line.text for line in run)):
            continue
        # Locate the repeated uni-, bi- or trigrams checked by detect_repetition.
        words = [(token, line) for line in run for token in repeat_tokens(line.text)]
        tokens = [token for token, line in words]
        for width in (1, 2, 3):
            for i in range(len(words) - 3 * width + 1):
                if tokens[i:i+width] * 3 == tokens[i:i+3*width]:
                    for _, line in words[i:i+3*width]:
                        line.loop = True
        # Otherwise the whole passage repeated as a longer phrase.
        whole = not any(line.loop for line in run)
        for line in run:
            if whole or line.loop:
                line.text, line.words, line.loop = "", [], True


def _edge_tokens(text: str) -> tuple[str, ...]:
    # The decoder sometimes omits the join control in a Persian verb.
    return repeat_tokens(text.replace("\u200c", ""))


def _edge_units(text: str) -> tuple[str, ...]:
    return tuple(unit for token in _edge_tokens(text)
                 for unit in (token if _is_spaceless(token) else (token,)))


def _changed_edge(neighbour: dict[str, Any], original: dict[str, Any], reading: str, step: int) -> bool:
    """Look from the untouched cue into the new line, reversing both at a right edge."""
    outside = _edge_units(str(neighbour.get("text") or ""))[::step]
    old = _edge_units(str(original.get("text") or ""))[::step]
    new = _edge_units(reading)[::step]
    if not outside or not old or not new or old == new:
        return False
    # A pause or estimated split can put the entire missing phrase beyond
    # the decoder's padding. Don't accept just the surviving tail.
    if len(new) < len(old) and old[-len(new):] == new:
        return True
    # A clipped neighbouring word with one extra letter before the original
    # first word (e.g. a joined prefix) is also ambiguous.
    word = outside[-1]
    if (len(new) > 1 and new[1] == old[0] and len(word) >= 4 and len(new[0]) == len(word) + 1
            and (new[0].endswith(word) or new[0].startswith(word))):
        return True
    # Longest suffix of the neighbour matching the start of the reread.
    # A prefix table keeps this linear even for long unspaced repetitions.
    size = min(len(outside), len(new))
    units = new[:size] + ("",) + outside[-size:]
    prefix = [0] * len(units)
    for i in range(1, len(units)):
        n = prefix[i - 1]
        while n and units[n] != units[i]:
            n = prefix[n - 1]
        prefix[i] = n + (units[n] == units[i])
    overlap = prefix[-1]
    return old[:overlap] != new[:overlap]


def _collapsed_tail(original: str, parts: list[dict[str, Any]]) -> bool:
    """Flag an untimed extension after the original ending, never a score alone."""
    for i in range(len(parts) - 1, 0, -1):
        a, b = parts[i - 1], parts[i]
        if not a["end"] == b["start"] == b["end"]:
            continue
        # Two words at one instant, or a zero-length word and its neighbour
        # both in the viewer's low-confidence band. Missing scores are unknown.
        if a["start"] != a["end"] and not all(w.get("probability", 1.) < .6 for w in (a, b)):
            continue
        if all(w["word"][:1].isspace() and any(c.isalnum() for c in w["word"]) for w in (a, b)):
            ending = _edge_tokens(original)[-2:]
            if len(ending) < 2:
                return False
            after = _edge_tokens("".join(p["word"] for p in parts[i - 1:]))
            if any(after[j:j + 2] == ending for j in range(len(after) - 1)):
                return False  # an existing refrain, not a new ending
            before = _edge_tokens("".join(p["word"] for p in parts[:i - 1]))
            return any(before[j:j + 2] == ending for j in range(len(before) - 1))
    return False


def _speaker_labels(cue: dict[str, Any], *, at_cut: bool) -> set[str]:
    """Count cue-only labels at a cut, but don't invent per-word metadata."""
    words = cue.get("words")
    labels: set[str] = set()
    if isinstance(words, list):
        labels = {str(w["speaker"]) for w in words
                  if isinstance(w, dict) and w.get("speaker") not in (None, "")}
    speaker = cue.get("speaker")
    if (at_cut or labels) and speaker not in (None, ""):
        labels.add(str(speaker))
    return labels


def _on_right(token: str, left: dict[str, Any], right: dict[str, Any], midpoint_right: bool) -> bool | None:
    """Use the same evidence at a selection edge and between selected speakers."""
    parts = _edge_tokens(token)
    before = _edge_tokens(str(left.get("text") or ""))
    after = _edge_tokens(str(right.get("text") or ""))
    if parts:
        if all(_is_spaceless(ch) for part in parts for ch in part):
            word = "".join(parts)
            first = "".join(before).endswith(word)
            second = "".join(after).startswith(word)
        else:
            first, second = before[-len(parts):] == parts, after[:len(parts)] == parts
        if first != second:
            return second
        if not first and len(parts) == 1 and len(parts[0]) >= 3 and before and after:
            # A small inflection change on a word clipped by padding.
            if before[-1].startswith(parts[0]) != after[0].startswith(parts[0]):
                return after[0].startswith(parts[0])
    if _speaker_labels(left, at_cut=True) != _speaker_labels(right, at_cut=True):
        return None
    return midpoint_right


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
        self.gap_words = 0
        self.start = _at(self.rows[0], "start")
        self.end = _at(self.rows[-1], "end")
        if self.end - self.start > 300:
            raise ValueError
        if any(_at(cues[i], "end") > self.start for i in range(self.first)):
            raise ValueError
        if any(_at(cues[i], "start") < self.end for i in range(self.last, len(cues))):
            raise ValueError
        self.cuts = [self.start]
        previous = None
        for row in self.rows:
            start, end = _at(row, "start"), _at(row, "end")
            if start >= end or (previous is not None and previous > start):
                raise ValueError
            if previous is not None:
                self.cuts.append((previous + start) / 2)
            previous = end
        self.cuts.append(self.end)
        padding = min(1., (300 - (self.end - self.start)) / 2)
        self.offset = max(0., self.start - padding)
        self.stop = min(self.offset + 300, self.end + padding)

    def preview(self, words: list[Word]) -> list[Reading]:
        self.gap_words = 0
        uncertain: set[int] = set()
        buckets: list[list[dict[str, Any]]] = [[] for _ in self.rows]
        previous = -1.
        for word in words:
            a, b, token = word[:3]
            middle = (a + b) / 2
            if not 0 <= a <= b or not previous <= middle < math.inf:
                raise ValueError
            previous = middle
            index = bisect_right(self.cuts, middle) - 1
            boundary = bisect_right(self.cuts, a)
            # An instantaneous word exactly at the cut touches both cues.
            on_cut = a == b and index >= 0 and self.cuts[index] == a
            if on_cut:
                boundary = index
            if (0 < boundary < len(self.rows) and a >= self.rows[boundary-1]["end"]
                    and b <= self.rows[boundary]["start"] and a < b):
                self.gap_words += 1
                continue
            if on_cut or (boundary < len(self.cuts) and self.cuts[boundary] < b):
                if boundary + 1 < len(self.cuts) and self.cuts[boundary + 1] < b:
                    uncertain.update(range(boundary - 1, bisect_right(self.cuts, b)))
                    continue
                pos = self.first + boundary
                if 0 < pos < len(self.original):
                    right = _on_right(token, self.original[pos-1], self.original[pos], index == boundary)
                    if right is None:
                        uncertain.update((boundary - 1, boundary))
                        continue
                    index = boundary if right else boundary - 1
            if 0 <= index < len(self.rows):
                cue = self.rows[index]
                if (a > cue["end"] or a == cue["end"] < b
                        or b < cue["start"] or a < b == cue["start"]):
                    self.gap_words += 1
                    continue
                # As in the JSON writer, bound even straddling words to the cue.
                timed: dict[str, Any] = dict(word=token,
                    start=min(cue["end"], max(cue["start"], a)),
                    end=min(cue["end"], max(cue["start"], b)))
                if len(word) == 4 and 0 <= word[3] <= 1:
                    timed["probability"] = word[3]
                buckets[index].append(timed)
        lines = []
        for i, parts in enumerate(buckets):
            # New word boundaries cannot reconstruct an internal speaker change.
            labels = _speaker_labels(self.rows[i], at_cut=False)
            text = "".join(p["word"] for p in parts).strip()
            # Only the outer edges meet unchanged neighbours. Inside the
            # selection a correction can legitimately move across a cut.
            if i == 0 and self.first and _changed_edge(self.original[self.first-1], self.rows[i], text, 1):
                uncertain.add(i)
            if (i == len(self.rows)-1 and self.last < len(self.original)
                    and _changed_edge(self.original[self.last], self.rows[i], text, -1)):
                uncertain.add(i)
            if (i == len(self.rows) - 1 and text != self.rows[i].get("text")
                    and _collapsed_tail(str(self.rows[i].get("text") or ""), parts)):
                uncertain.add(i)
            if i in uncertain or len(labels) > 1:
                lines.append(Reading("", [], uncertain=True))
            elif not any(c.isalnum() for c in text):
                lines.append(Reading("", []))
            elif _loop(text):
                lines.append(Reading("", [], loop=True))
            else:
                if labels:
                    label = next(iter(labels))
                    for item in parts:
                        item["speaker"] = label
                lines.append(Reading(text, parts))
        _mark_cross_line_loops(lines)
        return lines

    def replace(self, cues: Cues, lines: list[Reading]) -> Cues:
        if cues is not self.original or len(lines) != len(self.rows):
            raise ValueError
        result = cues.copy()
        for i, (old, line) in enumerate(zip(self.rows, lines), self.first):
            if cues[i] is not old:
                raise ValueError
            if not line.text:
                if old.get("marked") is not True:
                    result[i] = dict(old, marked=True)
            elif line.text != old.get("text"):
                row = result[i] = dict(old, text=line.text, words=line.words)
                for field in ("unspaced_break", "hangul_continuation"):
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
            words.append((float(word.start) + offset, float(word.end) + offset,
                          word.word, float(word.probability)))
    return words


# The comparison dialog admits only one reader at a time.
_active: tuple[Event, Event] | None = None


def stop_worker() -> None:
    """After GUI teardown, give the cancellation loop time to reap the child."""
    active = _active
    if active:
        cancel, finished = active
        cancel.set()
        finished.wait(2.5)


def run(request: dict[str, Any], cancel: Event) -> list[Word]:
    global _active
    finished = Event()
    _active = cancel, finished
    try:
        return _run(dict(request, parent_pid=os.getpid()), cancel)
    finally:
        _active = None
        finished.set()


def _run(request: dict[str, Any], cancel: Event) -> list[Word]:
    """Background thread. Always reap our private child, even during model load."""
    command = ([sys.executable, "--reread-worker"] if getattr(sys, "frozen", False)
               else [*python_command(), "-m", "core.reread"])
    if cancel.is_set():
        raise InterruptedError
    # Session flags do not select text mode. Both JSON pipes carry bytes.
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, cwd=Path(__file__).resolve().parent.parent,
                             **new_session_kwargs())
    with cast("subprocess.Popen[bytes]", child) as process:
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


def _watch_parent(pid: int) -> None:
    """Also stop after an unclean parent exit, including during model load."""
    from ._proc import parent_alive, parent_identity
    from .process_exit import pid_alive

    identity = parent_identity()
    pause = Event()
    while pid_alive(pid) and (not identity or identity[0] != pid or parent_alive(identity)):
        pause.wait(.2)
    os._exit(1)


def main() -> int:
    if sys.stdin is None or sys.stdout is None:
        from .sound_player import _restore_windows_pipes
        _restore_windows_pipes()
    if sys.stdin is None or sys.stdout is None:
        return 1
    os.environ["HF_HUB_OFFLINE"] = "1"
    request = json.load(sys.stdin)
    pid = request.pop("parent_pid", None)
    if pid is not None:
        Thread(target=_watch_parent, args=(pid,), daemon=True).start()
    if request.pop("missing_words", False):
        from .missing_words import recognize as check_words
        json.dump(check_words(**request), sys.stdout, ensure_ascii=True, allow_nan=False)
    elif request.pop("script_timing", False):
        from .script_asr import recognize as read_script
        json.dump(read_script(**request), sys.stdout, ensure_ascii=True)
    elif request.pop("voice_note", False):
        from .voice_note import recognize as read_note
        json.dump(read_note(**request), sys.stdout, ensure_ascii=True)
    else:
        json.dump(recognize(**request), sys.stdout, ensure_ascii=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
