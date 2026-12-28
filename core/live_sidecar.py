"""Private Live speaker times. No recording path or transcript text is stored."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import stat
import threading
from bisect import bisect_right
from pathlib import Path
from typing import Any

from .config import user_data_dir

_LIMIT = 4 << 20
logger = logging.getLogger(__name__)


def _key(info: os.stat_result) -> str:
    identity = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return hashlib.sha256(str(identity).encode("ascii")).hexdigest()


def _mark_path(identity: tuple[int, int, int], owner: str, path: str) -> Path:
    # History already carries this recording stamp and the attempt owner.
    # Changing either prevents a retry from inheriting someone else's stars.
    key = hashlib.sha256(repr((identity, owner, path)).encode("utf-8", "surrogatepass")).hexdigest()
    return user_data_dir() / "live-marks" / (key + ".json")


def _publish(target: Path, payload: bytes) -> None:
    """An attempt has one immutable receipt. A matching name proves no ownership."""
    from .convert import _copied_output_matches, _retire_unchanged, _stage_output_chunks
    from .paths import publish_new_file

    target.parent.mkdir(parents=True, exist_ok=True)
    staged = Path(_stage_output_chunks(str(target), [payload]))
    stamp = staged.lstat()
    if (not stat.S_ISREG(stamp.st_mode) or stamp.st_size != len(payload)
            or not _copied_output_matches(str(staged), stamp, hashlib.sha256(payload).digest())):
        raise OSError("Live metadata changed during staging")
    try:
        publish_new_file(staged, target)
    except BaseException as error:
        _retire_unchanged(str(staged), stamp)
        if not isinstance(error, FileExistsError):
            raise
        logger.warning("Kept existing Live metadata at %s", target)


def save_marks(identity: tuple[int, int, int], owner: str, path: str, marks: list[float]) -> None:
    try:
        target = _mark_path(identity, owner, path)
        payload = json.dumps(marks, allow_nan=False).encode("ascii")
        if len(payload) > _LIMIT or not owner:
            raise ValueError("Cannot store Live marks")
        _publish(target, payload)
    except Exception:
        logger.warning("Could not preserve %d Live marks for recovery", len(marks))


def load_marks(identity: tuple[int, int, int], owner: str, path: str) -> list[float]:
    try:
        with _mark_path(identity, owner, path).open("rb") as f:
            data = f.read(_LIMIT + 1)
        if len(data) <= _LIMIT:
            marks = json.loads(data)
            if isinstance(marks, list) and all(type(t) in (float, int) and 0 <= t < float("inf") for t in marks):
                return marks
    except FileNotFoundError:
        return []
    except Exception:
        pass
    logger.warning("Could not restore Live marks from the saved attempt")
    return []


def _path(key: str) -> Path:
    return user_data_dir() / "live-labels" / (key + ".json")


_writers = threading.BoundedSemaphore(2)


def save_async(info: os.stat_result, labels: tuple[str, str], tracks: list[list[tuple[float, float]]]) -> None:
    """A slow profile must not delay the Queue or create unbounded writers."""
    if not _writers.acquire(blocking=False):
        logger.warning("Live label writers busy")
        return

    def write() -> None:
        try:
            save(info, labels, tracks)
        except Exception:
            logger.warning("Could not save the Live speaker labels")
        finally:
            _writers.release()

    try:
        threading.Thread(target=write, daemon=True, name="live-label-save").start()
    except RuntimeError:
        _writers.release()
        logger.warning("Could not start Live label writer")


def save(info: os.stat_result, labels: tuple[str, str], tracks: list[list[tuple[float, float]]]) -> None:
    key = _key(info)
    target = _path(key)
    payload = json.dumps(dict(version=1, key=key, labels=labels, tracks=tracks),
                         separators=(",", ":"), allow_nan=False).encode()
    if len(payload) > _LIMIT or not info.st_ino:
        raise ValueError("Cannot store Live labels")
    _publish(target, payload)


class _Speech:
    """Union of speech intervals, with prefix lengths for overlap queries."""

    def __init__(self, turns: list[list[float]], duration: float):
        self.times: list[float] = []
        self.lengths: list[float] = []
        total = last = 0.
        for start, end in turns:
            if (type(start) not in (int, float) or type(end) not in (int, float)
                    or not 0 <= start < end <= duration or not math.isfinite(end)
                    or (self.times and start < self.times[-2])):
                raise ValueError("Invalid Live labels")
            if start <= last and self.times:
                total -= last - self.times[-2]
                start, end = self.times[-2], max(last, end)
                del self.times[-2:], self.lengths[-2:]
            self.times.extend((start, end))
            total += end - start
            self.lengths.extend((total - (end - start), total))
            last = end

    def last_voice(self, start: float, end: float) -> float:
        # Ignore isolated clicks. Require some sustained activity in the
        # half second before the proposed end of a sentence.
        index = bisect_right(self.times, end)
        while index:
            moment = end if index % 2 else self.times[index - 1]
            if moment <= start:
                break
            if self.through(moment) - self.through(max(start, moment - .5)) >= .15:
                return moment
            index -= 1 if index % 2 else 2
        return 0.

    def through(self, seconds: float) -> float:
        i = bisect_right(self.times, seconds)
        if not i:
            return 0.
        return self.lengths[i - 1] + (seconds - self.times[i - 1] if i % 2 else 0.)


_Labels = tuple[list[str], list[_Speech]]
_slots = threading.BoundedSemaphore(2)


def prefetch(task: Any, info: os.stat_result) -> None:
    """A redirected or unavailable profile must never hold up the worker."""
    result: dict[str, _Labels | None] = {}
    task.live_labels = result
    if not _slots.acquire(blocking=False):
        return

    def read() -> None:
        try:
            result[_key(info)] = load(info)
        except Exception:
            logger.warning("Could not read Live speaker labels")
        finally:
            _slots.release()

    try:
        threading.Thread(target=read, daemon=True, name="live-labels").start()
    except Exception:
        _slots.release()
        raise


def load(info: os.stat_result) -> _Labels | None:
    """Read only the exact source identity noted at the start of this job."""
    if not info.st_ino:
        return None
    key = _key(info)
    try:
        path = _path(key)
        stamp = path.lstat()
        if not stat.S_ISREG(stamp.st_mode) or stamp.st_size > _LIMIT:
            raise ValueError("Invalid Live metadata file")
        with path.open("rb") as stream:
            data = json.loads(stream.read(_LIMIT + 1))
        labels, tracks = data["labels"], data["tracks"]
        if (data["version"] != 1 or data["key"] != key
                or not isinstance(labels, list) or len(labels) != 2
                or any(not isinstance(s, str) or not 0 < len(s) <= 80
                       or not s.isprintable() for s in labels)
                or not isinstance(tracks, list) or len(tracks) != 2):
            raise ValueError("Wrong Live metadata")
        speech = [_Speech(track, (info.st_size - 44) / 32000) for track in tracks]
        return labels, speech
    except FileNotFoundError:
        return None
    except Exception:
        logger.warning("Ignored invalid Live speaker labels")
        return None


def _trim_pause(rows: list[dict[str, Any]], speech: list[_Speech]) -> None:
    """A decoded end snapped to the next utterance can bridge a long silent gap.

    Use the two native tracks only for a short opening utterance, with at most
    one second of the next utterance inside the cue. Never override timed words.
    """
    for row, following in zip(rows, rows[1:]):
        start, end = float(row["start"]), float(row["end"])
        if row.get("words") or end - start < 12 or abs(float(following["start"]) - end) > .02:
            continue
        last = max(s.last_voice(start, start + 10.) for s in speech)
        if not (start < last <= start + 10 and last + 10 < end - 1.):
            continue
        if (all(s.through(end - 1.) - s.through(last) < .25 for s in speech)
                and any(s.through(last) - s.through(start) >= .25 for s in speech)
                and any(s.through(end + 1.) > s.through(end - 1.) for s in speech)):
            row["end"] = round(last + .4, 3)


def apply(info: os.stat_result, rows: list[dict[str, Any]],
          prepared: dict[str, _Labels | None] | None = None) -> int | None:
    decoded = load(info) if prepared is None else prepared.get(_key(info))
    if decoded is None:
        return None
    labels, speech = decoded
    _trim_pause(rows, speech)
    diarized = any(row.get("speaker") for row in rows)
    updates = []
    for row in rows:
        start, end = float(row["start"]), float(row["end"])
        mic, playback = [s.through(end) - s.through(start) for s in speech]
        if mic > playback * 1.25 + 1e-6:
            updates.append((row, labels[0]))
        elif not diarized and playback > mic * 1.25 + 1e-6:
            updates.append((row, labels[1]))
    if not updates:
        return None
    for row, speaker in updates:
        row["speaker"] = speaker
    return len({row["speaker"] for row in rows if row.get("speaker")})


def apply_marks(marks: list[float], rows: list[dict[str, Any]]) -> None:
    """Find the closest interval, including when segment boundaries moved in the accurate pass."""
    ordered = sorted(rows, key=lambda row: float(row["start"]))
    if not ordered:
        for moment in marks:
            logger.warning("No accurate transcript line for Live mark at %.2f s", moment)
        return
    index = 0
    latest = ordered[0]
    for moment in sorted(marks):
        while index < len(ordered) and float(ordered[index]["start"]) <= moment:
            candidate = ordered[index]
            if float(candidate["end"]) >= float(latest["end"]):
                latest = candidate
            index += 1
        closest = latest
        if index < len(ordered) and float(ordered[index]["start"]) - moment < moment - float(latest["end"]):
            closest = ordered[index]
        closest["marked"] = True
